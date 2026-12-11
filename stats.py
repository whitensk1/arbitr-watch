"""Короткая сводка stats.json: её читает Telegram-бот."""
import calendar
import json
from datetime import date, timedelta

DECIDED = ("проиграл", "частично", "выиграл")
# Что ищет бот по «Старту». Дела поменьше часто идут в упрощённом порядке, материалов по ним не посмотреть.
BIG_MONTHS, BIG_AMOUNT = 3, 1_250_000


def against(result, role):
    """Удачное дело против WB. Если WB сам истец, частичное взыскание это его успех, а не противника."""
    return result == "проиграл" or (result == "частично" and role == "ответчик")


def brief(c):
    return {k: c[k] for k in ("number", "url", "amount", "court", "result")}


def top(cases, n=3):
    return [brief(c) for c in sorted(cases, key=lambda c: -(c["amount"] or 0))[:n]]


def baseline(db):
    """День первого сбора. До него известны только даты подачи, изменения робот ещё не записывал."""
    return db.execute("SELECT MIN(first_seen) FROM cases").fetchone()[0]


def period(db, since, until):
    rows = db.execute("SELECT e.kind, e.new, c.* FROM events e JOIN cases c ON c.number=e.number "
                      "WHERE e.day BETWEEN ? AND ? ORDER BY e.id", (since, until)).fetchall()
    # Дело считаем один раз, по последнему изменению результата за период.
    last = {r["number"]: r for r in rows if r["kind"] in ("new", "result") and r["new"] in DECIDED}
    fresh = {r["number"]: r for r in rows if r["kind"] == "new"}
    won = [r for r in last.values() if against(r["new"], r["role"])]
    return {"new": len(fresh), "decided": len(last), "against": len(won), "wb": len(last) - len(won),
            "top": top(won), "top_new": top(fresh.values())}


def wins(db, first, until, limit=20):
    """Победы над WB за 7 дней: дела, где робот впервые увидел такой результат."""
    since = (date.fromisoformat(until) - timedelta(days=6)).isoformat()
    last = {r["number"]: r for r in db.execute(
        "SELECT e.day, e.kind, e.new, c.* FROM events e JOIN cases c ON c.number=e.number "
        "WHERE e.day BETWEEN ? AND ? AND e.day>? AND e.kind IN ('new','result') ORDER BY e.id", (since, until, first))}
    won = sorted((r for r in last.values() if against(r["new"], r["role"])),
                 key=lambda r: (r["day"], r["amount"] or 0), reverse=True)
    return {"since": since, "tracked": (date.fromisoformat(first) + timedelta(days=1)).isoformat(), "count": len(won),
            "list": [{**brief(r), "result": r["new"], "day": r["day"], "plaintiffs": json.loads(r["plaintiffs"])[:2]}
                     for r in won[:limit]]}


def months_back(day, n):
    d = date.fromisoformat(day)
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()


def big(db, first, until):
    """Крупные дела, которые WB проиграл: поданы за три месяца или за это время робот увидел решение.

    Дат решений Чекко не даёт, поэтому старые дела с решением до первого сбора сюда не попадают.
    """
    since = months_back(until, BIG_MONTHS)
    rows = db.execute("SELECT * FROM cases WHERE amount>? AND (date>=? OR number IN "
                      "(SELECT number FROM events WHERE kind='result' AND day>=? AND day>?)) "
                      "ORDER BY amount DESC, number", (BIG_AMOUNT, since, since, first))
    return {"since": since, "months": BIG_MONTHS, "amount": BIG_AMOUNT,
            "tracked": (date.fromisoformat(first) + timedelta(days=1)).isoformat(),
            "list": [{**brief(r), "active": bool(r["active"]), "plaintiffs": json.loads(r["plaintiffs"])[:2]}
                     for r in rows if against(r["result"], r["role"])]}


def days(db, first, last, count=60):
    """Отчёт за каждый из последних дней: {'2026-12-10': {...}}."""
    out, d = {}, date.fromisoformat(last)
    for _ in range(count):
        key = d.isoformat()
        if key > first:
            out[key] = period(db, key, key)
        else:
            rows = db.execute("SELECT * FROM cases WHERE date=? AND first_seen=?", (key, first)).fetchall()
            out[key] = {"new": len(rows), "decided": None, "against": 0, "wb": 0, "top": [], "top_new": top(rows)}
        d -= timedelta(days=1)
    return out


def build(db, cfg):
    day = db.execute("SELECT MAX(scanned) FROM scans").fetchone()[0]
    if not day:
        return None
    first = baseline(db) or day
    cases = db.execute("SELECT * FROM cases").fetchall()
    won = [c for c in cases if against(c["result"], c["role"])]
    decided = sum(c["result"] in DECIDED for c in cases)
    return {
        "day": day, "first_run": first == day, "months": cfg["lookback_months"],
        "days": days(db, first, day), "wins": wins(db, first, day),
        "big": big(db, first, day),
        "total": {"cases": len(cases), "decided": decided, "against": len(won), "wb": decided - len(won),
                  "pending": sum(c["result"] == "рассматривается" for c in cases)}}
