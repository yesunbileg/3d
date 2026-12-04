import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .common import data_hash, encode, read


METHODS = read(Path(__file__).with_name("skills.json"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Experience:
    """Records proven outcomes. Recipe ranking cannot add or execute new code."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS qualifications (
                    method TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    toolchain TEXT NOT NULL,
                    tested_at TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    PRIMARY KEY (method, revision, toolchain)
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    engine TEXT NOT NULL,
                    library TEXT NOT NULL,
                    profile TEXT NOT NULL,
                    finished_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    run_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    method TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    PRIMARY KEY (run_id, asset_id, method)
                );
                CREATE INDEX IF NOT EXISTS attempt_rank
                    ON attempts (fingerprint, method);
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def qualify(self, toolchain, revision, evidence):
        with closing(self.connect()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO qualifications VALUES (?, ?, ?, ?, ?)",
                [(method, revision, toolchain, now(), encode(result)) for method, result in evidence.items()],
            )

    def compatible(self, fingerprint, toolchain, revision, *, qualified_only=True):
        with closing(self.connect()) as db, db:
            qualified = {method for (method,) in db.execute(
                "SELECT method FROM qualifications WHERE toolchain = ? AND revision = ?", (toolchain, revision)
            )}
            scores = {
                method: (passes, failures) for method, passes, failures in db.execute(
                    """SELECT method, SUM(outcome = 'PASS'), SUM(outcome = 'FAIL')
                       FROM attempts WHERE fingerprint = ? GROUP BY method""",
                    (fingerprint,),
                )
            }
        allowed = [method for method, settings in METHODS.items()
                   if settings["baseline"] or method in qualified or not qualified_only]
        return sorted(allowed, key=lambda m: (-(scores.get(m, (0, 0))[0] - scores.get(m, (0, 0))[1]),
                                              not METHODS[m]["baseline"], m))

    def record(self, run_id, index, path, attempts):
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
                       (run_id, index["engine"], str(path), encode(index["profile"]), now()))
            db.executemany("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?)", attempts)

    def inspect(self):
        with closing(self.connect()) as db, db:
            return {
                "runs": db.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
                "qualifications": [
                    {"method": method, "revision": rev, "toolchain": toolchain, "tested_at": ts, "evidence": json.loads(evidence)}
                    for method, rev, toolchain, ts, evidence in db.execute(
                        "SELECT method, revision, toolchain, tested_at, evidence FROM qualifications ORDER BY method"
                    )
                ],
                "outcomes": [
                    {"method": method, "outcome": outcome, "count": count} for method, outcome, count in db.execute(
                        "SELECT method, outcome, COUNT(*) FROM attempts GROUP BY method, outcome ORDER BY method, outcome"
                    )
                ],
            }


def fingerprint(features, toolchain, revision):
    return data_hash([features, toolchain, revision])
