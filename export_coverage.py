#!/usr/bin/env python3
"""
Solife Coverage Dashboard - Coverage Data Exporter
Reads from coverage.db and produces clean, granular CSV or JSON export files.

Usage:
    python3 export_coverage.py                          # CSV, default settings
    python3 export_coverage.py --format=json            # JSON export
    python3 export_coverage.py --threshold=40           # methods below 40%
    python3 export_coverage.py --builds=10              # last 10 builds in history
    python3 export_coverage.py --output-dir=./exports   # custom output directory
"""

import argparse
import json
import os
import sqlite3
from datetime import datetime


DB_NAME = "coverage.db"

# Module IDs that are config/exclude files, not real code modules.
MODULE_EXCLUDES_ID = {"excludes"}

# Priority scoring weights (tune as needed).
# Score = (LINE_MISSED * line_weight) + (COMPLEXITY_MISSED * complexity_weight)
PRIORITY_LINE_WEIGHT = 1.0
PRIORITY_COMPLEXITY_WEIGHT = 3.0

# Default threshold for method-level export (only export methods below this %).
DEFAULT_METHOD_THRESHOLD = 50

# Default number of recent builds to include in pivoted build history.
DEFAULT_BUILD_WINDOW = 5


def get_db():
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DB_NAME)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    return db


def _fmt(val):
    """Format a numeric value to exactly 2 decimal places as a string."""
    if val is None:
        return ""
    return f"{val:.2f}"


def pct(covered, missed):
    total = covered + missed
    return round(100 * covered / total, 2) if total else 0.0


def priority_score(line_missed, complexity_missed):
    return round(
        line_missed * PRIORITY_LINE_WEIGHT + complexity_missed * PRIORITY_COMPLEXITY_WEIGHT,
        2,
    )


def is_real_module(row):
    mid = row["module_id"].lower()
    if mid in MODULE_EXCLUDES_ID:
        return False
    if mid.startswith("jacoco-") and mid.endswith("-excludes"):
        return False
    total = (row["line_covered"] or 0) + (row["line_missed"] or 0) + \
            (row["branch_covered"] or 0) + (row["branch_missed"] or 0)
    return total > 0


def source_file_path(package_name, sourcefilename):
    if not sourcefilename:
        return ""
    return package_name.replace(".", "/") + "/" + sourcefilename


# ---------------------------------------------------------------------------
# Data loaders
# ---------------------------------------------------------------------------

def load_modules(db):
    rows = db.execute("""
        SELECT mr.module_id, m.*
        FROM modules m
        JOIN module_refs mr ON m.id = mr.id
        ORDER BY m.line_coverage
    """).fetchall()
    return [r for r in rows if is_real_module(r)]


def load_packages(db):
    rows = db.execute("""
        SELECT mr.module_id, m.name AS module_name,
               p.name AS package_name,
               p.line_coverage, p.branch_coverage,
               p.line_covered, p.line_missed,
               p.branch_covered, p.branch_missed,
               p.complexity_covered, p.complexity_missed
        FROM packages p
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
        ORDER BY p.line_coverage
    """).fetchall()
    return [r for r in rows if is_real_module(r)]


def load_classes(db):
    rows = db.execute("""
        SELECT mr.module_id, m.name AS module_name,
               pkg.name AS package_name,
               c.name AS class_name, c.sourcefilename,
               c.line_covered, c.line_missed,
               c.branch_covered, c.branch_missed,
               c.complexity_covered, c.complexity_missed
        FROM classes c
        JOIN packages pkg ON c.package_id = pkg.id
        JOIN module_refs mr ON pkg.module_id = mr.id
        JOIN modules m ON pkg.module_id = m.id
        ORDER BY c.line_missed DESC, c.complexity_missed DESC
    """).fetchall()
    return [r for r in rows if is_real_module(r)]


def load_methods(db, threshold):
    rows = db.execute("""
        SELECT mr.module_id, m.name AS module_name,
               pkg.name AS package_name,
               c.name AS class_name, c.sourcefilename,
               meth.name AS method_name, meth.line AS method_line,
               meth.line_covered, meth.line_missed,
               meth.branch_covered, meth.branch_missed,
               meth.complexity_covered, meth.complexity_missed
        FROM methods meth
        JOIN classes c ON meth.class_id = c.id
        JOIN packages pkg ON c.package_id = pkg.id
        JOIN module_refs mr ON pkg.module_id = mr.id
        JOIN modules m ON pkg.module_id = m.id
        ORDER BY meth.line_missed DESC, meth.complexity_missed DESC
    """).fetchall()

    result = []
    for r in rows:
        if not is_real_module(r):
            continue
        lc = (r["line_covered"] or 0) + (r["line_missed"] or 0)
        bc = (r["branch_covered"] or 0) + (r["branch_missed"] or 0)
        line_pct = pct(r["line_covered"] or 0, r["line_missed"] or 0)
        branch_pct = pct(r["branch_covered"] or 0, r["branch_missed"] or 0)
        if lc > 0 and line_pct < threshold:
            result.append(r)
        elif lc == 0 and bc > 0 and branch_pct < threshold:
            result.append(r)
    return result


def load_summary(db):
    row = db.execute("SELECT * FROM project").fetchone()
    return dict(row) if row else {}


def load_build_history(db, build_window):
    builds = db.execute("SELECT * FROM build_refs ORDER BY build_id").fetchall()

    # Filter to real modules only
    modules = db.execute("""
        SELECT mr.id AS ref_id, mr.module_id, m.name
        FROM modules m
        JOIN module_refs mr ON m.id = mr.id
    """).fetchall()
    real_modules = [m for m in modules if m["module_id"].lower() not in MODULE_EXCLUDES_ID
                    and not m["module_id"].lower().startswith("jacoco-")]

    # Take the last N builds
    recent = builds[-build_window:] if len(builds) > build_window else builds

    module_builds = {}
    for mod in real_modules:
        mod_builds = {}
        for build in recent:
            row = db.execute("""
                SELECT mb.line_coverage
                FROM module_builds mb
                WHERE mb.build_id=? AND mb.module_id=?
            """, (build["id"], mod["ref_id"])).fetchone()
            mod_builds[build["build_id"]] = row["line_coverage"] if row else None
        module_builds[mod["module_id"]] = {
            "name": mod["name"],
            "builds": mod_builds,
        }

    return {
        "build_columns": [b["build_id"] for b in recent],
        "modules": module_builds,
    }


# ---------------------------------------------------------------------------
# CSV writers
# ---------------------------------------------------------------------------

def write_csv(path, headers, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(headers) + "\n")
        for row in rows:
            f.write(",".join(_csv_cell(v) for v in row) + "\n")
    print(f"  {os.path.basename(path):50s}  {len(rows)} rows")


def _csv_cell(val):
    if val is None:
        return ""
    s = str(val)
    if "," in s or '"' in s or "\n" in s:
        return '"' + s.replace('"', '""') + '"'
    return s


# ---------------------------------------------------------------------------
# Export functions (CSV)
# ---------------------------------------------------------------------------

def export_modules_csv(db, out_dir, date_str):
    modules = load_modules(db)
    headers = [
        "Module ID", "Module Name",
        "Line Coverage %", "Line Covered", "Line Missed", "Line Total",
        "Branch Coverage %", "Branch Covered", "Branch Missed", "Branch Total",
        "Instruction Coverage %", "Complexity Coverage %", "Complexity Missed",
        "Priority Score",
    ]
    rows = []
    for m in modules:
        lt = (m["line_covered"] or 0) + (m["line_missed"] or 0)
        bt = (m["branch_covered"] or 0) + (m["branch_missed"] or 0)
        cm = m["complexity_missed"] or 0
        rows.append([
            m["module_id"], m["name"],
            _fmt(m["line_coverage"]), m["line_covered"] or 0, m["line_missed"] or 0, lt,
            _fmt(m["branch_coverage"]), m["branch_covered"] or 0, m["branch_missed"] or 0, bt,
            _fmt(m["instruction_coverage"]), _fmt(m["complexity_coverage"]), cm,
            _fmt(priority_score(m["line_missed"] or 0, cm)),
        ])
    rows.sort(key=lambda r: float(r[-1]), reverse=True)
    write_csv(os.path.join(out_dir, f"coverage-modules-{date_str}.csv"), headers, rows)
    return len(rows)


def export_packages_csv(db, out_dir, date_str):
    packages = load_packages(db)
    headers = [
        "Module ID", "Module Name", "Package Name",
        "Line Coverage %", "Line Covered", "Line Missed", "Line Total",
        "Branch Coverage %", "Branch Covered", "Branch Missed", "Branch Total",
        "Complexity Covered", "Complexity Missed",
        "Priority Score",
    ]
    rows = []
    for p in packages:
        lt = (p["line_covered"] or 0) + (p["line_missed"] or 0)
        bt = (p["branch_covered"] or 0) + (p["branch_missed"] or 0)
        cm = p["complexity_missed"] or 0
        rows.append([
            p["module_id"], p["module_name"], p["package_name"],
            _fmt(p["line_coverage"]), p["line_covered"] or 0, p["line_missed"] or 0, lt,
            _fmt(p["branch_coverage"]), p["branch_covered"] or 0, p["branch_missed"] or 0, bt,
            p["complexity_covered"] or 0, cm,
            _fmt(priority_score(p["line_missed"] or 0, cm)),
        ])
    rows.sort(key=lambda r: float(r[-1]), reverse=True)
    write_csv(os.path.join(out_dir, f"coverage-packages-{date_str}.csv"), headers, rows)
    return len(rows)


CLASSES_HEADERS = [
    "Module ID", "Module Name", "Package Name", "Class Name",
    "Source File Path",
    "Line Coverage %", "Line Covered", "Line Missed", "Line Total",
    "Branch Coverage %", "Branch Covered", "Branch Missed", "Branch Total",
    "Complexity Covered", "Complexity Missed",
    "Priority Score",
]

METHODS_HEADERS = [
    "Module ID", "Module Name", "Package Name", "Class Name",
    "Source File Path",
    "Method Name", "Method Line",
    "Line Coverage %", "Line Covered", "Line Missed", "Line Total",
    "Branch Coverage %", "Branch Covered", "Branch Missed", "Branch Total",
    "Complexity Covered", "Complexity Missed",
    "Priority Score",
]


def _build_class_rows(db):
    classes = load_classes(db)
    rows = []
    for c in classes:
        lt = (c["line_covered"] or 0) + (c["line_missed"] or 0)
        bt = (c["branch_covered"] or 0) + (c["branch_missed"] or 0)
        cm = c["complexity_missed"] or 0
        lp = pct(c["line_covered"] or 0, c["line_missed"] or 0)
        bp = pct(c["branch_covered"] or 0, c["branch_missed"] or 0)
        rows.append([
            c["module_id"], c["module_name"], c["package_name"], c["class_name"],
            source_file_path(c["package_name"], c["sourcefilename"]),
            _fmt(lp), c["line_covered"] or 0, c["line_missed"] or 0, lt,
            _fmt(bp), c["branch_covered"] or 0, c["branch_missed"] or 0, bt,
            c["complexity_covered"] or 0, cm,
            _fmt(priority_score(c["line_missed"] or 0, cm)),
        ])
    rows.sort(key=lambda r: float(r[-1]), reverse=True)
    return CLASSES_HEADERS, rows


def _build_method_rows(db, threshold):
    methods = load_methods(db, threshold)
    rows = []
    for m in methods:
        lt = (m["line_covered"] or 0) + (m["line_missed"] or 0)
        bt = (m["branch_covered"] or 0) + (m["branch_missed"] or 0)
        cm = m["complexity_missed"] or 0
        lp = pct(m["line_covered"] or 0, m["line_missed"] or 0)
        bp = pct(m["branch_covered"] or 0, m["branch_missed"] or 0)
        rows.append([
            m["module_id"], m["module_name"], m["package_name"], m["class_name"],
            source_file_path(m["package_name"], m["sourcefilename"]),
            m["method_name"], m["method_line"],
            _fmt(lp), m["line_covered"] or 0, m["line_missed"] or 0, lt,
            _fmt(bp), m["branch_covered"] or 0, m["branch_missed"] or 0, bt,
            m["complexity_covered"] or 0, cm,
            _fmt(priority_score(m["line_missed"] or 0, cm)),
        ])
    rows.sort(key=lambda r: float(r[-1]), reverse=True)
    return METHODS_HEADERS, rows


def export_classes_csv(db, out_dir, date_str):
    headers, rows = _build_class_rows(db)
    write_csv(os.path.join(out_dir, f"coverage-classes-{date_str}.csv"), headers, rows)
    return len(rows)


def export_methods_csv(db, out_dir, date_str, threshold):
    headers, rows = _build_method_rows(db, threshold)
    write_csv(os.path.join(out_dir, f"coverage-methods-below-threshold-{date_str}.csv"), headers, rows)
    return len(rows)


def export_top_priority_classes_csv(db, out_dir, date_str, top_n):
    headers, rows = _build_class_rows(db)
    top = rows[:top_n]
    write_csv(os.path.join(out_dir, f"top-priority-classes-{date_str}.csv"), headers, top)
    return len(top)


def export_top_priority_methods_csv(db, out_dir, date_str, threshold, top_n):
    headers, rows = _build_method_rows(db, threshold)
    top = rows[:top_n]
    write_csv(os.path.join(out_dir, f"top-priority-methods-{date_str}.csv"), headers, top)
    return len(top)


def export_summary_csv(db, out_dir, date_str):
    s = load_summary(db)
    headers = ["Metric", "Value"]
    rows = [
        ["Project Name", s.get("name", "")],
        ["Initiative", s.get("initiative", "")],
        ["Generated At", s.get("generated_at", "")],
        ["Export Date", datetime.now().isoformat()],
        ["Total Modules", s.get("total_modules", 0)],
        ["Total Packages", s.get("total_packages", 0)],
        ["Effective Line Coverage %", _fmt(s.get("effective_line_coverage", 0))],
        ["Effective Branch Coverage %", _fmt(s.get("effective_branch_coverage", 0))],
        ["Effective Line Covered", s.get("effective_line_covered", 0)],
        ["Effective Line Missed", s.get("effective_line_missed", 0)],
        ["Effective Branch Covered", s.get("effective_branch_covered", 0)],
        ["Effective Branch Missed", s.get("effective_branch_missed", 0)],
        ["Raw Line Coverage %", _fmt(s.get("total_line_coverage", 0))],
        ["Raw Branch Coverage %", _fmt(s.get("total_branch_coverage", 0))],
        ["Raw Line Covered", s.get("total_line_covered", 0)],
        ["Raw Line Missed", s.get("total_line_missed", 0)],
        ["Raw Branch Covered", s.get("total_branch_covered", 0)],
        ["Raw Branch Missed", s.get("total_branch_missed", 0)],
    ]
    write_csv(os.path.join(out_dir, f"coverage-summary-{date_str}.csv"), headers, rows)
    return len(rows)


def export_build_history_csv(db, out_dir, date_str, build_window):
    history = load_build_history(db, build_window)
    build_cols = history["build_columns"]
    headers = ["Module ID", "Module Name"]
    for bc in build_cols:
        headers.append(f"Line % ({bc})")
    headers.append("Trend (oldest to newest)")

    rows = []
    for mod_id, data in sorted(history["modules"].items()):
        row = [mod_id, data["name"]]
        vals = []
        for bc in build_cols:
            v = data["builds"].get(bc)
            row.append(_fmt(v) if v is not None else "")
            if v is not None:
                vals.append(v)
        if len(vals) >= 2:
            trend = round(vals[-1] - vals[0], 2)
        else:
            trend = ""
        row.append(_fmt(trend) if isinstance(trend, (int, float)) else trend)
        rows.append(row)
    write_csv(os.path.join(out_dir, f"coverage-build-history-{date_str}.csv"), headers, rows)
    return len(rows)


# ---------------------------------------------------------------------------
# JSON export
# ---------------------------------------------------------------------------

def export_json(db, out_dir, date_str, threshold, build_window):
    modules = load_modules(db)
    packages = load_packages(db)
    classes = load_classes(db)
    methods = load_methods(db, threshold)
    summary = load_summary(db)
    history = load_build_history(db, build_window)

    # Organize into nested structure
    mod_map = {}
    for m in modules:
        mid = m["module_id"]
        mod_map[mid] = {
            "module_id": mid,
            "module_name": m["name"],
            "line_coverage": round(m["line_coverage"], 2),
            "branch_coverage": round(m["branch_coverage"], 2),
            "line_covered": m["line_covered"] or 0,
            "line_missed": m["line_missed"] or 0,
            "branch_covered": m["branch_covered"] or 0,
            "branch_missed": m["branch_missed"] or 0,
            "complexity_missed": m["complexity_missed"] or 0,
            "priority_score": priority_score(m["line_missed"] or 0, m["complexity_missed"] or 0),
            "packages": {},
        }

    for p in packages:
        mid = p["module_id"]
        if mid not in mod_map:
            continue
        pkg_key = p["package_name"]
        cm = p["complexity_missed"] or 0
        mod_map[mid]["packages"][pkg_key] = {
            "package_name": pkg_key,
            "line_coverage": round(p["line_coverage"], 2),
            "branch_coverage": round(p["branch_coverage"], 2),
            "line_covered": p["line_covered"] or 0,
            "line_missed": p["line_missed"] or 0,
            "branch_covered": p["branch_covered"] or 0,
            "branch_missed": p["branch_missed"] or 0,
            "complexity_missed": cm,
            "priority_score": priority_score(p["line_missed"] or 0, cm),
            "classes": {},
        }

    for c in classes:
        mid = c["module_id"]
        pkg_name = c["package_name"]
        if mid not in mod_map or pkg_name not in mod_map[mid]["packages"]:
            continue
        cm = c["complexity_missed"] or 0
        lp = pct(c["line_covered"] or 0, c["line_missed"] or 0)
        bp = pct(c["branch_covered"] or 0, c["branch_missed"] or 0)
        mod_map[mid]["packages"][pkg_name]["classes"][c["class_name"]] = {
            "class_name": c["class_name"],
            "source_file_path": source_file_path(pkg_name, c["sourcefilename"]),
            "line_coverage": round(lp, 2),
            "branch_coverage": round(bp, 2),
            "line_covered": c["line_covered"] or 0,
            "line_missed": c["line_missed"] or 0,
            "branch_covered": c["branch_covered"] or 0,
            "branch_missed": c["branch_missed"] or 0,
            "complexity_missed": cm,
            "priority_score": priority_score(c["line_missed"] or 0, cm),
        }

    for m in methods:
        mid = m["module_id"]
        pkg_name = m["package_name"]
        cls_name = m["class_name"]
        if (mid not in mod_map or
                pkg_name not in mod_map[mid]["packages"] or
                cls_name not in mod_map[mid]["packages"][pkg_name]["classes"]):
            continue
        cls_node = mod_map[mid]["packages"][pkg_name]["classes"][cls_name]
        if "methods" not in cls_node:
            cls_node["methods"] = []
        cm = m["complexity_missed"] or 0
        lp = pct(m["line_covered"] or 0, m["line_missed"] or 0)
        bp = pct(m["branch_covered"] or 0, m["branch_missed"] or 0)
        cls_node["methods"].append({
            "method_name": m["method_name"],
            "method_line": m["method_line"],
            "source_file_path": source_file_path(pkg_name, m["sourcefilename"]),
            "line_coverage": round(lp, 2),
            "branch_coverage": round(bp, 2),
            "line_covered": m["line_covered"] or 0,
            "line_missed": m["line_missed"] or 0,
            "branch_covered": m["branch_covered"] or 0,
            "branch_missed": m["branch_missed"] or 0,
            "complexity_missed": cm,
            "priority_score": priority_score(m["line_missed"] or 0, cm),
        })

    # Build history with trend
    build_data = []
    for mod_id, bdata in sorted(history["modules"].items()):
        vals = [v for v in bdata["builds"].values() if v is not None]
        trend = round(vals[-1] - vals[0], 2) if len(vals) >= 2 else None
        build_data.append({
            "module_id": mod_id,
            "module_name": bdata["name"],
            "builds": {k: round(v, 2) if v is not None else None for k, v in bdata["builds"].items()},
            "trend": trend,
        })

    export = {
        "metadata": {
            "export_timestamp": datetime.now().isoformat(),
            "format_version": "2.0",
            "method_threshold": threshold,
            "build_window": build_window,
            "priority_weights": {
                "line_weight": PRIORITY_LINE_WEIGHT,
                "complexity_weight": PRIORITY_COMPLEXITY_WEIGHT,
            },
        },
        "summary": {
            "project_name": summary.get("name", ""),
            "initiative": summary.get("initiative", ""),
            "generated_at": summary.get("generated_at", ""),
            "total_modules": summary.get("total_modules", 0),
            "total_packages": summary.get("total_packages", 0),
            "effective_line_coverage": round(summary.get("effective_line_coverage", 0), 2),
            "effective_branch_coverage": round(summary.get("effective_branch_coverage", 0), 2),
            "effective_line_covered": summary.get("effective_line_covered", 0),
            "effective_line_missed": summary.get("effective_line_missed", 0),
            "effective_branch_covered": summary.get("effective_branch_covered", 0),
            "effective_branch_missed": summary.get("effective_branch_missed", 0),
            "raw_line_coverage": round(summary.get("total_line_coverage", 0), 2),
            "raw_branch_coverage": round(summary.get("total_branch_coverage", 0), 2),
            "raw_line_covered": summary.get("total_line_covered", 0),
            "raw_line_missed": summary.get("total_line_missed", 0),
            "raw_branch_covered": summary.get("total_branch_covered", 0),
            "raw_branch_missed": summary.get("total_branch_missed", 0),
        },
        "modules": list(mod_map.values()),
        "build_history": build_data,
    }

    path = os.path.join(out_dir, f"coverage-report-{date_str}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(export, f, indent=2, ensure_ascii=False)
    print(f"  {os.path.basename(path):50s}  {len(mod_map)} modules")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Export JaCoCo coverage data from SQLite to CSV or JSON files."
    )
    parser.add_argument(
        "--format", choices=["csv", "json"], default="csv",
        help="Output format (default: csv)"
    )
    parser.add_argument(
        "--threshold", type=int, default=DEFAULT_METHOD_THRESHOLD,
        help=f"Method-level export threshold %% (default: {DEFAULT_METHOD_THRESHOLD})"
    )
    parser.add_argument(
        "--builds", type=int, default=DEFAULT_BUILD_WINDOW,
        help=f"Number of recent builds in history (default: {DEFAULT_BUILD_WINDOW})"
    )
    parser.add_argument(
        "--output-dir", type=str, default=".",
        help="Output directory for exported files (default: current directory)"
    )
    parser.add_argument(
        "--top-methods", type=int, default=100,
        help="Number of top-priority methods to export (default: 100)"
    )
    parser.add_argument(
        "--top-classes", type=int, default=50,
        help="Number of top-priority classes to export (default: 50)"
    )
    args = parser.parse_args()

    db = get_db()
    date_str = datetime.now().strftime("%Y-%m-%d")

    os.makedirs(args.output_dir, exist_ok=True)

    print(f"Exporting coverage data (format={args.format}, threshold={args.threshold}%, builds={args.builds})")
    print(f"Output directory: {os.path.abspath(args.output_dir)}")
    print()

    if args.format == "csv":
        n1 = export_modules_csv(db, args.output_dir, date_str)
        n2 = export_packages_csv(db, args.output_dir, date_str)
        n3 = export_classes_csv(db, args.output_dir, date_str)
        n4 = export_methods_csv(db, args.output_dir, date_str, args.threshold)
        n5 = export_summary_csv(db, args.output_dir, date_str)
        n6 = export_build_history_csv(db, args.output_dir, date_str, args.builds)
        n7 = export_top_priority_methods_csv(db, args.output_dir, date_str, args.threshold, args.top_methods)
        n8 = export_top_priority_classes_csv(db, args.output_dir, date_str, args.top_classes)
        print(f"\nDone: 8 CSV files exported ({n1} modules, {n2} packages, {n3} classes, {n4} methods below {args.threshold}%)")
        print(f"      Top-priority files: {n7} methods, {n8} classes")
    else:
        export_json(db, args.output_dir, date_str, args.threshold, args.builds)
        print(f"\nDone: 1 JSON file exported")

    db.close()


if __name__ == "__main__":
    main()
