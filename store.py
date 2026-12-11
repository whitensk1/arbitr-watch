"""База дел (SQLite) и журнал изменений."""
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  number TEXT PRIMARY KEY, url TEXT, date TEXT, type TEXT, court TEXT,
  plaintiffs TEXT, defendants TEXT, amount REAL, active INTEGER, next_date TEXT,
  outcome_code TEXT, outcome_text TEXT, winner TEXT, confidence TEXT,
  role TEXT, result TEXT, first_seen TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, day TEXT, number TEXT, kind TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS scans (
  inn TEXT, month TEXT, scanned TEXT, total INTEGER, PRIMARY KEY (inn, month));
CREATE TABLE IF NOT EXISTS analyses (
  file TEXT PRIMARY KEY, number TEXT, created TEXT, data TEXT);
"""
TRACKED = ("result", "outcome_text", "active", "next_date")


def connect(path):
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def save_case(db, case, day, announce_new=True):
    """Сохраняет дело и пишет в журнал, что в нём изменилось."""
    row = {**case, "plaintiffs": json.dumps(case["plaintiffs"], ensure_ascii=False),
           "defendants": json.dumps(case["defendants"], ensure_ascii=False)}
    old = db.execute("SELECT * FROM cases WHERE number=?", (case["number"],)).fetchone()
    if old is None:
        row.update(first_seen=day, updated=day)
        db.execute(f"INSERT INTO cases ({','.join(row)}) VALUES ({','.join(':' + k for k in row)})", row)
        if announce_new:
            log(db, day, case["number"], "new", None, case["result"])
        return
    changed = [k for k in TRACKED if old[k] != row[k]]
    for k in changed:
        log(db, day, case["number"], k, old[k], row[k])
    row["updated"] = day if changed else old["updated"]
    db.execute(f"UPDATE cases SET {','.join(f'{k}=:{k}' for k in row)} WHERE number=:number", row)


def log(db, day, number, kind, old, new):
    db.execute("INSERT INTO events (day, number, kind, old, new) VALUES (?,?,?,?,?)",
               (day, number, kind, None if old is None else str(old), None if new is None else str(new)))
