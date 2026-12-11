"""Сборка отчёта: один HTML-файл, открывается без интернета и сервера."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from stats import baseline

TEMPLATE = Path(__file__).with_name("report_template.html")


def build(db, out, cfg, demo=False, today=None):
    today = today or date.today()
    analyses = {}
    for r in db.execute("SELECT * FROM analyses ORDER BY created, file"):
        analyses.setdefault(r["number"], []).append({"file": r["file"], **json.loads(r["data"])})
    cases = []
    for r in db.execute("SELECT * FROM cases ORDER BY date DESC, number"):
        c = dict(r)
        c["plaintiffs"], c["defendants"] = json.loads(c["plaintiffs"]), json.loads(c["defendants"])
        c["analyses"] = analyses.pop(c["number"], [])
        cases.append(c)
    since = (today - timedelta(days=180)).isoformat()
    events = [dict(r) for r in db.execute(
        "SELECT day, number, kind, new FROM events WHERE day>=? AND kind IN ('new','result') ORDER BY id", (since,))]
    scanned = db.execute("SELECT COUNT(*) n, MAX(scanned) last FROM scans").fetchone()
    data = {
        "cases": cases, "events": events, "demo": demo, "today": today.isoformat(),
        "baseline": baseline(db), "scanned": scanned["last"],
        "built": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "orphans": [{"number": n, "analyses": a} for n, a in analyses.items()],
        "coverage": {"done": scanned["n"], "total": len(cfg["companies"]) * cfg["lookback_months"], "months": cfg["lookback_months"]},
    }
    # "<" экранируем, чтобы текст из данных не мог закрыть тег script
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    Path(out).write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", payload), encoding="utf-8")
    return len(cases)
