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
    ecosystem TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, day TEXT NOT NULL,
    requires TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (ecosystem, package, version)
);
CREATE TABLE IF NOT EXISTS advisories (advisory_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exposures (
    deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (deployment_id, advisory_id)
);
CREATE TABLE IF NOT EXISTS plans (day TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS yanks (
    ecosystem TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL, day TEXT NOT NULL,
    PRIMARY KEY (ecosystem, package, version)
);
CREATE TABLE IF NOT EXISTS freezes (
    deployment_id TEXT NOT NULL, from_day TEXT NOT NULL,
    until_day TEXT NOT NULL, day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS acceptances (
    deployment_id TEXT NOT NULL, advisory_id TEXT NOT NULL,
    from_day TEXT NOT NULL, until_day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
    caller_id TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL,
    body TEXT NOT NULL, status INTEGER NOT NULL, response TEXT NOT NULL,
    PRIMARY KEY (caller_id, key)
);
"""
TABLES = ("teams", "deployments", "callers", "token_history", "releases", "advisories",
          "exposures", "plans", "yanks", "freezes", "acceptances", "idempotency", "meta")


def dump(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def encode_day(value: int) -> str:
    return f"d{value}"


def decode_day(value) -> int:
    text = str(value)
    return int(text[1:] if text.startswith("d") else text)


def _empty() -> dict:
    return {"high_day": 0, "as_of_floor": 0, "scan_floor": 0, "teams": [], "deployments": [],
            "callers": [], "token_history": [], "releases": [], "advisories": [], "exposures": [],
            "plans": [], "yanks": [], "freezes": [], "acceptances": [], "idempotency": []}


def _normalize(data: dict) -> dict:
    """Add defaults to documents produced by an earlier-stage database."""
    data.setdefault("as_of_floor", 0)
    data.setdefault("scan_floor", 0)
    data.setdefault("acceptances", [])
    for release in data["releases"]:
        release.setdefault("requires", [])
    for deployment in data["deployments"]:
        for row in deployment["packages"]:
            row.setdefault("ecosystem", "plain")
        deployment["packages"].sort(key=lambda row: (row["ecosystem"], row["package"]))
    for name in ("advisories", "exposures"):
        for row in data[name]:
            row.setdefault("ecosystem", "plain")
            if name == "advisories":
                row.setdefault("amended_day", None)
                row.setdefault("withdrawn_day", None)
    for plan in data["plans"]:
        for row in plan["upgrades"]:
            row.setdefault("ecosystem", "plain")
    data.setdefault("yanks", [])
    data.setdefault("freezes", [])
    return data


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
        release_columns = {row[1] for row in self.db.execute("PRAGMA table_info(releases)")}
        if "ecosystem" not in release_columns:
            with self.db:
                self.db.execute("ALTER TABLE releases RENAME TO releases_legacy")
                self.db.execute("""CREATE TABLE releases (
                    ecosystem TEXT NOT NULL, package TEXT NOT NULL, version TEXT NOT NULL,
                    day TEXT NOT NULL, requires TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (ecosystem, package, version))""")
                self.db.execute("INSERT INTO releases (ecosystem, package, version, day) "
                                "SELECT 'plain', package, version, day FROM releases_legacy")
                self.db.execute("DROP TABLE releases_legacy")
        release_columns = {row[1] for row in self.db.execute("PRAGMA table_info(releases)")}
        if "requires" not in release_columns:
            with self.db:
                self.db.execute("ALTER TABLE releases ADD COLUMN requires TEXT NOT NULL DEFAULT '[]'")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def load(self) -> dict:
        row = self.db.execute("SELECT value FROM meta WHERE key='high_day'").fetchone()
        if row is None:
            return _empty()
        floor = self.db.execute("SELECT value FROM meta WHERE key='as_of_floor'").fetchone()
        scan_floor = self.db.execute("SELECT value FROM meta WHERE key='scan_floor'").fetchone()
        data = {
            "high_day": int(row[0]),
            "as_of_floor": int(floor[0]) if floor is not None else 0,
            "scan_floor": int(scan_floor[0]) if scan_floor is not None else 0,
            "teams": [{"team_id": r[0], "token": r[1]} for r in
                      self.db.execute("SELECT team_id, token FROM teams")],
            "deployments": [json.loads(r[0]) for r in
                            self.db.execute("SELECT data FROM deployments")],
            "callers": [{"token": r[0], "caller_id": r[1], "kind": r[2], "team_id": r[3]}
                        for r in self.db.execute(
                            "SELECT token, caller_id, kind, team_id FROM callers")],
            "token_history": [r[0] for r in self.db.execute("SELECT token FROM token_history")],
            "releases": [{"ecosystem": r[0], "package": r[1], "version": r[2],
                          "day": decode_day(r[3]), "requires": json.loads(r[4])} for r in
                         self.db.execute(
                             "SELECT ecosystem, package, version, day, requires FROM releases")],
            "advisories": [json.loads(r[0]) for r in
                           self.db.execute("SELECT data FROM advisories")],
            "exposures": [json.loads(r[0]) for r in
                          self.db.execute("SELECT data FROM exposures")],
            "plans": [json.loads(r[0]) for r in self.db.execute("SELECT data FROM plans")],
            "yanks": [{"ecosystem": r[0], "package": r[1], "version": r[2],
                       "day": decode_day(r[3])} for r in self.db.execute(
                           "SELECT ecosystem, package, version, day FROM yanks")],
            "freezes": [{"deployment_id": r[0], "from": decode_day(r[1]),
                          "until": decode_day(r[2]), "day": decode_day(r[3])} for r in
                        self.db.execute("SELECT deployment_id, from_day, until_day, day "
                                        "FROM freezes")],
            "acceptances": [{"deployment_id": r[0], "advisory_id": r[1],
                             "from": decode_day(r[2]), "until": decode_day(r[3])} for r in
                            self.db.execute("SELECT deployment_id, advisory_id, from_day, "
                                            "until_day FROM acceptances")],
            "idempotency": [{"caller_id": r[0], "key": r[1], "path": r[2], "body": r[3],

                             "status": r[4], "response": json.loads(r[5])} for r in
                            self.db.execute("SELECT caller_id, key, path, body, status, response "
                                            "FROM idempotency ORDER BY rowid")],
        }
        return _normalize(data)

    def reset(self, data: dict) -> None:
        self._replace(data)

    def _replace(self, data: dict) -> None:
        with self.db:
            for table in TABLES:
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
            self.db.executemany("INSERT INTO releases VALUES (?, ?, ?, ?, ?)",
                                [(r["ecosystem"], r["package"], r["version"], encode_day(r["day"]),
                                  dump(r.get("requires", []))) for r in data["releases"]])
            self.db.executemany("INSERT INTO advisories VALUES (?, ?)",
                                [(r["advisory_id"], dump(r)) for r in data["advisories"]])
            self.db.executemany("INSERT INTO exposures VALUES (?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], dump(r))
                                 for r in data["exposures"]])
            self.db.executemany("INSERT INTO plans VALUES (?, ?)",
                                [(encode_day(r["day"]), dump(r)) for r in data["plans"]])
            self.db.executemany("INSERT INTO yanks VALUES (?, ?, ?, ?)",
                                [(r["ecosystem"], r["package"], r["version"], encode_day(r["day"]))
                                 for r in data.get("yanks", [])])
            self.db.executemany("INSERT INTO freezes VALUES (?, ?, ?, ?)",
                                [(r["deployment_id"], encode_day(r["from"]),
                                  encode_day(r["until"]), encode_day(r["day"]))
                                 for r in data.get("freezes", [])])
            self.db.executemany("INSERT INTO acceptances VALUES (?, ?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], encode_day(r["from"]),
                                  encode_day(r["until"])) for r in data.get("acceptances", [])])
            self.db.executemany("INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?)",
                                [(r["caller_id"], r["key"], r["path"], r["body"], r["status"],
                                  dump(r["response"])) for r in data["idempotency"]])
            self.db.execute("INSERT INTO meta VALUES ('high_day', ?)", (str(data["high_day"]),))
            self.db.execute("INSERT INTO meta VALUES ('as_of_floor', ?)",
                            (str(data.get("as_of_floor", 0)),))
            self.db.execute("INSERT INTO meta VALUES ('scan_floor', ?)",
                            (str(data.get("scan_floor", 0)),))

    def mutate(self, high_day: int, *, teams=(), deployments=(), releases=(), advisories=(),
               exposures=(), remove_exposures=(), plans=(), yanks=(), freezes=(), acceptances=(),
               callers=(), remove_callers=(), history=()) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('high_day', ?)",
                            (str(high_day),))
            self.db.executemany("INSERT OR REPLACE INTO teams VALUES (?, ?)",
                                [(r["team_id"], r["token"]) for r in teams])
            self.db.executemany("INSERT OR REPLACE INTO deployments VALUES (?, ?)",
                                [(r["deployment_id"], dump(r)) for r in deployments])
            self.db.executemany("INSERT OR REPLACE INTO releases VALUES (?, ?, ?, ?, ?)",
                                [(r["ecosystem"], r["package"], r["version"], encode_day(r["day"]),
                                  dump(r.get("requires", []))) for r in releases])
            self.db.executemany("INSERT OR REPLACE INTO advisories VALUES (?, ?)",
                                [(r["advisory_id"], dump(r)) for r in advisories])
            self.db.executemany("INSERT OR REPLACE INTO exposures VALUES (?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], dump(r))
                                 for r in exposures])
            self.db.executemany("DELETE FROM exposures WHERE deployment_id=? AND advisory_id=?",
                                list(remove_exposures))
            self.db.executemany("INSERT OR REPLACE INTO plans VALUES (?, ?)",
                                [(encode_day(r["day"]), dump(r)) for r in plans])
            self.db.executemany("INSERT OR REPLACE INTO yanks VALUES (?, ?, ?, ?)",
                                [(r["ecosystem"], r["package"], r["version"], encode_day(r["day"]))
                                 for r in yanks])
            self.db.executemany("INSERT INTO freezes VALUES (?, ?, ?, ?)",
                                [(r["deployment_id"], encode_day(r["from"]),
                                  encode_day(r["until"]), encode_day(r["day"])) for r in freezes])
            self.db.executemany("INSERT INTO acceptances VALUES (?, ?, ?, ?)",
                                [(r["deployment_id"], r["advisory_id"], encode_day(r["from"]),
                                  encode_day(r["until"])) for r in acceptances])
            self.db.executemany("DELETE FROM callers WHERE token=?",
                                [(value,) for value in remove_callers])
            self.db.executemany("INSERT OR REPLACE INTO callers VALUES (?, ?, ?, ?)",
                                [(r["token"], r["caller_id"], r["kind"], r["team_id"])
                                 for r in callers])
            self.db.executemany("INSERT OR IGNORE INTO token_history VALUES (?)",
                                [(value,) for value in history])

    def save_response(self, row: dict) -> None:
        with self.db:
            self.db.execute("INSERT INTO idempotency VALUES (?, ?, ?, ?, ?, ?)",
                            (row["caller_id"], row["key"], row["path"], row["body"],
                             row["status"], dump(row["response"])))

    def export(self) -> dict:
        return self.load()

    def import_data(self, data: dict) -> None:
        self._replace(data)


def default_path() -> str:
    return os.environ.get("EXPOSURE_DB", "/data/exposure.db")
