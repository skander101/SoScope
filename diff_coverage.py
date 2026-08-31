#!/usr/bin/env python3
"""
Solife Coverage Dashboard - Build-to-Build Diff Report

Compares two historical builds (module, package and method level) and reports
what changed: which methods became covered, which regressed, and what is still
uncovered.

Usage:
    python3 diff_coverage.py --list                              # list builds
    python3 diff_coverage.py --from build-A --to build-B         # text report
    python3 diff_coverage.py --from A --to B --format json       # JSON
    python3 diff_coverage.py --from A --to B --format csv -o diff.csv
    python3 diff_coverage.py --from A --to B --top 25            # limit method rows
"""

import argparse
import json
import os
import sqlite3

DB_NAME = "coverage.db"

METHOD_SECTIONS = [
    "newly_covered",
    "improved",
    "regressed",
    "still_uncovered",
    "newly_added",
    "removed",
]


def get_db():
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DB_NAME)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    return db


def pct(covered, missed):
    total = covered + missed
    return round(100 * covered / total, 2) if total else 0.0


def list_builds(db):
    rows = db.execute(
        "SELECT id, build_id, date, source FROM build_refs ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


def resolve_build(db, build_id):
    row = db.execute(
        "SELECT id, build_id, date, source FROM build_refs WHERE build_id=?",
        (build_id,),
    ).fetchone()
    return dict(row) if row else None


def _module_diff_rows(db, from_id, to_id):
    return db.execute(
        """
        SELECT mb1.line_coverage  AS line_from,
               mb1.branch_coverage AS branch_from,
               mb1.line_covered   AS line_covered_from,
               mb1.line_missed    AS line_missed_from,
               mb1.branch_covered AS branch_covered_from,
               mb1.branch_missed  AS branch_missed_from,
               mb2.line_coverage  AS line_to,
               mb2.branch_coverage AS branch_to,
               mb2.line_covered   AS line_covered_to,
               mb2.line_missed    AS line_missed_to,
               mb2.branch_covered AS branch_covered_to,
               mb2.branch_missed  AS branch_missed_to,
               mr.module_id, m.name AS module_name
        FROM module_builds mb1
        JOIN module_builds mb2 ON mb1.module_id = mb2.module_id
        JOIN module_refs mr ON mb1.module_id = mr.id
        JOIN modules m ON mb1.module_id = m.id
        WHERE mb1.build_id=? AND mb2.build_id=?
        """,
        (from_id, to_id),
    ).fetchall()


def _package_diff_rows(db, from_id, to_id):
    return db.execute(
        """
        SELECT pb1.line_coverage  AS line_from,
               pb1.branch_coverage AS branch_from,
               pb1.line_covered   AS line_covered_from,
               pb1.line_missed    AS line_missed_from,
               pb1.branch_covered AS branch_covered_from,
               pb1.branch_missed  AS branch_missed_from,
               pb2.line_coverage  AS line_to,
               pb2.branch_coverage AS branch_to,
               pb2.line_covered   AS line_covered_to,
               pb2.line_missed    AS line_missed_to,
               pb2.branch_covered AS branch_covered_to,
               pb2.branch_missed  AS branch_missed_to,
               p.name AS package_name, mr.module_id, m.name AS module_name
        FROM package_builds pb1
        JOIN package_builds pb2 ON pb1.package_id = pb2.package_id
        JOIN packages p ON pb1.package_id = p.id
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
        WHERE pb1.build_id=? AND pb2.build_id=?
        """,
        (from_id, to_id),
    ).fetchall()


def _method_map(db, build_id):
    """method_id -> dict of coverage counters + identity for a single build."""
    rows = db.execute(
        """
        SELECT mb.method_id, mb.line_covered, mb.line_missed,
               mb.branch_covered, mb.branch_missed,
               m.name AS method_name, m.line AS method_line,
               c.name AS class_name, p.name AS package_name,
               mr.module_id, mo.name AS module_name
        FROM method_builds mb
        JOIN methods m ON mb.method_id = m.id
        JOIN classes c ON m.class_id = c.id
        JOIN packages p ON c.package_id = p.id
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules mo ON mr.id = mo.id
        WHERE mb.build_id=?
        """,
        (build_id,),
    ).fetchall()
    return {
        r["method_id"]: {
            "method_name": r["method_name"],
            "method_line": r["method_line"],
            "class_name": r["class_name"],
            "package_name": r["package_name"],
            "module_id": r["module_id"],
            "module_name": r["module_name"],
            "line_covered": r["line_covered"] or 0,
            "line_missed": r["line_missed"] or 0,
            "branch_covered": r["branch_covered"] or 0,
            "branch_missed": r["branch_missed"] or 0,
        }
        for r in rows
    }


def _classify_methods(from_map, to_map):
    sections = {s: [] for s in METHOD_SECTIONS}
    all_ids = set(from_map) | set(to_map)

    for mid in all_ids:
        a = from_map.get(mid)
        b = to_map.get(mid)
        if a is None:
            entry = dict(b)
            entry["line_covered_from"] = entry["line_missed_from"] = None
            entry["branch_covered_from"] = entry["branch_missed_from"] = None
            entry["line_covered_to"] = b["line_covered"]
            entry["line_missed_to"] = b["line_missed"]
            entry["branch_covered_to"] = b["branch_covered"]
            entry["branch_missed_to"] = b["branch_missed"]
            entry["line_coverage_from"] = None
            entry["line_coverage_to"] = pct(b["line_covered"], b["line_missed"])
            entry["line_delta"] = entry["line_coverage_to"]
            sections["newly_added"].append(entry)
            continue
        if b is None:
            entry = dict(a)
            entry["line_covered_from"] = a["line_covered"]
            entry["line_missed_from"] = a["line_missed"]
            entry["branch_covered_from"] = a["branch_covered"]
            entry["branch_missed_from"] = a["branch_missed"]
            entry["line_covered_to"] = entry["line_missed_to"] = None
            entry["branch_covered_to"] = entry["branch_missed_to"] = None
            entry["line_coverage_from"] = pct(a["line_covered"], a["line_missed"])
            entry["line_coverage_to"] = None
            entry["line_delta"] = -entry["line_coverage_from"]
            sections["removed"].append(entry)
            continue

        entry = dict(b)
        entry["line_covered_from"] = a["line_covered"]
        entry["line_missed_from"] = a["line_missed"]
        entry["line_covered_to"] = b["line_covered"]
        entry["line_missed_to"] = b["line_missed"]
        entry["branch_covered_from"] = a["branch_covered"]
        entry["branch_missed_from"] = a["branch_missed"]
        entry["branch_covered_to"] = b["branch_covered"]
        entry["branch_missed_to"] = b["branch_missed"]
        t1 = a["line_covered"] + a["line_missed"]
        t2 = b["line_covered"] + b["line_missed"]
        p1 = pct(a["line_covered"], a["line_missed"])
        p2 = pct(b["line_covered"], b["line_missed"])
        entry["line_coverage_from"] = p1
        entry["line_coverage_to"] = p2
        entry["line_delta"] = round(p2 - p1, 2)

        newly_covered = t1 > 0 and a["line_covered"] == 0 and b["line_covered"] > 0
        newly_uncovered = t2 > 0 and b["line_covered"] == 0 and a["line_covered"] > 0

        if newly_covered:
            sections["newly_covered"].append(entry)
        elif newly_uncovered:
            sections["regressed"].append(entry)
        elif p2 < p1 and t1 > 0 and t2 > 0:
            sections["regressed"].append(entry)
        elif p2 > p1 and t1 > 0 and t2 > 0:
            sections["improved"].append(entry)
        elif a["line_covered"] == 0 and b["line_covered"] == 0:
            sections["still_uncovered"].append(entry)

    sections["newly_covered"].sort(
        key=lambda m: (m["line_delta"], m["line_covered_to"]), reverse=True
    )
    sections["improved"].sort(
        key=lambda m: (
            m["line_delta"], m["line_covered_to"] - m["line_covered_from"]
        ),
        reverse=True,
    )
    sections["regressed"].sort(
        key=lambda m: (
            m["line_delta"], m["line_covered_from"] - m["line_covered_to"]
        ),
    )
    sections["still_uncovered"].sort(
        key=lambda m: (m["line_delta"], m["line_missed_to"]), reverse=True
    )
    sections["newly_added"].sort(
        key=lambda m: (m["line_delta"], m["line_covered"] + m["line_missed"]),
        reverse=True,
    )
    sections["removed"].sort(
        key=lambda m: (m["line_delta"], m["line_covered"] + m["line_missed"]),
    )
    return sections


def diff_builds(db, from_build_id, to_build_id, top=100, top_packages=200):
    from_build = resolve_build(db, from_build_id)
    to_build = resolve_build(db, to_build_id)
    if from_build is None or to_build is None:
        raise KeyError("Unknown build id (use --list to see available builds)")

    f_id, t_id = from_build["id"], to_build["id"]

    # ---- aggregate summary from module_builds ----
    def _sums(build_ref_id):
        row = db.execute(
            "SELECT SUM(line_covered) lc, SUM(line_missed) lm,"
            " SUM(branch_covered) bc, SUM(branch_missed) bm"
            " FROM module_builds WHERE build_id=?",
            (build_ref_id,),
        ).fetchone()
        return {
            "line_covered": row["lc"] or 0,
            "line_missed": row["lm"] or 0,
            "branch_covered": row["bc"] or 0,
            "branch_missed": row["bm"] or 0,
        }

    s1, s2 = _sums(f_id), _sums(t_id)
    summary = {
        "line_coverage_from": pct(s1["line_covered"], s1["line_missed"]),
        "line_coverage_to": pct(s2["line_covered"], s2["line_missed"]),
        "branch_coverage_from": pct(s1["branch_covered"], s1["branch_missed"]),
        "branch_coverage_to": pct(s2["branch_covered"], s2["branch_missed"]),
        "line_covered_from": s1["line_covered"],
        "line_missed_from": s1["line_missed"],
        "line_covered_to": s2["line_covered"],
        "line_missed_to": s2["line_missed"],
        "branch_covered_from": s1["branch_covered"],
        "branch_missed_from": s1["branch_missed"],
        "branch_covered_to": s2["branch_covered"],
        "branch_missed_to": s2["branch_missed"],
    }
    summary["line_delta"] = round(summary["line_coverage_to"] - summary["line_coverage_from"], 2)
    summary["branch_delta"] = round(
        summary["branch_coverage_to"] - summary["branch_coverage_from"], 2
    )

    # ---- modules ----
    modules = []
    for r in _module_diff_rows(db, f_id, t_id):
        modules.append({
            "module_id": r["module_id"],
            "module_name": r["module_name"],
            "line_coverage_from": r["line_from"],
            "line_coverage_to": r["line_to"],
            "line_delta": round(r["line_to"] - r["line_from"], 2),
            "line_covered_from": r["line_covered_from"],
            "line_missed_from": r["line_missed_from"],
            "line_covered_to": r["line_covered_to"],
            "line_missed_to": r["line_missed_to"],
            "branch_coverage_from": r["branch_from"],
            "branch_coverage_to": r["branch_to"],
            "branch_delta": round(r["branch_to"] - r["branch_from"], 2),
        })
    modules.sort(key=lambda m: (m["line_delta"], m["branch_delta"]))

    # ---- packages ----
    packages = []
    for r in _package_diff_rows(db, f_id, t_id):
        packages.append({
            "module_id": r["module_id"],
            "module_name": r["module_name"],
            "package_name": r["package_name"],
            "line_coverage_from": r["line_from"],
            "line_coverage_to": r["line_to"],
            "line_delta": round(r["line_to"] - r["line_from"], 2),
            "branch_delta": round(r["branch_to"] - r["branch_from"], 2),
            "line_covered_from": r["line_covered_from"],
            "line_missed_from": r["line_missed_from"],
            "line_covered_to": r["line_covered_to"],
            "line_missed_to": r["line_missed_to"],
        })
    packages.sort(key=lambda p: (p["line_delta"], p["branch_delta"]))

    # ---- methods ----
    from_map = _method_map(db, f_id)
    to_map = _method_map(db, t_id)
    method_sections = _classify_methods(from_map, to_map)

    counts = {
        "modules_changed": sum(1 for m in modules if m["line_delta"] != 0),
        "packages_changed": sum(1 for p in packages if p["line_delta"] != 0),
        "modules_total": len(modules),
        "packages_total": len(packages),
    }
    for name in METHOD_SECTIONS:
        counts[name] = len(method_sections[name])
    counts["methods_in_from"] = len(from_map)
    counts["methods_in_to"] = len(to_map)

    return {
        "from_build": {"id": from_build["build_id"], "date": from_build["date"], "source": from_build["source"]},
        "to_build": {"id": to_build["build_id"], "date": to_build["date"], "source": to_build["source"]},
        "summary": summary,
        "modules": modules,
        "packages": packages[:top_packages],
        "methods": {k: v[:top] for k, v in method_sections.items()},
        "counts": counts,
        "has_method_history": counts["methods_in_from"] > 0 or counts["methods_in_to"] > 0,
    }


# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------

def _fmt(v):
    return "" if v is None else f"{v:.2f}"


def _csv_cell(val):
    if val is None:
        return ""
    s = str(val)
    if "," in s or '"' in s or "\n" in s:
        return '"' + s.replace('"', '""') + '"'
    return s


def _method_row(m):
    return [
        m["module_id"], m["module_name"], m["package_name"],
        f'{m["class_name"]}.{m["method_name"]}', m["method_line"],
        m["line_coverage_from"], m["line_coverage_to"], m["line_delta"],
        m["line_covered_from"], m["line_missed_from"],
        m["line_covered_to"], m["line_missed_to"],
        m["branch_covered_from"], m["branch_missed_from"],
        m["branch_covered_to"], m["branch_missed_to"],
    ]


METHOD_CSV_HEADERS = [
    "Module ID", "Module Name", "Package Name", "Method", "Line",
    "Line % (from)", "Line % (to)", "Line Delta",
    "Covered (from)", "Missed (from)", "Covered (to)", "Missed (to)",
    "Branches Covered (from)", "Branches Missed (from)",
    "Branches Covered (to)", "Branches Missed (to)",
]


def to_csv(data):
    lines = []

    def section(title, headers, rows):
        lines.append(title)
        lines.append(",".join(headers))
        for r in rows:
            lines.append(",".join(_csv_cell(v) for v in r))
        lines.append("")

    section("Builds",
            ["From Build", "From Date", "To Build", "To Date"],
            [[data["from_build"]["id"], data["from_build"]["date"],
              data["to_build"]["id"], data["to_build"]["date"]]])

    s = data["summary"]
    section("Summary",
            ["Metric", "From", "To", "Delta"],
            [
                ["Line Coverage %", _fmt(s["line_coverage_from"]), _fmt(s["line_coverage_to"]), _fmt(s["line_delta"])],
                ["Branch Coverage %", _fmt(s["branch_coverage_from"]), _fmt(s["branch_coverage_to"]), _fmt(s["branch_delta"])],
                ["Lines Covered", s["line_covered_from"], s["line_covered_to"], s["line_covered_to"] - s["line_covered_from"]],
                ["Lines Missed", s["line_missed_from"], s["line_missed_to"], s["line_missed_to"] - s["line_missed_from"]],
            ])

    section("Modules",
            ["Module ID", "Module Name", "Line % (from)", "Line % (to)", "Line Delta",
             "Branch % (from)", "Branch % (to)", "Branch Delta", "Covered (from)", "Missed (from)", "Covered (to)", "Missed (to)"],
            [[m["module_id"], m["module_name"], _fmt(m["line_coverage_from"]), _fmt(m["line_coverage_to"]),
              _fmt(m["line_delta"]), _fmt(m["branch_coverage_from"]), _fmt(m["branch_coverage_to"]),
              _fmt(m["branch_delta"]), m["line_covered_from"], m["line_missed_from"],
              m["line_covered_to"], m["line_missed_to"]] for m in data["modules"]])

    section("Packages",
            ["Module ID", "Module Name", "Package Name", "Line % (from)", "Line % (to)", "Line Delta",
             "Covered (from)", "Missed (from)", "Covered (to)", "Missed (to)"],
            [[p["module_id"], p["module_name"], p["package_name"], _fmt(p["line_coverage_from"]),
              _fmt(p["line_coverage_to"]), _fmt(p["line_delta"]), p["line_covered_from"],
              p["line_missed_from"], p["line_covered_to"], p["line_missed_to"]] for p in data["packages"]])

    if data["has_method_history"]:
        for name in METHOD_SECTIONS:
            section(f"Methods - {name.replace('_', ' ').title()} ({data['counts'][name]})",
                    METHOD_CSV_HEADERS, [_method_row(m) for m in data["methods"][name]])
    else:
        lines.append("Methods")
        lines.append("No method-level history stored for these builds (re-run the extraction without --no-build).")
        lines.append("")

    return "\n".join(lines)


def to_text(data):
    s = data["summary"]
    out = []
    out.append(f"Diff: {data['from_build']['id']} ({data['from_build']['date']})  ->  "
               f"{data['to_build']['id']} ({data['to_build']['date']})")
    out.append("=" * 70)
    out.append(f"Line coverage   : {_fmt(s['line_coverage_from'])}%  ->  {_fmt(s['line_coverage_to'])}%   "
               f"(delta {_fmt(s['line_delta'])}pp)")
    out.append(f"Branch coverage : {_fmt(s['branch_coverage_from'])}%  ->  {_fmt(s['branch_coverage_to'])}%   "
               f"(delta {_fmt(s['branch_delta'])}pp)")
    out.append("")
    out.append(f"Modules changed : {data['counts']['modules_changed']} / {data['counts']['modules_total']}")
    out.append(f"Packages changed: {data['counts']['packages_changed']} / {data['counts']['packages_total']}")

    if data["has_method_history"]:
        out.append("")
        out.append("Method-level changes:")
        for name in METHOD_SECTIONS:
            out.append(f"  {name.replace('_', ' ').title():<18}: {data['counts'][name]}")

    out.append("")
    out.append("Worst modules (by line delta):")
    out.append(f"  {'Module':<45} {'From':>7} {'To':>7} {'Delta':>7} {'BranchΔ':>8}")
    for m in data["modules"][:10]:
        out.append(f"  {m['module_name'][:45]:<45} {_fmt(m['line_coverage_from']):>7} "
                   f"{_fmt(m['line_coverage_to']):>7} {_fmt(m['line_delta']):>7} "
                   f"{_fmt(m['branch_delta']):>8}")

    if data["has_method_history"]:
        for name in ("newly_covered", "regressed", "still_uncovered"):
            rows = data["methods"][name]
            out.append("")
            out.append(f"Top {len(rows)} {name.replace('_', ' ')}:")
            out.append(f"  {'Method':<60} {'L% from':>8} {'L% to':>8} {'Lines→':>8}")
            for m in rows:
                out.append(f"  {m['class_name']}.{m['method_name']:<55} "
                           f"{_fmt(m['line_coverage_from']):>8} {_fmt(m['line_coverage_to']):>8} "
                           f"{m['line_covered_to']:>8}")
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description="Compare two coverage builds")
    parser.add_argument("--from", dest="from_build", help="Source build id")
    parser.add_argument("--to", dest="to_build", help="Target build id")
    parser.add_argument("--list", action="store_true", help="List available builds and exit")
    parser.add_argument("--format", choices=["text", "json", "csv"], default="text")
    parser.add_argument("-o", "--output", help="Write to file instead of stdout")
    parser.add_argument("--top", type=int, default=100, help="Method rows per section (default: 100)")
    parser.add_argument("--top-packages", type=int, default=200)
    args = parser.parse_args()

    db = get_db()
    try:
        if args.list or (not args.from_build and not args.to_build):
            print(f"{'Build ID':<24} {'Date':<12} {'Source':<6} {'Ref ID':<6}")
            for b in list_builds(db):
                print(f"{b['build_id']:<24} {b['date']:<12} {b['source']:<6} {b['id']:<6}")
            return

        data = diff_builds(db, args.from_build, args.to_build, top=args.top,
                           top_packages=args.top_packages)
        if args.format == "json":
            text = json.dumps(data, indent=2, ensure_ascii=False)
        elif args.format == "csv":
            text = to_csv(data)
        else:
            text = to_text(data)
    except KeyError as e:
        print(f"Error: {e}")
        return
    finally:
        db.close()

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Written to {args.output}")
    else:
        print(text)


if __name__ == "__main__":
    main()
