"""
Incremental SQLite schema migrations for coverage.db.

Instead of dropping and recreating every table on each extraction run, the
schema is versioned with SQLite's ``PRAGMA user_version`` and upgraded in
place, one migration at a time.  Existing databases are upgraded without data
loss; fresh databases run every migration in order.

Usage:
    from schema_migrations import migrate, current_version
    migrate(db)          # upgrade to the latest schema
    migrate(db, to=1)    # upgrade to a specific version (used by tests)

Migrations are idempotent guard-railed where it matters (index/column
existence checks) so a half-applied migration can be safely re-run.
"""

SCHEMA_VERSION = 4

# ---------------------------------------------------------------------------
# Migration 1 — base schema (identical to the original init_db layout)
# ---------------------------------------------------------------------------

MIGRATION_1_SQL = """
CREATE TABLE IF NOT EXISTS project (
    name TEXT,
    initiative TEXT,
    generated_at TEXT,
    total_line_coverage REAL,
    total_branch_coverage REAL,
    total_line_covered INTEGER,
    total_line_missed INTEGER,
    total_branch_covered INTEGER,
    total_branch_missed INTEGER,
    total_modules INTEGER,
    total_packages INTEGER,
    effective_line_coverage REAL,
    effective_branch_coverage REAL,
    effective_line_covered INTEGER,
    effective_line_missed INTEGER,
    effective_branch_covered INTEGER,
    effective_branch_missed INTEGER
);
CREATE TABLE IF NOT EXISTS module_refs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module_id TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS build_refs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    build_id TEXT UNIQUE,
    date TEXT,
    source TEXT DEFAULT 'real'
);
CREATE TABLE IF NOT EXISTS modules (
    id INTEGER PRIMARY KEY,
    name TEXT,
    line_coverage REAL, branch_coverage REAL,
    line_covered INTEGER, line_missed INTEGER,
    branch_covered INTEGER, branch_missed INTEGER,
    instruction_coverage REAL, complexity_coverage REAL,
    complexity_missed INTEGER,
    FOREIGN KEY (id) REFERENCES module_refs(id)
);
CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module_id INTEGER, name TEXT,
    line_coverage REAL, branch_coverage REAL,
    line_covered INTEGER, line_missed INTEGER,
    branch_covered INTEGER, branch_missed INTEGER,
    complexity_covered INTEGER, complexity_missed INTEGER,
    FOREIGN KEY (module_id) REFERENCES module_refs(id)
);
CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER,
    name TEXT,
    sourcefilename TEXT,
    line_covered INTEGER, line_missed INTEGER,
    branch_covered INTEGER, branch_missed INTEGER,
    complexity_covered INTEGER, complexity_missed INTEGER,
    FOREIGN KEY (package_id) REFERENCES packages(id),
    UNIQUE(package_id, name)
);
CREATE TABLE IF NOT EXISTS methods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    class_id INTEGER,
    name TEXT,
    line INTEGER, line_covered INTEGER, line_missed INTEGER,
    branch_covered INTEGER, branch_missed INTEGER,
    complexity_covered INTEGER, complexity_missed INTEGER,
    FOREIGN KEY (class_id) REFERENCES classes(id)
);
CREATE TABLE IF NOT EXISTS module_builds (
    build_id INTEGER, module_id INTEGER,
    line_coverage REAL, branch_coverage REAL,
    line_covered INTEGER, line_missed INTEGER,
    branch_covered INTEGER, branch_missed INTEGER,
    FOREIGN KEY (build_id) REFERENCES build_refs(id),
    FOREIGN KEY (module_id) REFERENCES module_refs(id)
);
CREATE TABLE IF NOT EXISTS package_builds (
    build_id INTEGER, package_id INTEGER,
    line_coverage REAL, branch_coverage REAL,
    FOREIGN KEY (build_id) REFERENCES build_refs(id),
    FOREIGN KEY (package_id) REFERENCES packages(id)
);
CREATE INDEX IF NOT EXISTS idx_pkg_module ON packages(module_id);
CREATE INDEX IF NOT EXISTS idx_cls_package ON classes(package_id);
CREATE INDEX IF NOT EXISTS idx_meth_class ON methods(class_id);
CREATE INDEX IF NOT EXISTS idx_modb_build ON module_builds(build_id);
CREATE INDEX IF NOT EXISTS idx_modb_module ON module_builds(module_id);
CREATE INDEX IF NOT EXISTS idx_pkgb_build ON package_builds(build_id);
"""


# ---------------------------------------------------------------------------
# Migration 2 — build-diff support
#   * methods get a stable identity: UNIQUE(class_id, name, line) so that
#     method coverage can be historized across runs (deduplicates any legacy
#     duplicate rows, keeping the lowest id).
#   * method_builds table stores per-build method coverage for the recent
#     builds (bounded window) used by the build-to-build diff report.
#   * package_builds gains covered/missed counters for richer diffs.
#   * packages get a unique (module_id, name) so package ids stay stable
#     across extraction runs (keeps package_builds history valid).
# ---------------------------------------------------------------------------


def _column_names(db, table):
    return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def _has_index(db, index_name):
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
        (index_name,),
    ).fetchone()
    return row is not None


def _apply_migration_2(db):
    if not _has_index(db, "idx_meth_unique"):
        db.execute("""
            CREATE TABLE methods_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_id INTEGER,
                name TEXT,
                line INTEGER, line_covered INTEGER, line_missed INTEGER,
                branch_covered INTEGER, branch_missed INTEGER,
                complexity_covered INTEGER, complexity_missed INTEGER,
                FOREIGN KEY (class_id) REFERENCES classes(id),
                UNIQUE(class_id, name, line)
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO methods_new (
                class_id, name, line,
                line_covered, line_missed,
                branch_covered, branch_missed,
                complexity_covered, complexity_missed)
            SELECT class_id, name, line,
                   line_covered, line_missed,
                   branch_covered, branch_missed,
                   complexity_covered, complexity_missed
            FROM methods
            ORDER BY id
        """)
        db.execute("DROP TABLE methods")
        db.execute("ALTER TABLE methods_new RENAME TO methods")
        db.execute("CREATE INDEX idx_meth_class ON methods(class_id)")
        db.execute(
            "CREATE UNIQUE INDEX idx_meth_unique ON methods(class_id, name, line)"
        )

    db.execute("""
        CREATE TABLE IF NOT EXISTS method_builds (
            build_id INTEGER,
            method_id INTEGER,
            line_covered INTEGER, line_missed INTEGER,
            branch_covered INTEGER, branch_missed INTEGER,
            complexity_covered INTEGER, complexity_missed INTEGER,
            FOREIGN KEY (build_id) REFERENCES build_refs(id),
            FOREIGN KEY (method_id) REFERENCES methods(id),
            PRIMARY KEY (build_id, method_id)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_mb_build ON method_builds(build_id)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_mb_method ON method_builds(method_id)")

    for col in (
        "line_covered",
        "line_missed",
        "branch_covered",
        "branch_missed",
    ):
        if col not in _column_names(db, "package_builds"):
            db.execute(f"ALTER TABLE package_builds ADD COLUMN {col} INTEGER")

    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pkg_module_name ON packages(module_id, name)"
    )

    # Backfill covered/missed counters for legacy package_builds rows (written
    # before the counters existed) by deriving them from the stored coverage
    # percentage and the package's current line/branch totals.
    _backfill_package_builds(db)

    # Idempotent snapshot writes key on the natural (build_id, child) pair, so
    # a build's rows are never written twice across extraction runs.
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_modb_unique ON module_builds(build_id, module_id)"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pkgb_unique ON package_builds(build_id, package_id)"
    )


def _backfill_package_builds(db):
    rows = db.execute("""
        SELECT pb.rowid, p.line_covered + p.line_missed,
               p.branch_covered + p.branch_missed,
               pb.line_coverage, pb.branch_coverage
        FROM package_builds pb
        JOIN packages p ON p.id = pb.package_id
        WHERE pb.line_covered IS NULL
    """).fetchall()
    if not rows:
        return
    db.executemany(
        "UPDATE package_builds SET line_covered=?, line_missed=?, "
        "branch_covered=?, branch_missed=? WHERE rowid=?",
        [
            (
                round(total_l * lc / 100), total_l - round(total_l * lc / 100),
                round(total_b * bc / 100), total_b - round(total_b * bc / 100),
                rid,
            )
            for rid, total_l, total_b, lc, bc in rows
        ],
    )


# ---------------------------------------------------------------------------
# Migration 3 — scan-based build history + method_builds compaction
#   * build_refs gains a `fingerprint` column: scan builds store a SHA-256 of the
#     parsed coverage data so extract_coverage can skip creating a build when
#     nothing changed (each activation that changes the data = one build).
#   * method_builds is rebuilt WITHOUT ROWID with only the counters the diff
#     actually uses (line/branch).  The composite PK (build_id, method_id)
#     already serves every build_id lookup, so the secondary indexes
#     idx_mb_build (redundant) and idx_mb_method are dropped.  This cuts the
#     per-build method history cost by roughly 75%.
# ---------------------------------------------------------------------------


def _apply_migration_3(db):
    if "fingerprint" not in _column_names(db, "build_refs"):
        db.execute("ALTER TABLE build_refs ADD COLUMN fingerprint TEXT")

    if "complexity_covered" in _column_names(db, "method_builds"):
        db.execute("""
            CREATE TABLE method_builds_new (
                build_id INTEGER NOT NULL,
                method_id INTEGER NOT NULL,
                line_covered INTEGER, line_missed INTEGER,
                branch_covered INTEGER, branch_missed INTEGER,
                PRIMARY KEY (build_id, method_id)
            ) WITHOUT ROWID
        """)
        db.execute("""
            INSERT INTO method_builds_new (build_id, method_id,
                line_covered, line_missed, branch_covered, branch_missed)
            SELECT build_id, method_id,
                   line_covered, line_missed, branch_covered, branch_missed
            FROM method_builds
        """)
        db.execute("DROP TABLE method_builds")
        db.execute("ALTER TABLE method_builds_new RENAME TO method_builds")

    # The secondary method_builds indexes are gone with the rebuild; drop them
    # explicitly for safety in case they somehow still exist.
    if _has_index(db, "idx_mb_build"):
        db.execute("DROP INDEX idx_mb_build")
    if _has_index(db, "idx_mb_method"):
        db.execute("DROP INDEX idx_mb_method")


# ---------------------------------------------------------------------------
# Migration 4 — schema hardening: NOT NULL constraints, dedup, indexes
# ---------------------------------------------------------------------------


def _apply_migration_4(db):
    # Deduplicate packages rows before adding unique index (safety net)
    dupes = db.execute("""
        SELECT module_id, name, MIN(id) as keep_id, COUNT(*) as cnt
        FROM packages GROUP BY module_id, name HAVING cnt > 1
    """).fetchall()
    for module_id, name, keep_id, cnt in dupes:
        dups = db.execute(
            "SELECT id FROM packages WHERE module_id=? AND name=? AND id!=?",
            (module_id, name, keep_id),
        ).fetchall()
        dup_ids = [r[0] for r in dups]
        if dup_ids:
            placeholders = ",".join("?" * len(dup_ids))
            db.execute(f"DELETE FROM package_builds WHERE package_id IN ({placeholders})", dup_ids)
            db.execute(f"DELETE FROM packages WHERE id IN ({placeholders})", dup_ids)

    # Recreate module_builds with NOT NULL constraints
    db.execute("""
        CREATE TABLE module_builds_new (
            build_id INTEGER NOT NULL,
            module_id INTEGER NOT NULL,
            line_coverage REAL, branch_coverage REAL,
            line_covered INTEGER, line_missed INTEGER,
            branch_covered INTEGER, branch_missed INTEGER,
            FOREIGN KEY (build_id) REFERENCES build_refs(id),
            FOREIGN KEY (module_id) REFERENCES module_refs(id)
        )
    """)
    db.execute("""
        INSERT INTO module_builds_new
        SELECT build_id, module_id, line_coverage, branch_coverage,
               line_covered, line_missed, branch_covered, branch_missed
        FROM module_builds
    """)
    db.execute("DROP TABLE module_builds")
    db.execute("ALTER TABLE module_builds_new RENAME TO module_builds")
    db.execute("CREATE INDEX idx_modb_build ON module_builds(build_id)")
    db.execute("CREATE INDEX idx_modb_module ON module_builds(module_id)")
    db.execute("CREATE UNIQUE INDEX idx_modb_unique ON module_builds(build_id, module_id)")

    # Recreate package_builds with NOT NULL constraints
    db.execute("""
        CREATE TABLE package_builds_new (
            build_id INTEGER NOT NULL,
            package_id INTEGER NOT NULL,
            line_coverage REAL, branch_coverage REAL,
            line_covered INTEGER, line_missed INTEGER,
            branch_covered INTEGER, branch_missed INTEGER,
            FOREIGN KEY (build_id) REFERENCES build_refs(id),
            FOREIGN KEY (package_id) REFERENCES packages(id)
        )
    """)
    db.execute("""
        INSERT INTO package_builds_new
        SELECT build_id, package_id, line_coverage, branch_coverage,
               line_covered, line_missed, branch_covered, branch_missed
        FROM package_builds
    """)
    db.execute("DROP TABLE package_builds")
    db.execute("ALTER TABLE package_builds_new RENAME TO package_builds")
    db.execute("CREATE INDEX idx_pkgb_build ON package_builds(build_id)")
    db.execute("CREATE UNIQUE INDEX idx_pkgb_unique ON package_builds(build_id, package_id)")


# ---------------------------------------------------------------------------
# Migration registry (ordered, strictly increasing versions)
# ---------------------------------------------------------------------------

MIGRATIONS = [
    (1, "Base schema", MIGRATION_1_SQL, None),
    (2, "Build-diff support: stable methods, method_builds, package counts", None, _apply_migration_2),
    (3, "Scan-based builds: build_refs.fingerprint, compact method_builds", None, _apply_migration_3),
    (4, "Schema hardening: NOT NULL constraints, dedup packages", None, _apply_migration_4),
]


def current_version(db):
    """Return the current schema version of the database."""
    return db.execute("PRAGMA user_version").fetchone()[0]


def migrate(db, to=None):
    """
    Upgrade ``db`` to the latest schema version (or to ``to`` when given).

    Each pending migration is applied inside a transaction together with the
    ``PRAGMA user_version`` bump, so a failure rolls back cleanly.
    """
    version = current_version(db)
    for num, _name, sql, fn in MIGRATIONS:
        if num <= version:
            continue
        if to is not None and num > to:
            break
        with db:
            if fn is not None:
                fn(db)
            elif sql:
                db.executescript(sql)
            db.execute(f"PRAGMA user_version = {num}")
        version = num
    return version


if __name__ == "__main__":
    import sqlite3

    db = sqlite3.connect("coverage.db")
    print(f"schema was at version {current_version(db)}")
    print(f"migrated to version {migrate(db)}")
    db.close()
