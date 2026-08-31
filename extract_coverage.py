#!/usr/bin/env python3
"""
Solife Coverage Dashboard - Data Extractor
Parses JaCoCo XML reports and populates a SQLite database for the HTML dashboard.

The database schema is managed with incremental migrations (see
schema_migrations.py) instead of dropping all tables on every run.  Current
snapshot tables (project/modules/packages/classes/methods) are reconciled with
idempotent upserts so module/package/class/method ids stay stable across runs.

Builds are scan-based: every activation of this script that changes the parsed
coverage data creates exactly one new build (build-0, build-1, ...).  The latest
build is the current version.  Reruns with unchanged XML are no-ops.

Options:
    python3 extract_coverage.py                  # reconcile snapshot + create scan build if changed
    python3 extract_coverage.py --reset-history  # wipe all build history first (next run is build-0)
    python3 extract_coverage.py --force-build    # create a build even if coverage is unchanged
    python3 extract_coverage.py --no-build       # skip scan build creation entirely
"""

import argparse
import glob
import hashlib
import os
import sqlite3
from datetime import datetime
from lxml import etree
from schema_migrations import migrate


DB_NAME = "coverage.db"

# Class-name exclusion patterns (from jacoco-excludes.xml).
# These match classes that are not testable business logic:
# constants, abstracts, generated code, framework wiring, inner/anonymous classes.
CLASS_EXCLUDES = [
    lambda n: n.endswith("Constants"),
    lambda n: n.endswith("Constant"),
    lambda n: n.endswith("ErrorCodes"),
    lambda n: n.endswith("ErrorCode"),
    lambda n: n.endswith("Messages"),
    lambda n: n.endswith("Keys"),
    lambda n: n.endswith("Fields"),
    lambda n: n.endswith("Properties"),
    lambda n: n.startswith("Abstract"),
    lambda n: n.startswith("Base"),
    lambda n: n.endswith("Config"),
    lambda n: n.endswith("Configuration"),
    lambda n: "$" in n,
]

# Modules to exclude from the effective global score.
MODULE_EXCLUDES = [
    "com.bsb.solife.interfaces",
]

# Non-module XML config files to exclude from coverage analysis
NON_MODULE_PATTERNS = [
    "jacoco-excludes",
]


def is_non_module_file(module_id):
    """Check if a module ID corresponds to a config/non-code file."""
    for pattern in NON_MODULE_PATTERNS:
        if module_id == pattern or module_id.endswith(pattern):
            return True
    return False


def is_class_excluded(class_name):
    short = class_name.rsplit(".", 1)[-1] if "." in class_name else class_name
    return any(fn(short) for fn in CLASS_EXCLUDES)


def taux(c, m):
    total = c + m
    return round(100 * c / total, 2) if total else 0.0


def init_db(db):
    """Ensure the database schema exists and is up to date (incremental migrations)."""
    migrate(db)


# ---------------------------------------------------------------------------
# Idempotent reconciliation helpers
# ---------------------------------------------------------------------------

def upsert_module_ref(db, module_id):
    db.execute("INSERT OR IGNORE INTO module_refs (module_id) VALUES (?)", (module_id,))
    return db.execute("SELECT id FROM module_refs WHERE module_id=?", (module_id,)).fetchone()[0]


def upsert_package(db, module_ref_id, pkg):
    row = db.execute(
        "SELECT id FROM packages WHERE module_id=? AND name=?",
        (module_ref_id, pkg["name"]),
    ).fetchone()
    if row:
        db.execute("""
            UPDATE packages SET line_coverage=?, branch_coverage=?,
                line_covered=?, line_missed=?, branch_covered=?, branch_missed=?,
                complexity_covered=?, complexity_missed=?
            WHERE id=?
        """, (pkg["line_coverage"], pkg["branch_coverage"],
              pkg["line_covered"], pkg["line_missed"],
              pkg["branch_covered"], pkg["branch_missed"],
              pkg["complexity_covered"], pkg["complexity_missed"], row[0]))
        return row[0]
    cur = db.execute("""
        INSERT INTO packages (module_id, name, line_coverage, branch_coverage,
            line_covered, line_missed, branch_covered, branch_missed,
            complexity_covered, complexity_missed)
        VALUES (?,?,?,?,?,?,?,?,?,?)
    """, (module_ref_id, pkg["name"], pkg["line_coverage"], pkg["branch_coverage"],
          pkg["line_covered"], pkg["line_missed"],
          pkg["branch_covered"], pkg["branch_missed"],
          pkg["complexity_covered"], pkg["complexity_missed"]))
    return cur.lastrowid


def upsert_class(db, pkg_db_id, cls):
    class_short = cls["name"].split(".")[-1]
    row = db.execute(
        "SELECT id FROM classes WHERE package_id=? AND name=?",
        (pkg_db_id, class_short),
    ).fetchone()
    if row:
        db.execute("""
            UPDATE classes SET sourcefilename=?, line_covered=?, line_missed=?,
                branch_covered=?, branch_missed=?,
                complexity_covered=?, complexity_missed=?
            WHERE id=?
        """, (cls.get("sourcefilename", ""), cls["line_covered"], cls["line_missed"],
              cls["branch_covered"], cls["branch_missed"],
              cls["complexity_covered"], cls["complexity_missed"], row[0]))
        return row[0]
    cur = db.execute("""
        INSERT INTO classes (package_id, name, sourcefilename,
            line_covered, line_missed, branch_covered, branch_missed,
            complexity_covered, complexity_missed)
        VALUES (?,?,?,?,?,?,?,?,?)
    """, (pkg_db_id, class_short, cls.get("sourcefilename", ""),
          cls["line_covered"], cls["line_missed"],
          cls["branch_covered"], cls["branch_missed"],
          cls["complexity_covered"], cls["complexity_missed"]))
    return cur.lastrowid


def upsert_methods(db, class_id, methods):
    """Reconcile the method set of one class; method ids stay stable across runs."""
    existing = {
        (name, line): mid
        for mid, name, line in db.execute(
            "SELECT id, name, line FROM methods WHERE class_id=?", (class_id,)
        )
    }
    current_keys = set()
    for m in methods:
        key = (m["name"], m["line"])
        current_keys.add(key)
        bc = m["branch_covered"] if m["branch_covered"] else None
        bm = m["branch_missed"] if m["branch_missed"] else None
        if key in existing:
            db.execute("""
                UPDATE methods SET line_covered=?, line_missed=?,
                    branch_covered=?, branch_missed=?,
                    complexity_covered=?, complexity_missed=?
                WHERE id=?
            """, (m["line_covered"], m["line_missed"], bc, bm,
                  m["complexity_covered"], m["complexity_missed"], existing[key]))
        else:
            cur = db.execute("""
                INSERT INTO methods (class_id, name, line,
                    line_covered, line_missed, branch_covered, branch_missed,
                    complexity_covered, complexity_missed)
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (class_id, m["name"], m["line"], m["line_covered"], m["line_missed"],
                  bc, bm, m["complexity_covered"], m["complexity_missed"]))
            existing[key] = cur.lastrowid
    for key, mid in list(existing.items()):
        if key not in current_keys:
            db.execute("DELETE FROM method_builds WHERE method_id=?", (mid,))
            db.execute("DELETE FROM methods WHERE id=?", (mid,))


def cleanup_removed_modules(db, current_ids):
    """Purge modules (and their history) that no longer exist in the XML reports."""
    rows = db.execute(
        "SELECT mr.id, mr.module_id FROM module_refs mr JOIN modules m ON m.id=mr.id"
    ).fetchall()
    for ref_id, mid in rows:
        if mid in current_ids:
            continue
        db.execute("DELETE FROM module_builds WHERE module_id=?", (ref_id,))
        db.execute("DELETE FROM method_builds WHERE method_id IN ("
                   "SELECT m.id FROM methods m JOIN classes c ON m.class_id=c.id "
                   "JOIN packages p ON c.package_id=p.id WHERE p.module_id=?)", (ref_id,))
        db.execute("DELETE FROM package_builds WHERE package_id IN ("
                   "SELECT id FROM packages WHERE module_id=?)", (ref_id,))
        db.execute("DELETE FROM methods WHERE class_id IN ("
                   "SELECT c.id FROM classes c JOIN packages p ON c.package_id=p.id "
                   "WHERE p.module_id=?)", (ref_id,))
        db.execute("DELETE FROM classes WHERE package_id IN ("
                   "SELECT id FROM packages WHERE module_id=?)", (ref_id,))
        db.execute("DELETE FROM packages WHERE module_id=?", (ref_id,))
        db.execute("DELETE FROM modules WHERE id=?", (ref_id,))
        db.execute("DELETE FROM module_refs WHERE id=?", (ref_id,))


def wipe_builds(db, where="1=1"):
    """Delete build history (and its snapshots) for builds matching ``where``."""
    db.execute(f"DELETE FROM method_builds WHERE build_id IN (SELECT id FROM build_refs WHERE {where})")
    db.execute(f"DELETE FROM package_builds WHERE build_id IN (SELECT id FROM build_refs WHERE {where})")
    db.execute(f"DELETE FROM module_builds WHERE build_id IN (SELECT id FROM build_refs WHERE {where})")
    db.execute(f"DELETE FROM build_refs WHERE {where}")


# ---------------------------------------------------------------------------
# Scan-based build history
# ---------------------------------------------------------------------------

def insert_method_builds(db, build_ref_id, method_pool):
    """Persist per-method coverage for one scan build (line/branch only)."""
    sql = """INSERT INTO method_builds (build_id, method_id,
                line_covered, line_missed, branch_covered, branch_missed)
             VALUES (?,?,?,?,?,?)"""
    rows = [
        (build_ref_id, mid, lc or 0, lm or 0, bc or 0, bm or 0)
        for mid, lc, lm, bc, bm in method_pool
    ]
    db.executemany(sql, rows)


def _coverage_fingerprint(module_details):
    """SHA-256 over the parsed coverage data, used to detect scan changes.

    Covers exactly what gets persisted to the build snapshot tables
    (module/package/method line+branch counters), sorted canonically so the
    hash is stable across runs.
    """
    parts = []
    for mod in sorted(module_details, key=lambda m: m["id"]):
        parts.append(f"m:{mod['id']}:{mod['line_covered']}:{mod['line_missed']}"
                     f":{mod['branch_covered']}:{mod['branch_missed']}")
        for pkg in sorted(mod["packages"], key=lambda p: p["name"]):
            parts.append(f" p:{pkg['name']}:{pkg['line_covered']}:{pkg['line_missed']}"
                         f":{pkg['branch_covered']}:{pkg['branch_missed']}")
            for cls in sorted(pkg["classes"], key=lambda c: c["name"]):
                parts.append(f"  c:{cls['name']}:{cls['line_covered']}:{cls['line_missed']}"
                             f":{cls['branch_covered']}:{cls['branch_missed']}")
                for method in sorted(cls["methods"], key=lambda m: (m["name"], m["line"])):
                    parts.append(f"   t:{method['name']}:{method['line']}"
                                 f":{method['line_covered']}:{method['line_missed']}"
                                 f":{method['branch_covered']}:{method['branch_missed']}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def create_scan_build(db, module_details, method_pool, args):
    """
    Create a real scan build from the current XML data if it changed since the
    last scan build.  Each activation of extract_coverage that changes the
    parsed coverage data produces exactly one new build (build-0, build-1, ...),
    with the latest always being the current version.
    """
    fingerprint = _coverage_fingerprint(module_details)
    if args.no_build:
        print(f"  --no-build: skipping scan build (fingerprint {fingerprint[:12]}...)")
        return

    latest = db.execute(
        "SELECT id, fingerprint FROM build_refs WHERE fingerprint IS NOT NULL"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if latest and latest[1] == fingerprint and not args.force_build:
        print("  No coverage changes since the last scan build, no new build"
              " (use --force-build to override)")
        return

    n = db.execute(
        "SELECT COUNT(*) FROM build_refs WHERE fingerprint IS NOT NULL"
    ).fetchone()[0]
    build_id = f"build-{n}"
    build_date = datetime.now().strftime("%Y-%m-%d")
    ref_id = db.execute(
        "INSERT INTO build_refs (build_id, date, source, fingerprint)"
        " VALUES (?,?,?,?)",
        (build_id, build_date, "real", fingerprint)).lastrowid

    for mod in module_details:
        mod_ref = db.execute(
            "SELECT id FROM module_refs WHERE module_id=?", (mod["id"],)
        ).fetchone()[0]
        db.execute("""
            INSERT OR IGNORE INTO module_builds (build_id, module_id, line_coverage, branch_coverage,
                line_covered, line_missed, branch_covered, branch_missed)
            VALUES (?,?,?,?,?,?,?,?)
        """, (ref_id, mod_ref, mod["line_coverage"], mod["branch_coverage"],
              mod["line_covered"], mod["line_missed"],
              mod["branch_covered"], mod["branch_missed"]))
        pkg_rows = db.execute("""
            SELECT id, line_covered, line_missed, branch_covered, branch_missed
            FROM packages WHERE module_id=?
        """, (mod_ref,)).fetchall()
        for pid, plc, plm, pbc, pbm in pkg_rows:
            plc, plm, pbc, pbm = plc or 0, plm or 0, pbc or 0, pbm or 0
            db.execute("""
                INSERT OR IGNORE INTO package_builds (build_id, package_id, line_coverage, branch_coverage,
                    line_covered, line_missed, branch_covered, branch_missed)
                VALUES (?,?,?,?,?,?,?,?)
            """, (ref_id, pid, taux(plc, plm), taux(pbc, pbm), plc, plm, pbc, pbm))

    insert_method_builds(db, ref_id, method_pool)
    print(f"  New scan build: {build_id} ({build_date})")


def parse_jacoco_xml(filepath, exclude_classes=False):
    tree = etree.parse(filepath)
    root = tree.getroot()

    module_name = root.get("name", os.path.basename(filepath))
    module_id = os.path.basename(filepath).replace("jacoco-", "").replace(".xml", "")

    packages = []
    for package in root.findall("package"):
        pkg_name = package.get("name").replace("/", ".")
        has_line_counter = any(c.get("type") == "LINE" for c in package.findall("counter"))
        if not has_line_counter:
            continue

        pkg_counters = {t: {"covered": 0, "missed": 0} for t in ["INSTRUCTION", "BRANCH", "LINE", "COMPLEXITY", "METHOD", "CLASS"]}
        classes = []
        for clas in package.findall("class"):
            class_name = clas.get("name").replace("/", ".")
            class_counters = {}
            for counter in clas.findall("counter"):
                ctype = counter.get("type")
                covered = int(counter.get("covered", 0))
                missed = int(counter.get("missed", 0))
                class_counters[ctype] = {"covered": covered, "missed": missed}
                if ctype in pkg_counters:
                    pkg_counters[ctype]["covered"] += covered
                    pkg_counters[ctype]["missed"] += missed

            methods = []
            for method in clas.findall("method"):
                method_name = method.get("name")
                method_line = int(method.get("line", 0))
                method_counters = {}
                for counter in method.findall("counter"):
                    ctype = counter.get("type")
                    method_counters[ctype] = {
                        "covered": int(counter.get("covered", 0)),
                        "missed": int(counter.get("missed", 0))
                    }
                m_line = method_counters.get("LINE", {"covered": 0, "missed": 0})
                m_branch = method_counters.get("BRANCH", {"covered": 0, "missed": 0})
                m_complexity = method_counters.get("COMPLEXITY", {"covered": 0, "missed": 0})
                has_line = "LINE" in method_counters
                if not has_line:
                    continue
                methods.append({
                    "name": method_name,
                    "line": method_line,
                    "line_covered": m_line["covered"],
                    "line_missed": m_line["missed"],
                    "branch_covered": m_branch["covered"],
                    "branch_missed": m_branch["missed"],
                    "complexity_covered": m_complexity["covered"],
                    "complexity_missed": m_complexity["missed"],
                })

            sourcefilename = clas.get("sourcefilename", "")
            if methods:
                classes.append({
                    "name": class_name,
                    "sourcefilename": sourcefilename,
                    "counters": class_counters,
                    "methods": methods
                })

        if classes:
            packages.append({
                "name": pkg_name,
                "counters": pkg_counters,
                "classes": classes
            })

    excluded_counters = {t: {"covered": 0, "missed": 0} for t in ["LINE", "BRANCH"]}
    if exclude_classes:
        for pkg in packages:
            kept = []
            for cls in pkg["classes"]:
                if is_class_excluded(cls["name"]):
                    for t in ["LINE", "BRANCH"]:
                        ctr = cls["counters"].get(t, {"covered": 0, "missed": 0})
                        excluded_counters[t]["covered"] += ctr["covered"]
                        excluded_counters[t]["missed"] += ctr["missed"]
                    for m in cls.get("methods", []):
                        excluded_counters["LINE"]["covered"] += m["line_covered"]
                        excluded_counters["LINE"]["missed"] += m["line_missed"]
                        excluded_counters["BRANCH"]["covered"] += m.get("branch_covered", 0) or 0
                        excluded_counters["BRANCH"]["missed"] += m.get("branch_missed", 0) or 0
                else:
                    kept.append(cls)
            pkg["classes"] = kept

    mod_counters = {t: {"covered": 0, "missed": 0} for t in ["INSTRUCTION", "BRANCH", "LINE", "COMPLEXITY", "METHOD", "CLASS"]}
    for pkg in packages:
        for ctype in mod_counters:
            mod_counters[ctype]["covered"] += pkg["counters"].get(ctype, {}).get("covered", 0)
            mod_counters[ctype]["missed"] += pkg["counters"].get(ctype, {}).get("missed", 0)

    return {
        "id": module_id,
        "name": module_name,
        "counters": mod_counters,
        "excluded_counters": excluded_counters,
        "packages": packages
    }


def main():
    parser = argparse.ArgumentParser(description="Parse JaCoCo XML reports into coverage.db")
    parser.add_argument("--reset-history", action="store_true",
                        help="wipe all build history (build_refs/module_builds/package_builds/method_builds) first")
    parser.add_argument("--force-build", action="store_true",
                        help="create a scan build even when the parsed coverage is unchanged")
    parser.add_argument("--no-build", action="store_true",
                        help="skip scan build creation entirely")
    args = parser.parse_args()

    xml_dir = os.path.dirname(os.path.abspath(__file__))
    xml_files = sorted(glob.glob(os.path.join(xml_dir, "**", "jacoco-*.xml"), recursive=True))

    by_module = {}
    for f in xml_files:
        mid = os.path.basename(f).replace("jacoco-", "").replace(".xml", "")
        by_module.setdefault(mid, []).append(f)

    print(f"Found {len(xml_files)} JaCoCo XML files across {len(by_module)} modules")
    for mid, files in sorted(by_module.items()):
        if len(files) > 1:
            print(f"  {mid}: {len(files)} versions ({', '.join(os.path.relpath(f, xml_dir) for f in files)})")

    if not xml_files:
        print("No jacoco-*.xml files found!")
        return

    print(f"Found {len(xml_files)} JaCoCo XML files")

    db_path = os.path.join(xml_dir, DB_NAME)
    db = sqlite3.connect(db_path)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")

    init_db(db)

    if args.reset_history:
        wipe_builds(db)
        print("  --reset-history: wiped all build history")

    modules_by_id = {}
    skipped_non_module = []
    skipped_zero_coverage = []
    for filepath in xml_files:
        mid = os.path.basename(filepath).replace("jacoco-", "").replace(".xml", "")

        if is_non_module_file(mid):
            skipped_non_module.append(mid)
            print(f"  Skipping non-module: {mid}")
            continue

        rel_path = os.path.relpath(filepath, xml_dir)
        print(f"  Parsing: {rel_path}")
        module = parse_jacoco_xml(filepath, exclude_classes=True)
        module["rel_path"] = rel_path

        line_total = module["counters"].get("LINE", {}).get("covered", 0) + module["counters"].get("LINE", {}).get("missed", 0)
        branch_total = module["counters"].get("BRANCH", {}).get("covered", 0) + module["counters"].get("BRANCH", {}).get("missed", 0)
        if line_total == 0 and branch_total == 0:
            skipped_zero_coverage.append(mid)
            print(f"  Skipping zero-coverage non-module: {mid} (0 lines, 0 branches)")
            continue

        if mid not in modules_by_id:
            modules_by_id[mid] = module

    if skipped_non_module:
        print(f"\nExcluded non-module files: {', '.join(skipped_non_module)}")
    if skipped_zero_coverage:
        print(f"Excluded zero-coverage entries: {', '.join(skipped_zero_coverage)}")

    modules = [modules_by_id[mid] for mid in sorted(modules_by_id)]

    total_line_covered = sum(m["counters"].get("LINE", {}).get("covered", 0) for m in modules)
    total_line_missed = sum(m["counters"].get("LINE", {}).get("missed", 0) for m in modules)
    total_branch_covered = sum(m["counters"].get("BRANCH", {}).get("covered", 0) for m in modules)
    total_branch_missed = sum(m["counters"].get("BRANCH", {}).get("missed", 0) for m in modules)
    total_packages = sum(len(m.get("packages", [])) for m in modules)

    eff_line_covered = 0
    eff_line_missed = 0
    eff_branch_covered = 0
    eff_branch_missed = 0
    for mod in modules:
        if mod["id"] in MODULE_EXCLUDES:
            continue
        ec = mod.get("excluded_counters", {})
        eff_line_covered += mod["counters"].get("LINE", {}).get("covered", 0) - ec.get("LINE", {}).get("covered", 0)
        eff_line_missed += mod["counters"].get("LINE", {}).get("missed", 0) - ec.get("LINE", {}).get("missed", 0)
        eff_branch_covered += mod["counters"].get("BRANCH", {}).get("covered", 0) - ec.get("BRANCH", {}).get("covered", 0)
        eff_branch_missed += mod["counters"].get("BRANCH", {}).get("missed", 0) - ec.get("BRANCH", {}).get("missed", 0)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute("DELETE FROM project")
    db.execute("""
        INSERT INTO project (name, initiative, generated_at,
            total_line_coverage, total_branch_coverage,
            total_line_covered, total_line_missed,
            total_branch_covered, total_branch_missed, total_modules, total_packages,
            effective_line_coverage, effective_branch_coverage,
            effective_line_covered, effective_line_missed,
            effective_branch_covered, effective_branch_missed)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, ("Solife", "IS-95270", now,
          taux(total_line_covered, total_line_missed),
          taux(total_branch_covered, total_branch_missed),
          total_line_covered, total_line_missed,
          total_branch_covered, total_branch_missed, len(modules), total_packages,
          taux(eff_line_covered, eff_line_missed),
          taux(eff_branch_covered, eff_branch_missed),
          eff_line_covered, eff_line_missed,
          eff_branch_covered, eff_branch_missed))

    module_details = []
    for mod in modules:
        counters = mod["counters"]
        line = counters.get("LINE", {"covered": 0, "missed": 0})
        branch = counters.get("BRANCH", {"covered": 0, "missed": 0})

        pkg_details = []
        for pkg in mod["packages"]:
            pkg_line = pkg["counters"].get("LINE", {"covered": 0, "missed": 0})
            pkg_branch = pkg["counters"].get("BRANCH", {"covered": 0, "missed": 0})
            pkg_complexity = pkg["counters"].get("COMPLEXITY", {"covered": 0, "missed": 0})
            pkg_classes = []
            pkg_methods = []
            for cls in pkg.get("classes", []):
                cls_line = cls["counters"].get("LINE", {"covered": 0, "missed": 0})
                cls_branch = cls["counters"].get("BRANCH", {"covered": 0, "missed": 0})
                cls_complexity = cls["counters"].get("COMPLEXITY", {"covered": 0, "missed": 0})
                pkg_classes.append({
                    "name": cls["name"],
                    "sourcefilename": cls.get("sourcefilename", ""),
                    "line_covered": cls_line["covered"],
                    "line_missed": cls_line["missed"],
                    "line_coverage": taux(cls_line["covered"], cls_line["missed"]),
                    "branch_covered": cls_branch["covered"],
                    "branch_missed": cls_branch["missed"],
                    "branch_coverage": taux(cls_branch["covered"], cls_branch["missed"]),
                    "complexity_covered": cls_complexity["covered"],
                    "complexity_missed": cls_complexity["missed"],
                    "methods": cls.get("methods", []),
                })
                for method in cls.get("methods", []):
                    pkg_methods.append({
                        "class": cls["name"].split(".")[-1],
                        "class_fqn": cls["name"],
                        "sourcefilename": cls.get("sourcefilename", ""),
                        "name": method["name"],
                        "line": method["line"],
                        "line_covered": method["line_covered"],
                        "line_missed": method["line_missed"],
                        "branch_covered": method["branch_covered"],
                        "branch_missed": method["branch_missed"],
                        "complexity_covered": method["complexity_covered"],
                        "complexity_missed": method["complexity_missed"],
                    })

            pkg_details.append({
                "name": pkg["name"],
                "line_coverage": taux(pkg_line["covered"], pkg_line["missed"]),
                "branch_coverage": taux(pkg_branch["covered"], pkg_branch["missed"]),
                "line_covered": pkg_line["covered"],
                "line_missed": pkg_line["missed"],
                "branch_covered": pkg_branch["covered"],
                "branch_missed": pkg_branch["missed"],
                "complexity_covered": pkg_complexity["covered"],
                "complexity_missed": pkg_complexity["missed"],
                "classes": pkg_classes,
                "methods": pkg_methods,
            })

        mod_lc = taux(line["covered"], line["missed"])
        mod_bc = taux(branch["covered"], branch["missed"])
        mod_complexity = counters.get("COMPLEXITY", {"covered": 0, "missed": 0})
        module_details.append({
            "id": mod["id"],
            "name": mod["name"],
            "line_coverage": mod_lc,
            "branch_coverage": mod_bc,
            "line_covered": line["covered"],
            "line_missed": line["missed"],
            "branch_covered": branch["covered"],
            "branch_missed": branch["missed"],
            "instruction_coverage": taux(
                counters.get("INSTRUCTION", {}).get("covered", 0),
                counters.get("INSTRUCTION", {}).get("missed", 0)
            ),
            "complexity_coverage": taux(
                mod_complexity["covered"],
                mod_complexity["missed"]
            ),
            "complexity_missed": mod_complexity["missed"],
            "packages": sorted(pkg_details, key=lambda x: x["name"])
        })

    module_details.sort(key=lambda x: x["line_coverage"])

    method_pool = []
    for mod in module_details:
        ref_id = upsert_module_ref(db, mod["id"])
        db.execute("INSERT OR REPLACE INTO modules (id, name, line_coverage, branch_coverage,"
                   " line_covered, line_missed, branch_covered, branch_missed,"
                   " instruction_coverage, complexity_coverage, complexity_missed)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (ref_id, mod["name"], mod["line_coverage"], mod["branch_coverage"],
                    mod["line_covered"], mod["line_missed"], mod["branch_covered"], mod["branch_missed"],
                    mod["instruction_coverage"], mod["complexity_coverage"], mod["complexity_missed"]))

        for pkg in mod["packages"]:
            pkg_db_id = upsert_package(db, ref_id, pkg)
            for cls in pkg.get("classes", []):
                class_id = upsert_class(db, pkg_db_id, cls)
                upsert_methods(db, class_id, cls.get("methods", []))
                seen_methods = set()
                for method in cls.get("methods", []):
                    key = (class_id, method["name"], method["line"])
                    if key in seen_methods:
                        continue
                    seen_methods.add(key)
                    mid = db.execute(
                        "SELECT id FROM methods WHERE class_id=? AND name=? AND line=?",
                        (class_id, method["name"], method["line"]),
                    ).fetchone()[0]
                    method_pool.append((mid, method["line_covered"], method["line_missed"],
                                        method["branch_covered"], method["branch_missed"]))

    cleanup_removed_modules(db, set(modules_by_id))

    create_scan_build(db, module_details, method_pool, args)

    db.commit()
    db.close()

    print(f"\nSummary:")
    print(f"  Total modules: {len(modules)}")
    print(f"  Raw LINE coverage: {taux(total_line_covered, total_line_missed)}%")
    print(f"  Raw BRANCH coverage: {taux(total_branch_covered, total_branch_missed)}%")
    print(f"  Effective LINE coverage: {taux(eff_line_covered, eff_line_missed)}% (excl. {MODULE_EXCLUDES})")
    print(f"  Effective BRANCH coverage: {taux(eff_branch_covered, eff_branch_missed)}%")
    print(f"\nDatabase written to: {db_path}")


if __name__ == "__main__":
    main()
