#!/usr/bin/env python3
"""
Solife Coverage Dashboard — Build-to-Build Diff PDF Report
Renders a condensed PDF comparing two historical coverage builds, styled to
match the general coverage report (report.py) — same HTML→wkhtmltopdf pipeline.

Usage:
    python3 report_diff.py --from build-A --to build-B -o diff.pdf
    python3 report_diff.py --from build-A --to build-B --top 100 --top-packages 200
    python3 report_diff.py --from build-A --to build-B --serve     # write HTML for debugging

Exit codes: 0 on success, 2 on bad/unknown build ids.
"""

import argparse
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import diff_coverage

DB_NAME = "coverage.db"
FRAMING = "selmiskander0.8@gmail.com"
RED = "#C8102E"
BLACK = "#111214"
WHITE = "#FFFFFF"
GRAY_BG = "#f7f7f8"
GRAY_TEXT = "#6B7280"

METHOD_SECTIONS = [
    ("newly_covered", "Newly Covered", "#16A34A"),
    ("improved", "Improved", "#16A34A"),
    ("regressed", "Regressed", "#DC2626"),
    ("still_uncovered", "Still Uncovered", "#6B7280"),
    ("newly_added", "Newly Added", "#2563EB"),
    ("removed", "Removed", "#7C3AED"),
]


def get_db():
    db_path = Path(__file__).parent / DB_NAME
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def fmt_pct(val):
    return "" if val is None else f"{val:.2f}%"


def fmt_int(val):
    return "" if val is None else f"{val:,}"


def signed(val):
    return "" if val is None else f"{val:+.2f}"


def severity_color(val):
    if val is None:
        return "#9CA3AF"
    if val >= 80:
        return "#16A34A"
    if val >= 60:
        return "#6B7280"
    if val >= 40:
        return "#E97316"
    if val >= 20:
        return "#DC2626"
    return "#991B1B"


def delta_color(val):
    if val is None or abs(val) <= 0.01:
        return GRAY_TEXT
    return "#16A34A" if val > 0 else "#DC2626"


def build_html(data):
    now = datetime.now()
    date_str = now.strftime("%B %d, %Y at %H:%M")
    s = data["summary"]
    fb, tb = data["from_build"], data["to_build"]
    counts = data["counts"]
    method_available = data["has_method_history"]

    # Trend rows (bar from → bar to), mirroring report.py's Coverage Trend
    def bar_html(pct, height="6px", rounded="2px"):
        c = severity_color(pct)
        w = max(min(pct, 100), 0)
        return (f'<div style="background:#E5E7EB;height:{height};border-radius:{rounded};'
                f'width:100%;overflow:hidden">'
                f'<div style="background:{c};height:{height};border-radius:{rounded};width:{w}%"></div></div>')

    def trend_row(label, f_pct, t_pct, delta, f_color=None, t_color=None, f_alt=GRAY_TEXT, t_alt=None):
        f_c = severity_color(f_pct) if f_color is None else f_color
        t_c = severity_color(t_pct) if t_color is None else t_color
        return f"""
        <div class="trend-row">
            <div class="trend-label">{label}</div>
            <div class="trend-track">{bar_html(f_pct)}</div>
            <div class="trend-pct" style="color:{f_c}">{fmt_pct(f_pct)}</div>
            <div style="font-size:6.5pt;color:{GRAY_TEXT}">&rarr;</div>
            <div class="trend-track">{bar_html(t_pct)}</div>
            <div class="trend-pct" style="color:{t_c}">{fmt_pct(t_pct)}</div>
            <div style="width:14mm;text-align:right;font-size:6.5pt;font-weight:700;color:{delta_color(delta)}">{signed(delta)} pp</div>
        </div>"""

    mods = data["modules"]
    pkgs = data["packages"]

    # Fit limits — one part per page, matching report.py's bounded pages
    MOD_COLS = 3
    MOD_ROWS_PER_COL = 30
    PKG_ROWS = 36
    METHOD_ROWS = 36

    worst = best = None
    drops = [m for m in mods if m["line_delta"] < -0.01]
    gains = [m for m in mods if m["line_delta"] > 0.01]
    if drops:
        worst = min(drops, key=lambda m: m["line_delta"])
    if gains:
        best = max(gains, key=lambda m: m["line_delta"])

    callout_parts = []
    if best:
        callout_parts.append(
            f"Best gain: <strong>{best['module_name'].replace('BSB Solife :: ', '')}</strong> "
            f"({fmt_pct(best['line_coverage_from'])} &rarr; {fmt_pct(best['line_coverage_to'])}, "
            f"&Delta; {signed(best['line_delta'])} pp)."
        )
    if worst:
        callout_parts.append(
            f"Biggest drop: <strong>{worst['module_name'].replace('BSB Solife :: ', '')}</strong> "
            f"({fmt_pct(worst['line_coverage_from'])} &rarr; {fmt_pct(worst['line_coverage_to'])}, "
            f"&Delta; {signed(worst['line_delta'])} pp)."
        )
    if not callout_parts:
        callout_parts.append("No modules moved more than 0.01pp in this range.")
    range_callout = f"<div class='callout mt-1'><strong>Range highlights.</strong> {' '.join(callout_parts)}</div>"

    # Modules — 3-column directory, worst Δ first, limited to what fits one page
    shown_mods = mods[:MOD_COLS * MOD_ROWS_PER_COL]

    def module_col_table(col):
        rows = "".join(
            f"""<tr>
                <td style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:35mm">{m["module_name"].replace("BSB Solife :: ", "")}</td>
                <td class="num" style="color:{severity_color(m["line_coverage_from"])}">{fmt_pct(m["line_coverage_from"])}</td>
                <td class="num" style="color:{severity_color(m["line_coverage_to"])}">{fmt_pct(m["line_coverage_to"])}</td>
                <td class="num" style="color:{delta_color(m["line_delta"])}">{signed(m["line_delta"])}</td>
            </tr>"""
            for m in col
        )
        return f"""<div class="col"><table>
            <tr><th>Module</th><th class="num">L% from</th><th class="num">L% to</th><th class="num">&Delta;</th></tr>
            {rows if rows else f'<tr><td colspan="4" style="color:{GRAY_TEXT}">None.</td></tr>'}
        </table></div>"""

    module_cols = "".join(
        module_col_table(shown_mods[i::MOD_COLS]) for i in range(MOD_COLS)
    )

    # Packages — single table, worst Δ first, limited to fit one page
    shown_pkgs = pkgs[:PKG_ROWS]
    package_rows = "".join(
        f"""<tr>
            <td style="max-width:45mm;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{p["module_name"].replace("BSB Solife :: ", "")}</td>
            <td style="max-width:55mm;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{p["package_name"]}</td>
            <td class="num">{fmt_pct(p["line_coverage_from"])}</td>
            <td class="num">{fmt_pct(p["line_coverage_to"])}</td>
            <td class="num" style="color:{delta_color(p["line_delta"])}">{signed(p["line_delta"])}</td>
        </tr>"""
        for p in shown_pkgs
    )

    # Method sections — one per page, only non-empty parts (report.py skips empty)
    def method_section(key, label, accent):
        rows = data["methods"][key]
        if not rows:
            return ""
        shown = rows[:METHOD_ROWS]
        body = "".join(
            f"""<tr>
                <td style="max-width:85mm;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{m["class_name"]}.{m["method_name"]}</td>
                <td class="num">{m["method_line"]}</td>
                <td class="num">{fmt_pct(m["line_coverage_from"])}</td>
                <td class="num">{fmt_pct(m["line_coverage_to"])}</td>
                <td class="num" style="color:{delta_color(m["line_delta"])}">{signed(m["line_delta"])}</td>
                <td class="num">{fmt_int(m["line_covered_from"])} &rarr; {fmt_int(m["line_covered_to"])}</td>
            </tr>"""
            for m in shown
        )
        return f"""
        <div class="page">
        <div class="header-band-sm">
            <h1>{label}</h1>
            <div class="meta">showing {len(shown)} of {counts[key]} methods</div>
        </div>
        <div class="content">
            <table>
                <tr><th>Method</th><th class="num">Line</th><th class="num">L% (from)</th><th class="num">L% (to)</th><th class="num">&Delta;</th><th class="num">Covered lines</th></tr>
                {body}
            </table>
        </div>
        </div>"""

    method_pages = "\n".join(
        method_section(k, lbl, acc) for k, lbl, acc in METHOD_SECTIONS
    ) if method_available else ""

    H = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
@page {{ margin: 0; }}
html, body {{ margin: 0; padding: 0; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ font-family: Helvetica, Arial, sans-serif; color: #1F2937; background: {WHITE}; font-size: 12pt; line-height: 1.3; }}
.page {{ padding: 0; position: relative; page-break-after: always; min-height: 100vh; }}
.content {{ padding: 8mm 14mm 10mm 14mm; }}
/* Header band (page 1 — tall) */
.header-band {{ background: {BLACK}; color: {WHITE}; padding: 6mm 14mm 5mm 14mm; border-bottom: 3px solid {RED}; }}
.header-band h1 {{ font-size: 21pt; font-weight: 700; letter-spacing: -0.3px; }}
.header-band .sub {{ font-size: 10pt; color: #9CA3AF; margin-top: 1.5mm; }}
.header-band .sub span {{ color: {WHITE}; }}
.header-band .meta {{ display: flex; gap: 6mm; margin-top: 2mm; font-size: 9pt; color: #D1D5DB; }}

/* Header band small (continuation pages) */
.header-band-sm {{ background: {BLACK}; color: {WHITE}; padding: 4mm 14mm 3mm 14mm; border-bottom: 3px solid {RED}; }}
.header-band-sm h1 {{ font-size: 16pt; font-weight: 700; }}
.header-band-sm .meta {{ display: flex; gap: 5mm; margin-top: 1mm; font-size: 9pt; color: #D1D5DB; }}

/* Section title with red left border */
.section-title {{ font-size: 14pt; font-weight: 700; color: {BLACK}; border-left: 3px solid {RED}; padding-left: 3mm; margin-bottom: 2.5mm; margin-top: 3mm; }}
.section-title:first-of-type {{ margin-top: 0; }}

/* Cards */
.card-grid {{ display: flex; gap: 3mm; margin-bottom: 3mm; }}
.card {{ background: {GRAY_BG}; border-radius: 3px; padding: 3mm 3.5mm; flex: 1; }}
.card .label {{ font-size: 9pt; text-transform: uppercase; color: {GRAY_TEXT}; letter-spacing: 0.3px; }}
.card .value {{ font-size: 18pt; font-weight: 700; margin-top: 0.5mm; }}
.card-sm {{ padding: 2.5mm 3.5mm; }}
.card-sm .label {{ font-size: 8pt; }}
.card-sm .value {{ font-size: 14pt; }}

/* Trend rows */
.trend-row {{ display: flex; align-items: center; gap: 2mm; margin-bottom: 1.5mm; }}
.trend-label {{ width: 22mm; font-size: 9pt; color: {GRAY_TEXT}; }}
.trend-track {{ flex: 1; }}
.trend-pct {{ width: 14mm; text-align: right; font-size: 10pt; font-weight: 700; }}

/* Callout */
.callout {{ background: #FEF2F2; border-left: 3px solid {RED}; padding: 3mm 3.5mm; font-size: 10pt; color: #7F1D1D; line-height: 1.4; }}
.callout strong {{ color: #991B1B; }}

/* Stat strip */
.stat-strip {{ display: flex; gap: 0; border: 1px solid #E5E7EB; border-radius: 3px; overflow: hidden; }}
.stat-item {{ flex: 1; text-align: center; padding: 2mm 1.5mm; border-right: 1px solid #E5E7EB; }}
.stat-item:last-child {{ border-right: none; }}
.stat-item .num {{ font-size: 15pt; font-weight: 700; }}
.stat-item .lbl {{ font-size: 8pt; color: {GRAY_TEXT}; text-transform: uppercase; letter-spacing: 0.2px; }}

/* Multi-column layouts */
.col2 {{ display: flex; gap: 8mm; }}
.col3 {{ display: flex; gap: 7mm; }}
.col {{ flex: 1; min-width: 0; }}
.col + .col {{ padding-left: 4mm; border-left: 1px solid #E5E7EB; }}

/* Tables */
table {{ width: 100%; border-collapse: collapse; font-size: 9pt; line-height: 1.15; }}
th {{ text-align: left; font-weight: 600; color: {GRAY_TEXT}; font-size: 8pt; text-transform: uppercase; letter-spacing: 0.3px; padding: 1mm 0.8mm; border-bottom: 1px solid #E5E7EB; }}
td {{ padding: 0.7mm 0.8mm; border-bottom: 1px solid #F3F4F6; }}
td:first-child, th:first-child {{ padding-left: 0; }}
td:last-child, th:last-child {{ padding-right: 0; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; }}

/* Utility */
.mt-1 {{ margin-top: 2mm; }}
.mb-2 {{ margin-bottom: 4mm; }}
.flex {{ display: flex; }}
.items-center {{ align-items: center; }}
.gap-1 {{ gap: 2mm; }}
.text-muted {{ color: {GRAY_TEXT}; }}
.text-sm {{ font-size: 9pt; }}
</style>
</head>
<body>

<!-- ============================================================ PAGE 1 -->
<div class="page">
<div class="header-band">
    <h1>Solife Coverage Dashboard</h1>
    <div class="sub"><span>Build-to-Build Coverage Diff</span> &mdash; {fb["id"]} &rarr; {tb["id"]} &mdash; Generated {date_str}</div>
    <div class="meta">
        <div>From: <strong>{fb["date"]}</strong></div>
        <div>To: <strong>{tb["date"]}</strong></div>
        <div>Source: <strong>{fb["source"]} &rarr; {tb["source"]}</strong></div>
        <div>Framing: <strong>{FRAMING}</strong></div>
    </div>
</div>
<div class="content">
    <div class="section-title">Coverage Diff Summary</div>
    <div class="card-grid">
        <div class="card"><div class="label">Line Coverage</div><div class="value" style="color:{severity_color(s["line_coverage_to"])}">{fmt_pct(s["line_coverage_from"])} &rarr; {fmt_pct(s["line_coverage_to"])}</div><div class="label" style="color:{delta_color(s["line_delta"])}">Δ {signed(s["line_delta"])} pp</div></div>
        <div class="card"><div class="label">Branch Coverage</div><div class="value" style="color:{severity_color(s["branch_coverage_to"])}">{fmt_pct(s["branch_coverage_from"])} &rarr; {fmt_pct(s["branch_coverage_to"])}</div><div class="label" style="color:{delta_color(s["branch_delta"])}">Δ {signed(s["branch_delta"])} pp</div></div>
        <div class="card"><div class="label">Modules Changed</div><div class="value">{counts["modules_changed"]} / {len(mods)}</div><div class="label">packages {counts["packages_changed"]}</div></div>
        <div class="card"><div class="label">Lines Covered</div><div class="value" style="font-size:14pt">{fmt_int(s["line_covered_from"])} &rarr; {fmt_int(s["line_covered_to"])}</div><div class="label">missed {fmt_int(s["line_missed_from"])} &rarr; {fmt_int(s["line_missed_to"])}</div></div>
    </div>

    <div class="col2">
        <div class="col">
            <div class="section-title">Coverage Trend</div>
            {trend_row("Line", s["line_coverage_from"], s["line_coverage_to"], s["line_delta"])}
            {trend_row("Branch", s["branch_coverage_from"], s["branch_coverage_to"], s["branch_delta"])}
        </div>
        <div class="col">
            <div class="section-title">What Changed</div>
            {range_callout}
            <div class="callout mt-1" style="background:{GRAY_BG};border-left-color:{GRAY_TEXT};color:#374151"><strong style="color:{BLACK}">Effective vs raw.</strong> The interfaces module and JaCoCo exclusion patterns (constants, abstracts, generated code) are subtracted from effective coverage; raw counts everything.</div>
        </div>
    </div>

    <div class="section-title">Method Changes</div>
    <div class="stat-strip">
        <div class="stat-item"><div class="num" style="color:#16A34A">{counts["newly_covered"]}</div><div class="lbl">Newly Covered</div></div>
        <div class="stat-item"><div class="num" style="color:#16A34A">{counts["improved"]}</div><div class="lbl">Improved</div></div>
        <div class="stat-item"><div class="num" style="color:#DC2626">{counts["regressed"]}</div><div class="lbl">Regressed</div></div>
        <div class="stat-item"><div class="num" style="color:{GRAY_TEXT}">{counts["still_uncovered"]}</div><div class="lbl">Still Uncovered</div></div>
        <div class="stat-item"><div class="num" style="color:#2563EB">{counts["newly_added"]}</div><div class="lbl">Newly Added</div></div>
        <div class="stat-item"><div class="num" style="color:#7C3AED">{counts["removed"]}</div><div class="lbl">Removed</div></div>
    </div>
</div>
</div>

<!-- ============================================================ PAGE 2 -->
<div class="page">
<div class="header-band-sm">
    <h1>Modules Changed</h1>
    <div class="meta">showing {len(shown_mods)} of {len(mods)} modules &mdash; sorted by line &Delta; (worst first)</div>
</div>
<div class="content">
    <div class="col3">
        {module_cols}
    </div>
</div>
</div>

<!-- ============================================================ PAGE 3 -->
<div class="page">
<div class="header-band-sm">
    <h1>Packages Changed</h1>
    <div class="meta">showing {len(shown_pkgs)} of {counts["packages_total"]} packages &mdash; sorted by line &Delta; (worst first)</div>
</div>
<div class="content">
    <table>
        <tr><th>Module</th><th>Package</th><th class="num">Line % (from)</th><th class="num">Line % (to)</th><th class="num">Line Δ</th></tr>
        {package_rows if package_rows else f'<tr><td colspan="5" style="color:{GRAY_TEXT}">No packages to compare.</td></tr>'}
    </table>
</div>
</div>

<!-- ============================================================ METHOD PAGES -->
{method_pages if method_available else f'''
<div class="page">
<div class="header-band-sm">
    <h1>Method-Level Changes</h1>
    <div class="meta">No method history</div>
</div>
<div class="content">
    <div class="callout mt-1"><strong>No method-level history stored for these builds.</strong> Re-run the extraction (without --no-build) so scan builds persist per-method coverage.</div>
</div>
</div>'''}

</body>
</html>"""

    return H


def generate_pdf(html, output_path):
    with tempfile.NamedTemporaryFile(mode="w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html)
        html_path = f.name

    try:
        result = subprocess.run([
            "wkhtmltopdf",
            "--page-width", "338mm",
            "--page-height", "190mm",
            "--disable-smart-shrinking",
            "--margin-top", "0",
            "--margin-bottom", "0",
            "--margin-left", "0",
            "--margin-right", "0",
            "--encoding", "UTF-8",
            "--enable-local-file-access",
            "--no-stop-slow-scripts",
            "--javascript-delay", "500",
            html_path,
            output_path,
        ], capture_output=True, text=True)
        if result.returncode != 0:
            print("wkhtmltopdf stderr:", result.stderr, file=sys.stderr)
            raise RuntimeError(f"wkhtmltopdf failed with code {result.returncode}")
        print(f"PDF written to {output_path}")
    finally:
        os.unlink(html_path)


def main():
    parser = argparse.ArgumentParser(description="Generate a build-to-build diff PDF report")
    parser.add_argument("--from", dest="from_build", help="Source build id")
    parser.add_argument("--to", dest="to_build", help="Target build id")
    parser.add_argument("--top", type=int, default=100, help="Method rows per section (default: 100)")
    parser.add_argument("--top-packages", type=int, default=200)
    parser.add_argument("-o", "--output", default=None, help="Output PDF path")
    parser.add_argument("--serve", action="store_true", help="Write HTML instead of PDF (for debugging)")
    args = parser.parse_args()

    if not args.from_build or not args.to_build:
        print("Missing --from/--to build ids", file=sys.stderr)
        sys.exit(2)

    db = get_db()
    try:
        data = diff_coverage.diff_builds(
            db, args.from_build, args.to_build,
            top=args.top, top_packages=args.top_packages,
        )
    except KeyError as e:
        print(f"Unknown build id: {e}", file=sys.stderr)
        sys.exit(2)
    finally:
        db.close()

    html = build_html(data)

    if args.serve:
        out = args.output or "build-diff.html"
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"HTML written to {out} — open in browser to preview")
    else:
        out = args.output or (
            f"build-diff-{args.from_build}-{args.to_build}-{datetime.now().strftime('%Y%m%d')}.pdf"
        )
        generate_pdf(html, out)


if __name__ == "__main__":
    main()
