#!/usr/bin/env python3
"""
Solife Coverage Dashboard — Condensed PDF Report (6 pages)
Replaces the old jsPDF-based export with an HTML→wkhtmltopdf pipeline.

Pages:
  1. Coverage Summary (with donut distribution chart)
  2. Modules at Risk (with worst-10 bar chart + detail bars)
  3. Package & Method Hotspots (with zero-coverage bar charts)
  4. Full Module Directory (with distribution histogram)
  5. Coverage by Module Size (scatter chart)
  6. Coverage Trend Over Time (line chart across builds)

Usage:
    python report.py                           # writes coverage-report-<date>.pdf
    python report.py -o report.pdf             # custom filename
    python report.py --serve                   # writes HTML for debugging
"""

import argparse
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from collections import Counter


DB_NAME = "coverage.db"
FRAMING = "selmiskander0.8@gmail.com"
RED = "#C8102E"
BLACK = "#000000"
WHITE = "#FFFFFF"
GRAY_BG = "#f7f7f8"
GRAY_TEXT = "#6B7280"


def get_db():
    db_path = Path(__file__).parent / DB_NAME
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def taux(covered, missed):
    total = covered + missed
    return round(covered / total * 100, 2) if total > 0 else 0.0


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_data(db):
    project = dict(db.execute("SELECT * FROM project").fetchone() or {})

    modules = []
    for row in db.execute("""
        SELECT m.*, mr.module_id
        FROM modules m
        JOIN module_refs mr ON m.id = mr.id
        ORDER BY m.line_coverage
    """):
        d = dict(row)
        d["id"] = d.pop("module_id")
        modules.append(d)

    packages = []
    for row in db.execute("""
        SELECT p.*, mr.module_id, m.name as module_name
        FROM packages p
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
    """):
        packages.append(dict(row))

    classes = []
    for row in db.execute("""
        SELECT c.*, p.name as package_name, mr.module_id
        FROM classes c
        JOIN packages p ON c.package_id = p.id
        JOIN module_refs mr ON p.module_id = mr.id
    """):
        classes.append(dict(row))

    methods = []
    for row in db.execute("""
        SELECT mth.*, c.name as class_name, p.name as package_name, mr.module_id, m.name as module_name
        FROM methods mth
        JOIN classes c ON mth.class_id = c.id
        JOIN packages p ON c.package_id = p.id
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
    """):
        methods.append(dict(row))

    builds = []
    for build in db.execute("SELECT * FROM build_refs WHERE source='real' ORDER BY build_id"):
        b = dict(build)
        snapshots = []
        for mb in db.execute("""
            SELECT mb.*, mr.module_id, m.name
            FROM module_builds mb
            JOIN module_refs mr ON mb.module_id = mr.id
            JOIN modules m ON mb.module_id = m.id
            WHERE mb.build_id=?
        """, (build["id"],)):
            snapshots.append(dict(mb))
        b["modules"] = snapshots
        builds.append(b)

    return project, modules, packages, classes, methods, builds


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def fmt_pct(val):
    return f"{val:.2f}%"

def severity_color(val):
    if val is None: return "#9CA3AF"
    if val >= 80: return "#16A34A"
    if val >= 60: return "#6B7280"
    if val >= 40: return "#E97316"
    if val >= 20: return "#DC2626"
    return "#991B1B"

def svg_esc(s):
    return (str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;"))

def trunc(text, maxlen):
    """Truncate text to maxlen chars, appending '…' if shortened."""
    t = str(text)
    if len(t) <= maxlen:
        return t
    return t[:maxlen - 1] + "\u2026"

def bar_html(pct, height="8px", rounded="3px"):
    c = severity_color(pct)
    w = max(min(pct, 100), 0)
    return (
        f'<div style="background:#E5E7EB;height:{height};border-radius:{rounded};'
        f'width:100%;overflow:hidden"><div style="background:{c};height:{height};'
        f'border-radius:{rounded};width:{w}%"></div></div>'
    )


# ---------------------------------------------------------------------------
# HTML generation
# ---------------------------------------------------------------------------

def build_html(project, modules, packages, classes, methods, builds):
    now = datetime.now()
    date_str = now.strftime("%B %d, %Y at %H:%M")

    s = project
    total_lc = s.get("total_line_coverage", 0)
    total_bc = s.get("total_branch_coverage", 0)
    eff_lc = s.get("effective_line_coverage", total_lc)
    eff_bc = s.get("effective_branch_coverage", total_bc)
    total_l_covered = s.get("total_line_covered", 0)
    total_l_missed = s.get("total_line_missed", 0)
    total_b_covered = s.get("total_branch_covered", 0)
    total_b_missed = s.get("total_branch_missed", 0)
    eff_l_covered = s.get("effective_line_covered", total_l_covered)
    eff_l_missed = s.get("effective_line_missed", total_l_missed)
    eff_b_covered = s.get("effective_branch_covered", total_b_covered)
    eff_b_missed = s.get("effective_branch_missed", total_b_missed)
    init_name = s.get("initiative", "")

    # Trend data
    first_build = builds[0] if builds else None
    last_build = builds[-1] if builds else None
    trend_line_delta = 0
    trend_branch_delta = 0
    first_line_pct = 0
    first_branch_pct = 0
    last_line_pct_val = 0
    last_branch_pct_val = 0
    if first_build and last_build and len(builds) >= 2:
        f_tl = sum(m.get("line_missed", 0) for m in first_build["modules"])
        l_tl = sum(m.get("line_missed", 0) for m in last_build["modules"])
        f_tb = sum(m.get("branch_missed", 0) for m in first_build["modules"])
        l_tb = sum(m.get("branch_missed", 0) for m in last_build["modules"])
        first_line_pct = taux(sum(m.get("line_covered", 0) for m in first_build["modules"]), f_tl) if f_tl else 0
        last_line_pct_val = taux(sum(m.get("line_covered", 0) for m in last_build["modules"]), l_tl) if l_tl else 0
        first_branch_pct = taux(sum(m.get("branch_covered", 0) for m in first_build["modules"]), f_tb) if f_tb else 0
        last_branch_pct_val = taux(sum(m.get("branch_covered", 0) for m in last_build["modules"]), l_tb) if l_tb else 0
        trend_line_delta = round(last_line_pct_val - first_line_pct, 2)
        trend_branch_delta = round(last_branch_pct_val - first_branch_pct, 2)

    mods_under_20 = sum(1 for m in modules if m.get("line_coverage", 100) < 20)
    mods_under_30 = sum(1 for m in modules if m.get("line_coverage", 100) < 30)
    mods_over_80 = sum(1 for m in modules if m.get("line_coverage", 0) >= 80)
    total_modules = len(modules)

    dist_critical = mods_under_20
    dist_low = sum(1 for m in modules if 20 <= m.get("line_coverage", 100) < 40)
    dist_moderate = sum(1 for m in modules if 40 <= m.get("line_coverage", 100) < 60)
    dist_good = sum(1 for m in modules if 60 <= m.get("line_coverage", 100) < 80)
    dist_excellent = mods_over_80

    risk_modules = sorted(
        [m for m in modules if m.get("line_covered", 0) + m.get("line_missed", 0) > 0],
        key=lambda m: m["line_coverage"]
    )[:20]
    worst10 = risk_modules[:10]

    zero_packages = [p for p in packages if p.get("line_coverage", 100) == 0]
    zero_packages_ul = sum(p.get("line_missed", 0) for p in zero_packages)
    top_zero_pkgs = sorted(zero_packages, key=lambda p: -p.get("line_missed", 0))[:10]
    suspicious_pkgs = [p for p in zero_packages if p.get("line_missed", 0) > 500]

    zero_methods = [m for m in methods if m.get("line_covered", 1) == 0 and m.get("line_missed", 0) > 0]
    zero_method_count = len(zero_methods)
    method_cluster = Counter(m.get("module_id", "") for m in zero_methods)
    top_cluster_mod_id = method_cluster.most_common(1)
    top_cluster_mod_name = ""
    if top_cluster_mod_id:
        cluster_mod = next((m for m in modules if m["id"] == top_cluster_mod_id[0][0]), None)
        top_cluster_mod_name = (cluster_mod or {}).get("name", top_cluster_mod_id[0][0])
    illustrative_methods = sorted(zero_methods, key=lambda m: -m.get("line_missed", 0))[:5]

    active_modules = sorted(
        [m for m in modules if m.get("line_covered", 0) + m.get("line_missed", 0) > 0],
        key=lambda m: (m.get("line_coverage", 0), m.get("branch_coverage", 0))
    )
    shown_count = min(len(active_modules), 45)

    # ===== SVG Donut Chart =====
    C = 2 * math.pi * 45
    donut_data = [
        (dist_critical, "#991B1B"),
        (dist_low, "#DC2626"),
        (dist_moderate, "#E97316"),
        (dist_good, "#6B7280"),
        (dist_excellent, "#16A34A"),
    ]
    donut_total = sum(b[0] for b in donut_data) or 1
    donut_svg = ""
    cum = 0
    for cnt, col in donut_data:
        if cnt > 0:
            seg = (cnt / donut_total) * C
            off = -(cum % C)
            donut_svg += f'<circle cx="60" cy="60" r="45" fill="none" stroke="{col}" stroke-width="16" stroke-dasharray="{seg:.2f} {C:.2f}" stroke-dashoffset="{off:.2f}"/>'
        cum += cnt

    # ===== SVG Worst-10 Chart =====
    w10 = ""
    wy = 0
    for m in worst10:
        nm = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 36))
        pc = m["line_coverage"]
        bw = max(pc * 1.7, 2)
        co = severity_color(pc)
        w10 += f'<text x="0" y="{wy+11}" font-size="8" fill="#374151" font-family="Helvetica,Arial,sans-serif">{nm}</text>'
        w10 += f'<rect x="132" y="{wy+2}" width="170" height="9" rx="2" fill="#E5E7EB"/>'
        w10 += f'<rect x="132" y="{wy+2}" width="{bw:.1f}" height="9" rx="2" fill="{co}"/>'
        w10 += f'<text x="310" y="{wy+11}" font-size="8" font-weight="700" fill="{co}" font-family="Helvetica,Arial,sans-serif">{fmt_pct(pc)}</text>'
        wy += 16

    # ===== SVG Scatter Chart (log scale X-axis) =====
    sm = [m for m in modules if (m.get("line_covered", 0) + m.get("line_missed", 0)) > 0]
    # Log-scale: use log10 of LOC for x positioning
    sm_locs = [m["line_covered"] + m["line_missed"] for m in sm]
    sxmin_log = math.log10(min(sm_locs)) if sm_locs else 0
    sxmax_log = math.log10(max(sm_locs)) if sm_locs else 1
    sbmax = max((m.get("branch_covered", 0) + m.get("branch_missed", 0) for m in sm), default=1) or 1
    SPX, SPY, SPW, SPH = 50, 8, 260, 57
    sc_circ = ""
    sc_labels = ""
    # Label only the single largest module to avoid overlap
    sm_sorted = sorted(sm, key=lambda m: m["line_covered"] + m["line_missed"], reverse=True)
    top1_id = id(sm_sorted[0]) if sm_sorted else None
    for m in sm:
        xl = m["line_covered"] + m["line_missed"]
        yl = m["line_coverage"]
        bl = m.get("branch_covered", 0) + m.get("branch_missed", 0)
        log_x = math.log10(xl) if xl > 0 else sxmin_log
        cx = SPX + ((log_x - sxmin_log) / max(sxmax_log - sxmin_log, 0.01)) * SPW
        cy = SPY + SPH - (yl / 100) * SPH
        r = max(2, math.sqrt(bl / max(sbmax, 1)) * 10)
        co = severity_color(yl)
        sc_circ += f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{co}" fill-opacity="0.55" stroke="{co}" stroke-width="0.7"/>'
        if id(m) == top1_id:
            short = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 28))
            # Place label to the right of the bubble with a leader line
            lx = cx + r + 5
            ly = cy + 3
            sc_labels += f'<line x1="{cx+r:.1f}" y1="{cy:.1f}" x2="{lx-2:.1f}" y2="{ly-2:.1f}" stroke="#9CA3AF" stroke-width="0.6"/>'
            sc_labels += f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="8" fill="#374151" font-family="Helvetica,Arial,sans-serif">{short}</text>'
    # Log-scale X-axis ticks: 100, 1k, 10k, 100k, 500k
    log_ticks = [100, 1000, 10000, 100000, 500000]
    sc_xt = ""
    for v in log_ticks:
        if v < 10 ** sxmin_log or v > 10 ** sxmax_log:
            continue
        log_x = math.log10(v)
        x = SPX + ((log_x - sxmin_log) / max(sxmax_log - sxmin_log, 0.01)) * SPW
        label = f"{v // 1000}k" if v >= 1000 else str(v)
        sc_xt += f'<text x="{x:.0f}" y="{SPY+SPH+16}" font-size="9" fill="{GRAY_TEXT}" text-anchor="middle" font-family="Helvetica,Arial,sans-serif">{label}</text>'
        sc_xt += f'<line x1="{x:.0f}" y1="{SPY}" x2="{x:.0f}" y2="{SPY+SPH}" stroke="#E5E7EB" stroke-width="0.5"/>'
    sc_yt = ""
    for i in range(6):
        v = int(100 * i / 5)
        y = SPY + SPH - (v / 100) * SPH
        sc_yt += f'<text x="{SPX-6}" y="{y+3}" font-size="9" fill="{GRAY_TEXT}" text-anchor="end" font-family="Helvetica,Arial,sans-serif">{v}%</text>'
        sc_yt += f'<line x1="{SPX}" y1="{y:.0f}" x2="{SPX+SPW}" y2="{y:.0f}" stroke="#E5E7EB" stroke-width="0.5"/>'

    # ===== SVG Trend Line Chart =====
    tlp = ""
    tbp = ""
    tlabels = ""
    tcirc_l = ""
    tcirc_b = ""
    tvals_l = ""
    tvals_b = ""
    tl_pts = []
    tb_pts = []
    TPX, TPY, TPW, TPH = 60, 10, 290, 130
    for i, b in enumerate(builds):
        md = b["modules"]
        lp = taux(sum(m.get("line_covered",0) for m in md), sum(m.get("line_missed",0) for m in md))
        bp = taux(sum(m.get("branch_covered",0) for m in md), sum(m.get("branch_missed",0) for m in md))
        tl_pts.append(lp)
        tb_pts.append(bp)
    nb = len(builds)
    for i in range(nb):
        x = TPX+(i/max(nb-1,1))*TPW
        yl = TPY+TPH-(tl_pts[i]/100)*TPH
        tlp += f"{x:.1f},{yl:.1f} "
        tcirc_l += f'<circle cx="{x:.1f}" cy="{yl:.1f}" r="5" fill="{BLACK}" stroke="{WHITE}" stroke-width="1.5"/>'
        tvals_l += f'<text x="{x+7:.1f}" y="{yl-7:.1f}" font-size="9" fill="{BLACK}" text-anchor="start" font-weight="700" font-family="Helvetica,Arial,sans-serif">{fmt_pct(tl_pts[i])}</text>'
        yb = TPY+TPH-(tb_pts[i]/100)*TPH
        tbp += f"{x:.1f},{yb:.1f} "
        tcirc_b += f'<circle cx="{x:.1f}" cy="{yb:.1f}" r="5" fill="{RED}" stroke="{WHITE}" stroke-width="1.5"/>'
        tvals_b += f'<text x="{x+7:.1f}" y="{yb-7:.1f}" font-size="9" fill="{RED}" text-anchor="start" font-weight="700" font-family="Helvetica,Arial,sans-serif">{fmt_pct(tb_pts[i])}</text>'
        bid = svg_esc(builds[i].get("build_id", f"build-{i}"))
        bdate = svg_esc(builds[i].get("date", ""))
        label_text = f"{bid} ({bdate})" if bdate else bid
        tlabels += f'<text x="{x:.1f}" y="{TPY+TPH+16}" font-size="9" fill="{GRAY_TEXT}" text-anchor="middle" font-family="Helvetica,Arial,sans-serif">{label_text}</text>'
    t_yt = ""
    for i in range(6):
        v = int(100*i/5)
        y = TPY+TPH-(v/100)*TPH
        t_yt += f'<text x="{TPX-6}" y="{y+3}" font-size="9" fill="{GRAY_TEXT}" text-anchor="end" font-family="Helvetica,Arial,sans-serif">{v}%</text>'
        t_yt += f'<line x1="{TPX}" y1="{y:.0f}" x2="{TPX+TPW}" y2="{y:.0f}" stroke="#E5E7EB" stroke-width="0.5"/>'

    # ===== Coverage Distribution Bars (HTML/CSS) =====
    h_bands = [
        (dist_critical, "#991B1B", "Critical", "<20%"),
        (dist_low, "#DC2626", "Low", "20-39%"),
        (dist_moderate, "#E97316", "Moderate", "40-59%"),
        (dist_good, "#6B7280", "Good", "60-79%"),
        (dist_excellent, "#16A34A", "Excellent", "\u226580%"),
    ]
    hmax = max((b[0] for b in h_bands), default=1) or 1
    hchart = ""
    for cnt, col, band, lbl in h_bands:
        w = max(cnt / hmax * 100, 2)
        hchart += f'<div style="display:flex;align-items:center;margin-bottom:3px;font-size:8pt;font-family:Helvetica,Arial,sans-serif">\n'
        hchart += f'  <div style="width:18mm;color:#6B7280;text-align:right;padding-right:3mm;white-space:nowrap">{band}<br><span style="font-size:7pt">{lbl}</span></div>\n'
        hchart += f'  <div style="flex:1;background:#F3F4F6;border-radius:3px;height:12px;overflow:hidden;margin-right:2mm">\n'
        hchart += f'    <div style="width:{w:.1f}%;height:100%;background:{col};border-radius:3px"></div>\n'
        hchart += f'  </div>\n'
        hchart += f'  <div style="width:8mm;font-weight:700;color:{col}">{cnt}</div>\n'
        hchart += f'</div>\n'

    # ===== Zero-coverage package bar chart =====
    # viewBox 350: text column 0-125, bar 135-285, number 290-350
    PC_BAR_X, PC_BAR_W, PC_NUM_X = 135, 150, 290
    pkg_chart = ""
    pcy = 0
    for p in top_zero_pkgs:
        raw_name = p["name"]
        nm = svg_esc(trunc(raw_name, 30))
        ml = p.get("line_missed", 0)
        bw = max(min(ml / 5, PC_BAR_W), 2)
        pkg_chart += f'<text x="0" y="{pcy+11}" font-size="8" fill="#374151" font-family="Helvetica,Arial,sans-serif">{nm}</text>'
        pkg_chart += f'<rect x="{PC_BAR_X}" y="{pcy+2}" width="{PC_BAR_W}" height="9" rx="2" fill="#E5E7EB"/>'
        pkg_chart += f'<rect x="{PC_BAR_X}" y="{pcy+2}" width="{bw:.1f}" height="9" rx="2" fill="#991B1B"/>'
        pkg_chart += f'<text x="{PC_NUM_X}" y="{pcy+11}" font-size="8" font-weight="700" fill="#991B1B" font-family="Helvetica,Arial,sans-serif">{ml:,}</text>'
        pcy += 16

    # ===== Method hotspot bar chart =====
    # viewBox 350: text column 0-125, bar 135-285, number 290-350
    MT_BAR_X, MT_BAR_W, MT_NUM_X = 135, 150, 290
    meth_chart = ""
    mcy = 0
    for mt in illustrative_methods:
        raw_name = f"{mt.get('class_name','')}.{mt.get('name','')}"
        nm = svg_esc(trunc(raw_name, 30))
        ml = mt.get("line_missed", 0)
        bw = max(min(ml / 2, MT_BAR_W), 2)
        meth_chart += f'<text x="0" y="{mcy+11}" font-size="8" fill="#374151" font-family="Helvetica,Arial,sans-serif">{nm}</text>'
        meth_chart += f'<rect x="{MT_BAR_X}" y="{mcy+2}" width="{MT_BAR_W}" height="9" rx="2" fill="#E5E7EB"/>'
        meth_chart += f'<rect x="{MT_BAR_X}" y="{mcy+2}" width="{bw:.1f}" height="9" rx="2" fill="#DC2626"/>'
        meth_chart += f'<text x="{MT_NUM_X}" y="{mcy+11}" font-size="8" font-weight="700" fill="#DC2626" font-family="Helvetica,Arial,sans-serif">{ml:,}</text>'
        mcy += 16

    # ===== Build the HTML =====
    H = '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="UTF-8">\n<style>\n'
    H += '@page { margin: 0; }\n'
    H += 'html, body { margin: 0; padding: 0; }\n'
    H += '* { box-sizing: border-box; margin: 0; padding: 0; }\n'
    H += f'body {{ font-family: Helvetica, Arial, sans-serif; color: #1F2937; background: {WHITE}; font-size: 13pt; line-height: 1.35; }}\n'
    H += '.page { padding: 0; position: relative; page-break-after: always; min-height: 100vh; }\n'
    H += '.content { padding: 8mm 14mm 10mm 14mm; }\n'
    H += '.content-compact { padding: 4mm 12mm 5mm 12mm; }\n'
    H += f'.header-band {{ background: {BLACK}; color: {WHITE}; padding: 7mm 14mm 5mm 14mm; border-bottom: 3px solid {RED}; }}\n'
    H += '.header-band h1 { font-size: 24pt; font-weight: 700; letter-spacing: -0.3px; }\n'
    H += '.header-band .sub { font-size: 11pt; color: #9CA3AF; margin-top: 1.5mm; }\n'
    H += f'.header-band .sub span {{ color: {WHITE}; }}\n'
    H += '.header-band .meta { display: flex; gap: 6mm; margin-top: 2mm; font-size: 10pt; color: #D1D5DB; }\n'
    H += f'.header-band-sm {{ background: {BLACK}; color: {WHITE}; padding: 5mm 14mm 4mm 14mm; border-bottom: 3px solid {RED}; }}\n'
    H += '.header-band-sm-compact { background: ' + BLACK + '; color: ' + WHITE + '; padding: 2mm 14mm 2mm 14mm; border-bottom: 3px solid ' + RED + '; }\n'
    H += '.header-band-sm h1 { font-size: 18pt; font-weight: 700; }\n'
    H += '.header-band-sm .meta { display: flex; gap: 5mm; margin-top: 1mm; font-size: 10pt; color: #D1D5DB; }\n'
    H += f'.section-title {{ font-size: 15pt; font-weight: 700; color: {BLACK}; border-left: 3px solid {RED}; padding-left: 3mm; margin-bottom: 3mm; margin-top: 3.5mm; }}\n'
    H += '.section-title:first-of-type { margin-top: 0; }\n'
    H += '.card-grid { display: flex; gap: 3mm; margin-bottom: 3mm; }\n'
    H += f'.card {{ background: {GRAY_BG}; border-radius: 4px; padding: 3.5mm 4mm; flex: 1; }}\n'
    H += f'.card .label {{ font-size: 10pt; text-transform: uppercase; color: {GRAY_TEXT}; letter-spacing: 0.3px; }}\n'
    H += '.card .value { font-size: 22pt; font-weight: 700; margin-top: 0.5mm; }\n'
    H += '.card-sm { padding: 3mm 4mm; }\n'
    H += '.card-sm .label { font-size: 9pt; }\n'
    H += '.card-sm .value { font-size: 16pt; }\n'
    H += '.trend-row { display: flex; align-items: center; gap: 2mm; margin-bottom: 2mm; }\n'
    H += f'.trend-label {{ width: 22mm; font-size: 10pt; color: {GRAY_TEXT}; }}\n'
    H += '.trend-track { flex: 1; }\n'
    H += '.trend-pct { width: 15mm; text-align: right; font-size: 11pt; font-weight: 700; }\n'
    H += f'.callout {{ background: #FEF2F2; border-left: 3px solid {RED}; padding: 3mm 4mm; font-size: 11pt; color: #7F1D1D; line-height: 1.45; }}\n'
    H += '.callout strong { color: #991B1B; }\n'
    H += '.stat-strip { display: flex; gap: 0; border: 1px solid #E5E7EB; border-radius: 4px; overflow: hidden; }\n'
    H += '.stat-item { flex: 1; text-align: center; padding: 2.5mm 2mm; border-right: 1px solid #E5E7EB; }\n'
    H += '.stat-item:last-child { border-right: none; }\n'
    H += '.stat-item .num { font-size: 17pt; font-weight: 700; }\n'
    H += f'.stat-item .lbl {{ font-size: 9pt; color: {GRAY_TEXT}; text-transform: uppercase; letter-spacing: 0.2px; }}\n'
    H += '.bar-row { display: flex; align-items: center; gap: 1.5mm; margin-bottom: 1.8mm; }\n'
    H += '.bar-label { width: 44mm; font-size: 10pt; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }\n'
    H += '.bar-track { flex: 1; height: 6px; background: #E5E7EB; border-radius: 3px; overflow: hidden; }\n'
    H += '.bar-fill { height: 6px; border-radius: 3px; min-width: 1px; }\n'
    H += '.bar-pct { width: 13mm; text-align: right; font-size: 10pt; font-weight: 700; }\n'
    H += 'table { width: 100%; border-collapse: collapse; font-size: 10pt; line-height: 1.2; }\n'
    H += f'th {{ text-align: left; font-weight: 600; color: {GRAY_TEXT}; font-size: 9pt; text-transform: uppercase; letter-spacing: 0.3px; padding: 1.2mm 1mm; border-bottom: 1px solid #E5E7EB; }}\n'
    H += 'td { padding: 1mm 1mm; border-bottom: 1px solid #F3F4F6; }\n'
    H += 'td:first-child, th:first-child { padding-left: 0; }\n'
    H += 'td:last-child, th:last-child { padding-right: 0; }\n'
    H += '.num { text-align: right; font-variant-numeric: tabular-nums; }\n'
    H += '.col2 { display: flex; gap: 8mm; }\n'
    H += '.col3 { display: flex; gap: 7mm; }\n'
    H += '.col { flex: 1; min-width: 0; }\n'
    H += '.col + .col { padding-left: 4mm; border-left: 1px solid #E5E7EB; }\n'
    H += '.legend { display: flex; justify-content: center; margin-top: 4mm; flex-wrap: wrap; }\n'
    H += f'.legend-item {{ display: flex; align-items: center; margin: 1mm 7mm; font-size: 10pt; color: {GRAY_TEXT}; }}\n'
    H += '.legend-swatch { width: 9px; height: 9px; border-radius: 2px; }\n'
    H += '.donut-legend { margin-top: 2mm; }\n'
    H += '.donut-legend-item { display: flex; align-items: center; gap: 2mm; margin-bottom: 1mm; font-size: 10pt; }\n'
    H += '.donut-legend-swatch { width: 10px; height: 10px; border-radius: 2px; flex-shrink: 0; }\n'
    H += '.mt-1 { margin-top: 2.5mm; }\n'
    H += '.mt-2 { margin-top: 5mm; }\n'
    H += '.mb-1 { margin-bottom: 2.5mm; }\n'
    H += '.mb-2 { margin-bottom: 5mm; }\n'
    H += '.gap-1 { gap: 2.5mm; }\n'
    H += '.flex { display: flex; }\n'
    H += '.flex-wrap { flex-wrap: wrap; }\n'
    H += '.items-center { align-items: center; }\n'
    H += f'.text-muted {{ color: {GRAY_TEXT}; }}\n'
    H += '.text-sm { font-size: 10pt; }\n'
    H += '</style>\n</head>\n<body>\n\n'

    # ============ PAGE 1: Coverage Summary ============
    H += '<div class="page">\n'
    H += '<div class="header-band">\n'
    H += '    <h1>Solife Coverage Dashboard</h1>\n'
    H += f'    <div class="sub"><span>{svg_esc(init_name)}</span> &mdash; Generated {date_str}</div>\n'
    H += '    <div class="meta">\n'
    H += f'        <div>Build: <strong>{svg_esc(s.get("generated_at", "N/A"))}</strong></div>\n'
    H += f'        <div>Framing: <strong>{FRAMING}</strong></div>\n'
    H += '    </div>\n'
    H += '</div>\n<div class="content">\n'

    H += '    <div class="section-title">Coverage Summary</div>\n'
    H += '    <div class="card-grid">\n'
    H += f'        <div class="card"><div class="label">Effective Line</div><div class="value" style="color:{severity_color(eff_lc)}">{fmt_pct(eff_lc)}</div></div>\n'
    H += f'        <div class="card"><div class="label">Effective Branch</div><div class="value" style="color:{severity_color(eff_bc)}">{fmt_pct(eff_bc)}</div></div>\n'
    H += f'        <div class="card"><div class="label">Raw Line</div><div class="value" style="color:{severity_color(total_lc)}">{fmt_pct(total_lc)}</div></div>\n'
    H += f'        <div class="card"><div class="label">Raw Branch</div><div class="value" style="color:{severity_color(total_bc)}">{fmt_pct(total_bc)}</div></div>\n'
    H += '    </div>\n'

    H += '    <div class="card-grid" style="margin-bottom:3mm">\n'
    H += f'        <div class="card card-sm"><div class="label">Total Modules</div><div class="value">{total_modules}</div></div>\n'
    H += f'        <div class="card card-sm"><div class="label">Total Packages</div><div class="value">{s.get("total_packages", 0)}</div></div>\n'
    H += f'        <div class="card card-sm"><div class="label">Lines Covered</div><div class="value">{eff_l_covered:,}</div></div>\n'
    H += f'        <div class="card card-sm"><div class="label">Branches Covered</div><div class="value">{eff_b_covered:,}</div></div>\n'
    H += '    </div>\n'

    H += '    <div class="col2">\n        <div class="col">\n'

    if first_build:
        H += '        <div class="section-title">Coverage Trend</div>\n'
        H += '        <div class="trend-row">\n'
        H += '            <div class="trend-label">Line</div>\n'
        H += f'            <div class="trend-track">{bar_html(first_line_pct)}</div>\n'
        H += f'            <div class="trend-pct" style="color:{GRAY_TEXT}">{fmt_pct(first_line_pct)}</div>\n'
        H += f'            <div style="font-size:7pt;color:{GRAY_TEXT}">&rarr;</div>\n'
        H += f'            <div class="trend-track">{bar_html(last_line_pct_val)}</div>\n'
        H += f'            <div class="trend-pct" style="color:{severity_color(last_line_pct_val)}">{fmt_pct(last_line_pct_val)}</div>\n'
        dcol = '#16A34A' if trend_line_delta >= 0 else '#DC2626'
        dsign = '+' if trend_line_delta >= 0 else ''
        H += f'            <div style="width:15mm;text-align:right;font-size:7pt;font-weight:700;color:{dcol}">{dsign}{fmt_pct(trend_line_delta)}</div>\n'
        H += '        </div>\n'

        H += '        <div class="trend-row">\n'
        H += '            <div class="trend-label">Branch</div>\n'
        H += f'            <div class="trend-track">{bar_html(first_branch_pct, height="4px")}</div>\n'
        H += f'            <div class="trend-pct" style="color:{GRAY_TEXT}">{fmt_pct(first_branch_pct)}</div>\n'
        H += f'            <div style="font-size:7pt;color:{GRAY_TEXT}">&rarr;</div>\n'
        H += f'            <div class="trend-track">{bar_html(last_branch_pct_val, height="4px")}</div>\n'
        H += f'            <div class="trend-pct" style="color:{severity_color(last_branch_pct_val)}">{fmt_pct(last_branch_pct_val)}</div>\n'
        dcol2 = '#16A34A' if trend_branch_delta >= 0 else '#DC2626'
        dsign2 = '+' if trend_branch_delta >= 0 else ''
        H += f'            <div style="width:15mm;text-align:right;font-size:7pt;font-weight:700;color:{dcol2}">{dsign2}{fmt_pct(trend_branch_delta)}</div>\n'
        H += '        </div>\n'

    H += '\n        <div class="section-title" style="margin-top:2mm">Distribution</div>\n'
    H += '        <div style="display:flex;gap:6mm;align-items:flex-start">\n'
    H += '            <div style="flex-shrink:0">\n'
    H += '                <svg viewBox="0 0 120 120" width="90" height="90">\n'
    H += f'                    {donut_svg}\n'
    H += f'                    <circle cx="60" cy="60" r="35" fill="{WHITE}"/>\n'
    H += f'                    <text x="60" y="57" text-anchor="middle" font-size="14" font-weight="700" fill="{BLACK}" font-family="Helvetica,Arial,sans-serif">{total_modules}</text>\n'
    H += f'                    <text x="60" y="68" text-anchor="middle" font-size="7" fill="{GRAY_TEXT}" font-family="Helvetica,Arial,sans-serif">modules</text>\n'
    H += '                </svg>\n'
    H += '            </div>\n'
    H += '            <div style="flex:1">\n'
    H += '                <div class="donut-legend">\n'
    H += f'                    <div class="donut-legend-item"><div class="donut-legend-swatch" style="background:#991B1B"></div>Critical &lt;20%: <strong>{dist_critical}</strong> modules</div>\n'
    H += f'                    <div class="donut-legend-item"><div class="donut-legend-swatch" style="background:#DC2626"></div>Low 20-39%: <strong>{dist_low}</strong> modules</div>\n'
    H += f'                    <div class="donut-legend-item"><div class="donut-legend-swatch" style="background:#E97316"></div>Moderate 40-59%: <strong>{dist_moderate}</strong> modules</div>\n'
    H += f'                    <div class="donut-legend-item"><div class="donut-legend-swatch" style="background:#6B7280"></div>Good 60-79%: <strong>{dist_good}</strong> modules</div>\n'
    H += f'                    <div class="donut-legend-item"><div class="donut-legend-swatch" style="background:#16A34A"></div>Excellent &ge;80%: <strong>{dist_excellent}</strong> modules</div>\n'
    H += '                </div>\n'
    H += '                <div class="stat-strip" style="margin-top:2mm">\n'
    H += f'                    <div class="stat-item"><div class="num" style="color:#DC2626">{mods_under_20}</div><div class="lbl">Modules &lt;20%</div></div>\n'
    H += f'                    <div class="stat-item"><div class="num" style="color:#E97316">{mods_under_30}</div><div class="lbl">Modules &lt;30%</div></div>\n'
    H += f'                    <div class="stat-item"><div class="num" style="color:#16A34A">{mods_over_80}</div><div class="lbl">Modules &ge;80%</div></div>\n'
    tg = '+' if trend_line_delta >= 0 else ''
    H += f'                    <div class="stat-item"><div class="num" style="color:{BLACK}">{tg}{fmt_pct(trend_line_delta)}</div><div class="lbl">Line gain</div></div>\n'
    H += '                </div>\n'
    H += '            </div>\n'
    H += '        </div>\n'
    H += '        </div>\n'

    H += '        <div class="col">\n'
    H += '        <div class="section-title">Effective vs Raw</div>\n'
    H += '        <div class="callout">\n'
    if_name = svg_esc(next((m["name"] for m in modules if m["id"] == "com.bsb.solife.interfaces"), "com.bsb.solife.interfaces"))
    H += f'            <strong>Why effective &ne; raw.</strong> The interfaces module ({if_name}) and classes matching JaCoCo exclusion patterns (constants, abstracts, generated code) are subtracted from effective coverage. Raw counts everything. A large gap signals heavy non-code class volume.\n'
    H += '        </div>\n'
    H += '        </div>\n'
    H += '</div>\n</div>\n</div>\n\n'

    # ============ PAGE 2: Modules at Risk ============
    H += '<div class="page">\n'
    H += '<div class="header-band-sm">\n'
    H += '    <h1>Modules at Risk</h1>\n'
    H += '    <div class="meta">Lowest-coverage modules &mdash; sorted by line %</div>\n'
    H += '</div>\n<div class="content">\n'
    H += '    <div class="section-title">Modules by Line Coverage (Worst 20)</div>\n'

    H += '    <div class="col2">\n        <div class="col">\n'
    for i, m in enumerate(risk_modules):
        if i >= 10: break
        nm = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 36))
        pc = m["line_coverage"]
        co = severity_color(pc)
        H += f'            <div class="bar-row">\n'
        H += f'                <div class="bar-label" title="{svg_esc(m["name"])}">{nm}</div>\n'
        H += f'                <div class="bar-track"><div class="bar-fill" style="width:{max(pc,1)}%;background:{co}"></div></div>\n'
        H += f'                <div class="bar-pct" style="color:{co}">{fmt_pct(pc)}</div>\n'
        H += '            </div>\n'
    H += '        </div>\n        <div class="col">\n'
    for i, m in enumerate(risk_modules):
        if i < 10: continue
        nm = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 36))
        pc = m["line_coverage"]
        co = severity_color(pc)
        H += f'            <div class="bar-row">\n'
        H += f'                <div class="bar-label" title="{svg_esc(m["name"])}">{nm}</div>\n'
        H += f'                <div class="bar-track"><div class="bar-fill" style="width:{max(pc,1)}%;background:{co}"></div></div>\n'
        H += f'                <div class="bar-pct" style="color:{co}">{fmt_pct(pc)}</div>\n'
        H += '            </div>\n'
    H += '        </div>\n    </div>\n\n'
    H += '    <div class="callout mt-1">\n'
    H += '        <strong>What&rsquo;s driving the bottom.</strong> The lowest-coverage modules are predominantly UI-layer components (stringlistparamdefcatalog, uicomponents, banner) and tariff-domain actuarial logic (commutationtable, mortalitytable, jepfunctions). These modules have high complexity and/or heavy framework wiring that makes them expensive to test. Consider targeted unit-test sprints on the top-5 worst offenders.\n'
    H += '    </div>\n</div>\n</div>\n\n'

    # ============ PAGE 3: Package & Method Hotspots ============
    H += '<div class="page">\n'
    H += '<div class="header-band-sm">\n'
    H += '    <h1>Package &amp; Method Hotspots</h1>\n'
    H += '    <div class="meta">Zero-coverage packages and method clusters</div>\n'
    H += '</div>\n<div class="content">\n'

    H += '    <div class="col2">\n        <div class="col">\n'
    H += '    <div class="section-title">Zero-Coverage Packages</div>\n'
    H += f'    <div class="flex items-center gap-1 mb-1" style="font-size:8pt"><div style="background:{GRAY_BG};padding:1.5mm 2.5mm;border-radius:3px"><strong>{len(zero_packages)}</strong> packages, <strong>{zero_packages_ul:,}</strong> uncovered lines</div></div>\n'

    if top_zero_pkgs:
        H += f'    <svg viewBox="0 0 350 {16*len(top_zero_pkgs)+5}" width="100%" height="{16*len(top_zero_pkgs)+5}mm" style="display:block;margin-bottom:3mm">\n'
        H += f'        {pkg_chart}\n'
        H += '    </svg>\n'

    if suspicious_pkgs:
        H += f'    <div class="callout mt-1"><strong>Instrumentation gap?</strong> {len(suspicious_pkgs)} zero-coverage package{"s" if len(suspicious_pkgs) != 1 else ""} ha{"ve" if len(suspicious_pkgs) != 1 else "s"} 500+ uncovered lines. May indicate classes not instrumented by JaCoCo (generated code, aspects, test scaffolding) rather than untested logic.</div>\n'

    H += '        </div>\n        <div class="col">\n'
    H += '    <div class="section-title">Method Hotspots</div>\n'
    H += f'    <div class="flex items-center gap-1 mb-1" style="font-size:8pt"><div style="background:{GRAY_BG};padding:1.5mm 2.5mm;border-radius:3px"><strong>{zero_method_count:,}</strong> methods with <strong>0%</strong> line coverage</div></div>\n'

    if zero_method_count and top_cluster_mod_id:
        H += f'    <div class="text-sm mb-1">Cluster: <strong>{method_cluster.most_common(1)[0][1]}</strong> in <strong>{svg_esc(top_cluster_mod_name.replace("BSB Solife :: ", ""))}</strong></div>\n'

    if illustrative_methods:
        H += f'    <svg viewBox="0 0 350 {16*len(illustrative_methods)+5}" width="100%" height="{16*len(illustrative_methods)+5}mm" style="display:block">\n'
        H += f'        {meth_chart}\n'
        H += '    </svg>\n'
    elif not zero_method_count:
        H += '    <div class="text-muted text-sm">No zero-coverage methods found.</div>\n'

    H += '        </div>\n    </div>\n</div>\n</div>\n\n'

    # ============ PAGE 4: Full Module Directory ============
    H += '<div class="page">\n'
    H += '<div class="header-band-sm">\n'
    H += '    <h1>Full Module Directory</h1>\n'
    H += f'    <div class="meta">Lowest-coverage modules &mdash; {len(active_modules)} total &mdash; showing worst {shown_count}</div>\n'
    H += '</div>\n<div class="content">\n'

    H += '    <div class="section-title">Coverage Distribution</div>\n'
    H += f'    <div style="margin-bottom:4mm">{hchart}</div>\n'

    H += '    <div class="col3">\n'
    cols = [active_modules[:shown_count][i::3] for i in range(3)]
    for col in cols:
        H += '        <div class="col">\n        <table>\n'
        H += '            <tr><th>Module</th><th class="num">L%</th><th style="width:16mm">Bar</th><th class="num">B%</th></tr>\n'
        for m in col:
            nm = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 34))
            H += f'            <tr>\n'
            H += f'                <td style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:35mm" title="{svg_esc(m["name"])}">{nm}</td>\n'
            H += f'                <td class="num" style="font-weight:600;color:{severity_color(m["line_coverage"])}">{m["line_coverage"]:.1f}</td>\n'
            H += f'                <td>{bar_html(m["line_coverage"], height="4px")}</td>\n'
            H += f'                <td class="num" style="color:{severity_color(m["branch_coverage"])}">{m["branch_coverage"]:.1f}</td>\n'
            H += '            </tr>\n'
        H += '        </table>\n        </div>\n'
    H += '    </div>\n\n'

    H += '    <div class="legend">\n'
    H += '        <div class="legend-item"><div class="legend-swatch" style="background:#991B1B"></div>Critical (&lt;20%)</div>\n'
    H += '        <div class="legend-item"><div class="legend-swatch" style="background:#DC2626"></div>Low (20-40%)</div>\n'
    H += '        <div class="legend-item"><div class="legend-swatch" style="background:#E97316"></div>Moderate (40-60%)</div>\n'
    H += '        <div class="legend-item"><div class="legend-swatch" style="background:#6B7280"></div>Good (60-80%)</div>\n'
    H += '        <div class="legend-item"><div class="legend-swatch" style="background:#16A34A"></div>Excellent (80-100%)</div>\n'
    H += '    </div>\n</div>\n</div>\n\n'

    # ============ PAGE 5: Coverage by Module Size ============
    H += '<div class="page">\n'
    H += '<div class="header-band-sm-compact">\n'
    H += '    <h1>Coverage by Module Size</h1>\n'
    H += '    <div class="meta">Bubble size = branch count &mdash; log scale X-axis</div>\n'
    H += '</div>\n<div class="content-compact">\n'
    H += '    <div class="section-title">Module Size vs Line Coverage</div>\n'
    H += f'    <svg viewBox="0 0 330 92" width="314mm" height="88mm" style="display:block">\n'
    H += f'        <line x1="{SPX}" y1="{SPY+SPH}" x2="{SPX+SPW}" y2="{SPY+SPH}" stroke="#D1D5DB" stroke-width="1.2"/>\n'
    H += f'        <line x1="{SPX}" y1="{SPY}" x2="{SPX}" y2="{SPY+SPH}" stroke="#D1D5DB" stroke-width="1.2"/>\n'
    H += f'        {sc_xt}\n'
    H += f'        {sc_yt}\n'
    H += f'        {sc_circ}\n'
    H += f'        {sc_labels}\n'
    H += f'        <text x="{SPX+SPW/2}" y="{SPY+SPH+20}" font-size="5" fill="{GRAY_TEXT}" text-anchor="middle" font-family="Helvetica,Arial,sans-serif">Lines of Code (log scale)</text>\n'
    H += f'        <text x="12" y="{SPY+SPH/2}" font-size="5" fill="{GRAY_TEXT}" text-anchor="middle" font-family="Helvetica,Arial,sans-serif" transform="rotate(-90 12 {SPY+SPH/2})">Line Coverage %</text>\n'
    H += '    </svg>\n\n'

    # Top-10 largest modules table
    top10_loc = sorted(sm, key=lambda m: m["line_covered"] + m["line_missed"], reverse=True)[:10]
    H += '    <div class="section-title" style="margin-top:2mm">Top 10 Largest Modules</div>\n'
    H += '    <table>\n'
    H += '        <tr><th>Module</th><th class="num">Lines</th><th class="num">Branches</th><th class="num">L%</th><th style="width:22mm">Bar</th><th class="num">B%</th></tr>\n'
    for m in top10_loc:
        nm = svg_esc(trunc(m["name"].replace("BSB Solife :: ", ""), 36))
        loc = m["line_covered"] + m["line_missed"]
        bc = m.get("branch_covered", 0) + m.get("branch_missed", 0)
        H += f'        <tr>\n'
        H += f'            <td style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:42mm" title="{svg_esc(m["name"])}">{nm}</td>\n'
        H += f'            <td class="num">{loc:,}</td>\n'
        H += f'            <td class="num">{bc:,}</td>\n'
        H += f'            <td class="num" style="font-weight:600;color:{severity_color(m["line_coverage"])}">{m["line_coverage"]:.1f}%</td>\n'
        H += f'            <td>{bar_html(m["line_coverage"], height="5px")}</td>\n'
        H += f'            <td class="num" style="color:{severity_color(m["branch_coverage"])}">{m["branch_coverage"]:.1f}%</td>\n'
        H += '        </tr>\n'
    H += '    </table>\n\n'

    H += '    <div class="callout mt-1">\n'
    H += '        <strong>Large modules with low coverage</strong> represent the highest-risk areas for defect escape. Modules in the lower-right quadrant (high LOC, low coverage) should be prioritized for test coverage improvement. Bubble size indicates branch complexity &mdash; larger bubbles have more conditional logic to cover.\n'
    H += '    </div>\n'
    H += '</div>\n</div>\n\n'

    # ============ PAGE 6: Coverage Trend Over Time ============
    H += '<div class="page">\n'
    H += '<div class="header-band-sm-compact">\n'
    H += '    <h1>Coverage Trend Over Time</h1>\n'
    H += f'    <div class="meta">{len(builds)} builds &mdash; Average line &amp; branch coverage per build</div>\n'
    H += '</div>\n<div class="content-compact">\n'
    H += '    <div class="section-title">Build-over-Build Coverage Evolution</div>\n'

    if builds:
        H += f'    <svg viewBox="0 0 400 160" width="280mm" height="112mm" style="display:block;margin:0 auto">\n'
        H += f'        <line x1="{TPX}" y1="{TPY+TPH}" x2="{TPX+TPW}" y2="{TPY+TPH}" stroke="#D1D5DB" stroke-width="1.2"/>\n'
        H += f'        <line x1="{TPX}" y1="{TPY}" x2="{TPX}" y2="{TPY+TPH}" stroke="#D1D5DB" stroke-width="1.2"/>\n'
        H += f'        {t_yt}\n'
        H += f'        <polyline points="{tlp.strip()}" fill="none" stroke="{BLACK}" stroke-width="2.5"/>\n'
        H += f'        <polyline points="{tbp.strip()}" fill="none" stroke="{RED}" stroke-width="2.5"/>\n'
        H += f'        {tcirc_l}\n'
        H += f'        {tcirc_b}\n'
        H += f'        {tvals_l}\n'
        H += f'        {tvals_b}\n'
        H += f'        {tlabels}\n'
        H += '    </svg>\n\n'

        H += '    <div style="display:flex;gap:6mm;margin-top:3mm;justify-content:center">\n'
        H += f'        <div style="display:flex;align-items:center;gap:2mm;font-size:10pt"><div style="width:16px;height:4px;background:{BLACK};border-radius:2px"></div>Average Line Coverage</div>\n'
        H += f'        <div style="display:flex;align-items:center;gap:2mm;font-size:10pt"><div style="width:16px;height:4px;background:{RED};border-radius:2px"></div>Average Branch Coverage</div>\n'
        H += '    </div>\n\n'

        first_bid = svg_esc(builds[0].get("build_id", "build-0"))
        first_date = svg_esc(builds[0].get("date", ""))
        last_bid = svg_esc(builds[-1].get("build_id", f"build-{len(builds)-1}"))
        last_date = svg_esc(builds[-1].get("date", ""))
        H += '    <div class="callout mt-2">\n'
        H += f'        <strong>Trend.</strong> Line coverage moved from {fmt_pct(first_line_pct)} ({first_bid}, {first_date}) to {fmt_pct(last_line_pct_val)} ({last_bid}, {last_date}), a net change of {"+" if trend_line_delta >= 0 else ""}{fmt_pct(trend_line_delta)}. '
        H += f'Branch coverage moved from {fmt_pct(first_branch_pct)} to {fmt_pct(last_branch_pct_val)}, a net change of {"+" if trend_branch_delta >= 0 else ""}{fmt_pct(trend_branch_delta)}.\n'
        H += '    </div>\n'
    else:
        H += '    <div class="text-muted text-sm">No build history data available.</div>\n'

    H += '</div>\n</div>\n\n'
    H += '</body>\n</html>'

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
    parser = argparse.ArgumentParser(description="Generate Solife coverage PDF report")
    parser.add_argument("-o", "--output", default=None, help="Output PDF path")
    parser.add_argument("--serve", action="store_true", help="Write HTML instead of PDF (for debugging)")
    args = parser.parse_args()

    db = get_db()
    project, modules, packages, classes, methods, builds = load_data(db)
    db.close()

    html = build_html(project, modules, packages, classes, methods, builds)

    if args.serve:
        out = args.output or "report.html"
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"HTML written to {out} — open in browser to preview")
    else:
        date_str = datetime.now().strftime("%Y-%m-%d")
        out = args.output or f"coverage-report-{date_str}.pdf"
        generate_pdf(html, out)


if __name__ == "__main__":
    main()
