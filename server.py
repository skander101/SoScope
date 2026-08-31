#!/usr/bin/env python3
"""
SOScope - Coverage Dashboard API Server
Serves coverage data from SQLite to the HTML dashboard.
"""

import argparse
import gzip
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import diff_coverage

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("soscope")


DB_NAME = "coverage.db"
BUILD_ID_RE = re.compile(r'^build-\d+$')

_dashboard_cache = {"data": None, "mtime": 0, "expires": 0}
CACHE_TTL = 60

def _db_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), DB_NAME)

def _cache_dir():
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    os.makedirs(d, exist_ok=True)
    return d


def get_db():
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DB_NAME)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    return db


def get_project_info():
    db = get_db()
    row = db.execute("SELECT * FROM project").fetchone()
    db.close()
    return dict(row) if row else {}


def get_dashboard_data():
    now = time.time()
    db_mtime = os.path.getmtime(_db_path())
    if _dashboard_cache["data"] and _dashboard_cache["mtime"] == db_mtime and now < _dashboard_cache["expires"]:
        return _dashboard_cache["data"]

    db = get_db()

    proj = db.execute("SELECT * FROM project").fetchone()
    project = dict(proj) if proj else {}

    modules = []
    for mod in db.execute("""
        SELECT m.*, mr.module_id FROM modules m
        JOIN module_refs mr ON m.id = mr.id
        ORDER BY m.line_coverage
    """).fetchall():
        modules.append({
            "id": mod["module_id"],
            "name": mod["name"],
            "line_coverage": mod["line_coverage"],
            "branch_coverage": mod["branch_coverage"],
            "line_covered": mod["line_covered"],
            "line_missed": mod["line_missed"],
            "branch_covered": mod["branch_covered"],
            "branch_missed": mod["branch_missed"],
            "instruction_coverage": mod["instruction_coverage"],
            "complexity_coverage": mod["complexity_coverage"],
        })

    builds_real = []
    builds_mock = []
    build_rows = db.execute("""
        SELECT br.id AS build_ref_id, br.build_id, br.date, br.source,
               mr.module_id, m.name AS module_name,
               mb.line_coverage, mb.branch_coverage,
               mb.line_covered, mb.line_missed, mb.branch_covered, mb.branch_missed
        FROM build_refs br
        LEFT JOIN module_builds mb ON mb.build_id = br.id
        LEFT JOIN module_refs mr ON mb.module_id = mr.id
        LEFT JOIN modules m ON mb.module_id = m.id
        ORDER BY br.id, m.line_coverage
    """).fetchall()

    from itertools import groupby
    for build_ref_id, rows in groupby(build_rows, key=lambda r: r["build_ref_id"]):
        mod_snapshots = []
        first = None
        for row in rows:
            if first is None:
                first = row
            if row["module_id"] is not None:
                mod_snapshots.append({
                    "id": row["module_id"],
                    "name": row["module_name"],
                    "line_coverage": row["line_coverage"],
                    "branch_coverage": row["branch_coverage"],
                    "line_covered": row["line_covered"],
                    "line_missed": row["line_missed"],
                    "branch_covered": row["branch_covered"],
                    "branch_missed": row["branch_missed"],
                })
        entry = {
            "id": first["build_id"],
            "date": first["date"],
            "modules": mod_snapshots,
        }
        if first["source"] == "mock":
            builds_mock.append(entry)
        else:
            builds_real.append(entry)

    db.close()

    result = {
        "project": {
            "name": project.get("name", "Solife"),
            "initiative": project.get("initiative", ""),
            "generated_at": project.get("generated_at", ""),
        },
        "summary": {
            "total_modules": project.get("total_modules", 0),
            "total_packages": project.get("total_packages", 0),
            "total_line_coverage": project.get("total_line_coverage", 0),
            "total_branch_coverage": project.get("total_branch_coverage", 0),
            "total_line_covered": project.get("total_line_covered", 0),
            "total_line_missed": project.get("total_line_missed", 0),
            "total_branch_covered": project.get("total_branch_covered", 0),
            "total_branch_missed": project.get("total_branch_missed", 0),
            "effective_line_coverage": project.get("effective_line_coverage") or project.get("total_line_coverage", 0),
            "effective_branch_coverage": project.get("effective_branch_coverage") or project.get("total_branch_coverage", 0),
            "effective_line_covered": project.get("effective_line_covered") or project.get("total_line_covered", 0),
            "effective_line_missed": project.get("effective_line_missed") or project.get("total_line_missed", 0),
            "effective_branch_covered": project.get("effective_branch_covered") or project.get("total_branch_covered", 0),
            "effective_branch_missed": project.get("effective_branch_missed") or project.get("total_branch_missed", 0),
        },
        "modules": modules,
        "historical_builds": builds_real,
        "historical_builds_real": builds_real,
        "historical_builds_mock": builds_mock,
    }

    _dashboard_cache["data"] = result
    _dashboard_cache["mtime"] = db_mtime
    _dashboard_cache["expires"] = now + CACHE_TTL

    return result


def get_module_packages(module_id):
    db = get_db()
    ref = db.execute("SELECT id FROM module_refs WHERE module_id=?", (module_id,)).fetchone()
    if not ref:
        db.close()
        return None
    pkgs = []
    for pkg in db.execute("SELECT * FROM packages WHERE module_id=? ORDER BY name", (ref["id"],)).fetchall():
        pkgs.append({
            "name": pkg["name"],
            "line_coverage": pkg["line_coverage"],
            "branch_coverage": pkg["branch_coverage"],
            "line_covered": pkg["line_covered"],
            "line_missed": pkg["line_missed"],
            "branch_covered": pkg["branch_covered"],
            "branch_missed": pkg["branch_missed"],
        })
    db.close()
    return {"module_id": module_id, "packages": pkgs}


def get_all_packages():
    db = get_db()
    pkgs = []
    for row in db.execute("""
        SELECT p.name, p.line_coverage, p.branch_coverage,
               p.line_covered, p.line_missed, p.branch_covered, p.branch_missed,
               mr.module_id as module_ref, m.name as module_name
        FROM packages p
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
        ORDER BY p.line_coverage
    """).fetchall():
        pkgs.append({
            "module_id": row["module_ref"],
            "module_name": row["module_name"],
            "name": row["name"],
            "line_coverage": row["line_coverage"],
            "branch_coverage": row["branch_coverage"],
            "line_covered": row["line_covered"],
            "line_missed": row["line_missed"],
            "branch_covered": row["branch_covered"],
            "branch_missed": row["branch_missed"],
        })
    db.close()
    return {"packages": pkgs}


def get_all_methods():
    db = get_db()
    meths = []
    for row in db.execute("""
        SELECT mth.name as method_name, mth.line,
               mth.line_covered, mth.line_missed,
               mth.branch_covered, mth.branch_missed,
               c.name as class_name,
               p.name as package_name,
               mr.module_id, m.name as module_name
        FROM methods mth
        JOIN classes c ON mth.class_id = c.id
        JOIN packages p ON c.package_id = p.id
        JOIN module_refs mr ON p.module_id = mr.id
        JOIN modules m ON p.module_id = m.id
        ORDER BY CAST(mth.line_covered AS REAL) / MAX(mth.line_covered + mth.line_missed, 1)
    """).fetchall():
        meths.append({
            "module_id": row["module_id"],
            "module_name": row["module_name"],
            "package": row["package_name"],
            "class": row["class_name"],
            "name": row["method_name"],
            "line": row["line"],
            "line_covered": row["line_covered"],
            "line_missed": row["line_missed"],
            "branch_covered": row["branch_covered"] or 0,
            "branch_missed": row["branch_missed"] or 0,
        })
    db.close()
    return {"methods": meths}


def get_module_detail(module_id):
    db = get_db()

    ref = db.execute("SELECT id FROM module_refs WHERE module_id=?", (module_id,)).fetchone()
    if not ref:
        db.close()
        return None
    ref_id = ref["id"]

    mod = db.execute("SELECT * FROM modules WHERE id=?", (ref_id,)).fetchone()
    if not mod:
        db.close()
        return None

    pkg_rows = db.execute("SELECT * FROM packages WHERE module_id=? ORDER BY name", (ref_id,)).fetchall()
    pkg_ids = {pkg["id"]: pkg for pkg in pkg_rows}

    all_methods = db.execute("""
        SELECT m.*, c.name as class_name, c.package_id
        FROM methods m JOIN classes c ON m.class_id = c.id
        WHERE c.package_id IN (SELECT id FROM packages WHERE module_id=?)
        ORDER BY c.name, m.name
    """, (ref_id,)).fetchall()

    from itertools import groupby
    methods_by_pkg = {}
    for pkg_id, meths in groupby(all_methods, key=lambda r: r["package_id"]):
        methods_by_pkg[pkg_id] = [
            {
                "class": m["class_name"],
                "name": m["name"],
                "line": m["line"],
                "line_covered": m["line_covered"],
                "line_missed": m["line_missed"],
                "branch_covered": m["branch_covered"] or 0,
                "branch_missed": m["branch_missed"] or 0,
            }
            for m in meths
        ]

    pkgs = []
    for pkg in pkg_rows:
        pkgs.append({
            "name": pkg["name"],
            "line_coverage": pkg["line_coverage"],
            "branch_coverage": pkg["branch_coverage"],
            "line_covered": pkg["line_covered"],
            "line_missed": pkg["line_missed"],
            "branch_covered": pkg["branch_covered"],
            "branch_missed": pkg["branch_missed"],
            "methods": methods_by_pkg.get(pkg["id"], []),
        })

    build_rows = db.execute("""
        SELECT br.build_id, br.date,
               mb.line_coverage, mb.branch_coverage,
               p.name AS pkg_name, pb.line_coverage AS pkg_lc, pb.branch_coverage AS pkg_bc
        FROM build_refs br
        LEFT JOIN module_builds mb ON mb.build_id = br.id AND mb.module_id = ?
        LEFT JOIN package_builds pb ON pb.build_id = br.id
        LEFT JOIN packages p ON pb.package_id = p.id AND p.module_id = ?
        ORDER BY br.id
    """, (ref_id, ref_id)).fetchall()

    builds = []
    for build_id, rows in groupby(build_rows, key=lambda r: r["build_id"]):
        rows = list(rows)
        first = rows[0]
        mb_lc = first["line_coverage"]
        mb_bc = first["branch_coverage"]
        pkg_builds = []
        for row in rows:
            if row["pkg_name"] is not None:
                pkg_builds.append({
                    "name": row["pkg_name"],
                    "line_coverage": row["pkg_lc"],
                    "branch_coverage": row["pkg_bc"],
                })
        builds.append({
            "id": first["build_id"],
            "date": first["date"],
            "line_coverage": mb_lc,
            "branch_coverage": mb_bc,
            "packages": pkg_builds,
        })

    proj = db.execute("SELECT name FROM project").fetchone()
    db.close()

    return {
        "project_name": proj["name"] if proj else "Solife",
        "module": {
            "id": module_id,
            "name": mod["name"],
            "line_coverage": mod["line_coverage"],
            "branch_coverage": mod["branch_coverage"],
            "line_covered": mod["line_covered"],
            "line_missed": mod["line_missed"],
            "branch_covered": mod["branch_covered"],
            "branch_missed": mod["branch_missed"],
            "instruction_coverage": mod["instruction_coverage"],
            "complexity_coverage": mod["complexity_coverage"],
            "packages": pkgs,
        },
        "historical_builds": builds,
    }


def get_package_detail(module_id, package_name):
    db = get_db()

    ref = db.execute("SELECT id FROM module_refs WHERE module_id=?", (module_id,)).fetchone()
    if not ref:
        db.close()
        return None
    ref_id = ref["id"]

    pkg = db.execute(
        "SELECT * FROM packages WHERE module_id=? AND name=?",
        (ref_id, package_name)
    ).fetchone()
    if not pkg:
        db.close()
        return None

    mod = db.execute("SELECT name FROM modules WHERE id=?", (ref_id,)).fetchone()

    methods = []
    for meth in db.execute("""
        SELECT m.*, c.name as class_name FROM methods m
        JOIN classes c ON m.class_id = c.id
        WHERE c.package_id=? ORDER BY c.name, m.name
    """, (pkg["id"],)).fetchall():
        methods.append({
            "class": meth["class_name"],
            "name": meth["name"],
            "line": meth["line"],
            "line_covered": meth["line_covered"],
            "line_missed": meth["line_missed"],
            "branch_covered": meth["branch_covered"] or 0,
            "branch_missed": meth["branch_missed"] or 0,
        })

    builds = db.execute("""
        SELECT br.build_id, br.date, pb.line_coverage, pb.branch_coverage
        FROM build_refs br
        LEFT JOIN package_builds pb ON pb.build_id = br.id AND pb.package_id = ?
        ORDER BY br.id
    """, (pkg["id"],)).fetchall()

    build_list = []
    for b in builds:
        if b["line_coverage"] is not None:
            build_list.append({
                "id": b["build_id"],
                "date": b["date"],
                "line_coverage": b["line_coverage"],
                "branch_coverage": b["branch_coverage"],
            })

    proj = db.execute("SELECT name FROM project").fetchone()
    db.close()

    return {
        "project_name": proj["name"] if proj else "Solife",
        "module_name": mod["name"] if mod else "",
        "module_id": module_id,
        "package": {
            "name": pkg["name"],
            "line_coverage": pkg["line_coverage"],
            "branch_coverage": pkg["branch_coverage"],
            "line_covered": pkg["line_covered"],
            "line_missed": pkg["line_missed"],
            "branch_covered": pkg["branch_covered"],
            "branch_missed": pkg["branch_missed"],
            "methods": methods,
        },
        "historical_builds": build_list,
    }


def get_builds_list():
    db = get_db()
    builds = [
        {"id": b["build_id"], "date": b["date"], "source": b["source"]}
        for b in db.execute("SELECT build_id, date, source FROM build_refs ORDER BY id").fetchall()
    ]
    db.close()
    return {"builds": builds}


def get_build_diff(from_id, to_id, top=100, top_packages=200):
    db = get_db()
    try:
        return diff_coverage.diff_builds(db, from_id, to_id, top=top, top_packages=top_packages)
    finally:
        db.close()


class DashboardHandler(SimpleHTTPRequestHandler):
    def send_json(self, data):
        body = json.dumps(data).encode()
        accept = self.headers.get("Accept-Encoding", "")
        if "gzip" in accept:
            body = gzip.compress(body)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:8080")
        self.send_header("Cache-Control", "max-age=60")
        self.end_headers()
        self.wfile.write(body)

    def _send_pdf(self, tmp_path, filename):
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:8080")
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        with open(tmp_path, "rb") as f:
            self.wfile.write(f.read())

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        try:
            self._handle_request(path, params)
        except Exception as e:
            logger.exception("Unhandled error on %s", path)
            try:
                self.send_response(500)
                self.send_json({"error": str(e)})
            except Exception:
                pass

    def _handle_request(self, path, params):
        if path == "/api/dashboard":
            self.send_response(200)
            self.send_json(get_dashboard_data())

        elif path == "/api/module":
            module_id = params.get("id", [None])[0]
            if not module_id:
                self.send_error(400, "Missing module id")
                return
            data = get_module_detail(module_id)
            if not data:
                self.send_error(404, "Module not found")
                return
            self.send_response(200)
            self.send_json(data)

        elif path == "/api/module-packages":
            module_id = params.get("id", [None])[0]
            if not module_id:
                self.send_error(400, "Missing module id")
                return
            data = get_module_packages(module_id)
            if not data:
                self.send_error(404, "Module not found")
                return
            self.send_response(200)
            self.send_json(data)

        elif path == "/api/all-packages":
            self.send_response(200)
            self.send_json(get_all_packages())

        elif path == "/api/all-methods":
            self.send_response(200)
            self.send_json(get_all_methods())

        elif path == "/api/report":
            report_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.py")
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp_path = tmp.name
            try:
                result = subprocess.run(
                    [sys.executable, report_script, "-o", tmp_path],
                    capture_output=True, text=True, timeout=120
                )
                if result.returncode != 0:
                    raise RuntimeError(f"report.py failed: {result.stderr}")
                self._send_pdf(tmp_path, "coverage-report.pdf")
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            return

        elif path == "/api/package":
            module_id = params.get("module", [None])[0]
            package_name = params.get("package", [None])[0]
            if not module_id or not package_name:
                self.send_error(400, "Missing module or package")
                return
            data = get_package_detail(module_id, package_name)
            if not data:
                self.send_error(404, "Package not found")
                return
            self.send_response(200)
            self.send_json(data)

        elif path == "/api/builds":
            self.send_response(200)
            self.send_json(get_builds_list())

        elif path == "/api/diff/report":
            from_id = params.get("from", [None])[0]
            to_id = params.get("to", [None])[0]
            if not from_id or not to_id:
                self.send_error(400, "Missing from/to build ids")
                return
            if not BUILD_ID_RE.match(from_id) or not BUILD_ID_RE.match(to_id):
                self.send_error(400, "Invalid build id format")
                return
            try:
                top = int(params.get("top", ["100"])[0])
                top_packages = int(params.get("top_packages", ["200"])[0])
            except ValueError:
                self.send_error(400, "top/top_packages must be integers")
                return
            report_script = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "report_diff.py"
            )
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp_path = tmp.name
            try:
                result = subprocess.run(
                    [sys.executable, report_script, "--from", from_id, "--to", to_id,
                     "--top", str(top), "--top-packages", str(top_packages), "-o", tmp_path],
                    capture_output=True, text=True, timeout=120,
                )
                if result.returncode == 2:
                    self.send_error(404, result.stderr.strip() or "Unknown build id")
                    return
                if result.returncode != 0:
                    raise RuntimeError(f"report_diff.py failed: {result.stderr}")
                self._send_pdf(tmp_path, f"build-diff-{from_id}-{to_id}.pdf")
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            return

        elif path == "/api/diff":
            from_id = params.get("from", [None])[0]
            to_id = params.get("to", [None])[0]
            if not from_id or not to_id:
                self.send_error(400, "Missing from/to build ids")
                return
            if not BUILD_ID_RE.match(from_id) or not BUILD_ID_RE.match(to_id):
                self.send_error(400, "Invalid build id format")
                return
            try:
                top = int(params.get("top", ["100"])[0])
                top_packages = int(params.get("top_packages", ["200"])[0])
            except ValueError:
                self.send_error(400, "top/top_packages must be integers")
                return
            try:
                data = get_build_diff(from_id, to_id, top=top, top_packages=top_packages)
            except KeyError as e:
                self.send_error(404, str(e))
                return
            self.send_response(200)
            self.send_json(data)

        else:
            super().do_GET()

    def log_message(self, format, *args):
        if "/api/" in str(args[0]):
            logger.info(format, *args)


def main():
    parser = argparse.ArgumentParser(description="SOScope Coverage Dashboard Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)), help="Port (default: 8080)")
    args = parser.parse_args()

    server = HTTPServer((args.host, args.port), DashboardHandler)
    print(f"Dashboard server running at http://{args.host}:{args.port}")
    print(f"  Dashboard: http://{args.host}:{args.port}/dashboard.html")
    print(f"  API:       http://{args.host}:{args.port}/api/dashboard")
    print("Press Ctrl+C to stop")
    server.serve_forever()


if __name__ == "__main__":
    main()
