"""Small SQLite store: each mutation writes only the rows it changes."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS teams (team_id TEXT PRIMARY KEY, token TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deployments (deployment_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS callers (
    token TEXT PRIMARY KEY, caller_id TEXT NOT NULL, kind TEXT NOT NULL, team_id TEXT
);
CREATE TABLE IF NOT EXISTS token_history (token TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS releases (
    package TEXT NOT NULL, version TEXT NOT NULL, day INTEGER NOT NULL,
    PRIMARY KEY (package, version)
);
CREATE TABLE IF NOT EXISTS advisories (advisory_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exposures (
    deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (deployment_id, advisory_id)
);
CREATE TABLE IF NOT EXISTS plans (day TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS idempotency (
    caller_id TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL,
    body TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL,
    PRIMARY KEY (caller_id, key)
);
"""


def dump(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def encode_day(value: int) -> str:
    """Keep arbitrarily large days exact even in SQLite's integer-typed columns."""
    return f"d{value}"


def decode_day(value) -> int:
    text = str(value)
    return int(text[1:] if text.startswith("d") else text)


class Store:
    """Durable row storage. Callers serialize mutations with the state lock."""

    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript(SCHEMA)
        day_type = next(row[2] for row in self.db.execute("PRAGMA table_info(plans)")
                        if row[1] == "day")
        if day_type.upper() != "TEXT":
            with self.db:
                self.db.execute("ALTER TABLE plans RENAME TO plans_legacy")
                self.db.execute("CREATE TABLE plans (day TEXT PRIMARY KEY, data TEXT NOT NULL)")
                self.db.execute("INSERT INTO plans SELECT 'd' || day, data FROM plans_legacy")
                self.db.execute("DROP TABLE plans_legacy")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def load(self) -> dict:
        row = self.db.execute("SELECT value FROM meta WHERE key='high_day'").fetchone()
        if row is None:
            return {"high_day": 0, "teams": [], "deployments": [], "callers": [],
                    "token_history": [], "releases": [], "advisories": [],
                    "exposures": [], "plans": [], "idempotency": []}
        return {
            "high_day": int(row[0]),
            "teams": [{"team_id": r[0], "token": r[1]} for r in
                      self.db.execute("SELECT team_id, token FROM teams")],
            "deployments": [json.loads(r[0]) for r in
                            self.db.execute("SELECT data FROM deployments")],
            "callers": [{"token": r[0], "caller_id": r[1], "kind": r[2], "team_id": r[3]}
                        for r in self.db.execute(
                            "SELECT token, caller_id, kind, team_id FROM callers")],
            "token_history": [r[0] for r in self.db.execute("SELECT token FROM token_history")],
            "releases": [{"package": r[0], "version": r[1], "day": decode_day(r[2])} for r in
                         self.db.execute("SELECT package, version, day FROM releases")],
            "advisories": [json.loads(r[0]) for r in
                           self.db.execute("SELECT data FROM advisories")],
            "exposures": [json.loads(r[0]) for r in
                          self.db.execute("SELECT data FROM exposures")],
            "plans": [json.loads(r[0]) for r in self.db.execute("SELECT data FROM plans")],
            "idempotency": [{"caller_id": r[0], "key": r[1], "path": r[2], "body": r[3],
                             "status": r[4], "response": json.loads(r[5])} for r in
                            self.db.execute("SELECT caller_id, key, path, body, status, response "
                                            "FROM idempotency")],
        }

    def reset(self, data: dict) -> None:
        with self.db:
            for table in ("teams", "deployments", "callers", "token_history", "releases",
                          "advisories", "exposures", "plans", "idempotency", "meta"):
                self.db.execute(f"DELETE FROM {table}")
            self.db.executemany("INSERT INTO teams VALUES (?, ?)",
                                [(r["team_id"], r["token"]) for r in data["teams"]])
            self.db.executemany("INSERT INTO deployments VALUES (?, ?)",
                                [(r["deployment_id"], dump(r)) for r in data["deployments"]])
            self.db.executemany("INSERT INTO callers VALUES (?, ?, ?, ?)",
                                [(r["token"], r["caller_id"], r["kind"], r["team_id"])
                                 for r in data["callers"]])
            self.db.executemany("INSERT INTO token_history VALUES (?)",
                                [(value,) for value in data["token_history"]])
            self.db.executemany("INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?)",
                                [(r["caller_id"], r["key"], r["path"], r["body"], r["status"],
                                  dump(r["response"])) for r in data.get("idempotency", [])])
            self.db.execute("INSERT INTO meta VALUES ('high_day', '0')")

    def mutate(self, high_day: int, *, teams=(), deployments=(), releases=(), advisories=(),
               exposures=(), remove_exposures=(), plans=(), callers=(), remove_callers=(),
               history=()) -> None:
        """Commit one logical mutation and its high-water mark atomically."""
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('high_day', ?)",
                            (str(high_day),))
            self.db.executemany("INSERT OR REPLACE INTO teams VALUES (?, ?)",
                                [(r["team_id"], r["token"]) for r in teams])
            self.db.executemany("INSERT OR REPLACE INTO deployments VALUES (?, ?)",
                                [(r["deployment_id"], dump(r)) for r in deployments])
            self.db.executemany("INSERT OR REPLACE INTO releases VALUES (?, ?, ?)",
                                [(r["package"], r["version"], encode_day(r["day"]))
                                 for r in releases])
            self.db.executemany("INSERT OR REPLACE INTO advisories VALUES (?, ?)",
                                [(r["advisory_id"], dump(r)) for r in advisories])
            self.db.executemany("INSERT OR REPLACE INTO exposures VALUES (?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], dump(r))
                                 for r in exposures])
            self.db.executemany("DELETE FROM exposures WHERE deployment_id=? AND advisory_id=?",
                                list(remove_exposures))
            self.db.executemany("INSERT OR REPLACE INTO plans VALUES (?, ?)",
                                [(encode_day(r["day"]), dump(r)) for r in plans])
            self.db.executemany("DELETE FROM callers WHERE token=?",
                                [(value,) for value in remove_callers])
            self.db.executemany("INSERT OR REPLACE INTO callers VALUES (?, ?, ?, ?)",
                                [(r["token"], r["caller_id"], r["kind"], r["team_id"])
                                 for r in callers])
            self.db.executemany("INSERT OR IGNORE INTO token_history VALUES (?)",
                                [(value,) for value in history])

    def save_response(self, row: dict) -> None:
        """Persist a completed idempotent response before it is acknowledged."""
        with self.db:
            self.db.execute("INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?)",
                            (row["caller_id"], row["key"], row["path"], row["body"],
                             row["status"], dump(row["response"])))

    def export(self) -> dict:
        """A service-owned snapshot, useful to the later state-transfer work order."""
        data = self.load()
        data["format"] = "exposure-stage-1"
        return data

    def import_data(self, data: dict) -> None:
        if data.get("format") != "exposure-stage-1":
            raise ValueError("foreign snapshot")
        clean = {key: value for key, value in data.items() if key != "format"}
        self.reset(clean)
        with self.db:
            self.db.execute("UPDATE meta SET value=? WHERE key='high_day'",
                            (str(clean["high_day"]),))
            self.db.executemany("INSERT OR REPLACE INTO releases VALUES (?, ?, ?)",
                                [(r["package"], r["version"], encode_day(r["day"]))
                                 for r in clean["releases"]])
            self.db.executemany("INSERT OR REPLACE INTO advisories VALUES (?, ?)",
                                [(r["advisory_id"], dump(r)) for r in clean["advisories"]])
            self.db.executemany("INSERT OR REPLACE INTO exposures VALUES (?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], dump(r))
                                 for r in clean["exposures"]])
            self.db.executemany("INSERT OR REPLACE INTO plans VALUES (?, ?)",
                                [(encode_day(r["day"]), dump(r)) for r in clean["plans"]])


def default_path() -> str:
    return os.environ.get("EXPOSURE_DB", "/data/exposure.db")
