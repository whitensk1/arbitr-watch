"""Короткая сводка stats.json: её читает Telegram-бот."""
from datetime import date, timedelta

DECIDED = ("проиграл", "частично", "выиграл")


def against(result, role):
    """Удачное дело против WB. Если WB сам истец, частичное взыскание это его успех, а не противника."""
    return result == "проиграл" or (result == "частично" and role == "ответчик")


def brief(c):
    return {k: c[k] for k in ("number", "url", "amount", "court", "result")}


def period(db, since, until):
    rows = db.execute("SELECT e.kind, e.new, c.* FROM events e JOIN cases c ON c.number=e.number "
                      "WHERE e.day BETWEEN ? AND ? ORDER BY e.id", (since, until)).fetchall()
    # Дело считаем один раз, по последнему изменению результата за период.
    last = {r["number"]: r for r in rows if r["kind"] in ("new", "result") and r["new"] in DECIDED}
    won = [r for r in last.values() if against(r["new"], r["role"])]
    return {"new": len({r["number"] for r in rows if r["kind"] == "new"}), "decided": len(last),
            "against": len(won), "wb": sum(r["new"] == "выиграл" for r in last.values()),
            "top": [brief(r) for r in sorted(won, key=lambda r: -(r["amount"] or 0))[:3]]}


def build(db, cfg):
    day = db.execute("SELECT MAX(scanned) FROM scans").fetchone()[0]
    if not day:
        return None
    first = db.execute("SELECT MIN(first_seen) FROM cases").fetchone()[0]
    cases = db.execute("SELECT * FROM cases").fetchall()
    won = [c for c in cases if against(c["result"], c["role"])]
    since = (date.fromisoformat(day) - timedelta(days=6)).isoformat()
    return {
        "day": day, "first_run": first == day, "months": cfg["lookback_months"],
        "today": period(db, day, day), "week": period(db, since, day),
        "total": {"cases": len(cases), "decided": sum(c["result"] in DECIDED for c in cases),
                  "against": len(won), "wb": sum(c["result"] == "выиграл" for c in cases),
                  "pending": sum(c["result"] == "рассматривается" for c in cases),
                  "top": [brief(c) for c in sorted(won, key=lambda c: -(c["amount"] or 0))[:10]]}}
