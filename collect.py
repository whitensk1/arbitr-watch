"""Сбор дел Wildberries через API Чекко (данные Картотеки арбитражных дел)."""
import calendar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from store import save_case

API = "https://api.checko.ru/v2/legal-cases"
PAGE = 100


class ApiError(Exception):
    pass


def fetch(key, **params):
    """Один запрос к API. Ключ никогда не попадает в тексты ошибок."""
    url = API + "?" + urllib.parse.urlencode({"key": key, **params})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                body = json.load(r)
            break
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 2:
                try:
                    why = str(json.load(e)["meta"]["message"]).replace(key, "***")
                except (ValueError, KeyError, TypeError, OSError):
                    why = "без пояснения"
                raise ApiError(f"API Чекко ответил HTTP {e.code}: {why}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            if attempt == 2:
                raise ApiError(f"API Чекко недоступен: {type(e).__name__}") from None
        time.sleep(3 * (attempt + 1))
    meta = body.get("meta") or {}
    if meta.get("status") != "ok":
        raise ApiError("API Чекко: " + str(meta.get("message") or "неизвестная ошибка"))
    return body


def months(today, count):
    """Последние count месяцев, от нового к старому: ('2026-12', первый день, последний день)."""
    y, m = today.year, today.month
    for _ in range(count):
        yield f"{y}-{m:02d}", date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)


def is_wb(party, inns):
    inn = str(party.get("ИНН") or "")
    if inn:
        return inn in inns
    # В КАД ИНН стороны бывает не указан, тогда сверяем название.
    name = re.sub(r"[\"'«»]", "", str(party.get("Наим") or "")).strip().lower()
    return "вайлдберриз" in name or "wildberries" in name or bool(
        re.fullmatch(r"(ооо|общество с ограниченной ответственностью)\s+рвб", name))


def normalize(rec, inns):
    """Запись API -> дело с ролью и результатом с точки зрения Wildberries."""
    pl, df = rec.get("Ист") or [], rec.get("Ответ") or []
    in_pl, in_df = any(is_wb(p, inns) for p in pl), any(is_wb(p, inns) for p in df)
    role = ("внутригрупповой" if in_pl and in_df else
            "истец" if in_pl else "ответчик" if in_df else "иное лицо")
    winner = rec.get("Победитель") or "Не определен"
    text = rec.get("ИсходТекст") or ""
    active = bool(rec.get("ПрАктив"))
    kind = {"А": "административное", "Г": "гражданское", "Б": "банкротное"}.get(rec.get("Тип"), rec.get("Тип") or "")
    if role not in ("истец", "ответчик") or kind == "банкротное":
        result = "вне подсчёта"
    elif "частичн" in text.lower():
        result = "частично"
    elif winner in ("Истец", "Ответчик"):
        result = "выиграл" if winner.lower() == role else "проиграл"
    else:
        result = "рассматривается" if active else "без победителя"
    names = lambda side: [str(p.get("Наим") or "—") for p in side]
    return {
        "number": rec["Номер"], "url": rec.get("СтрКАД") or "", "date": rec.get("Дата") or "",
        "type": kind, "court": rec.get("Суд") or "", "plaintiffs": names(pl), "defendants": names(df),
        "amount": rec.get("СуммИск"), "active": int(active), "next_date": rec.get("ДатаСлед") or None,
        "outcome_code": rec.get("ИсходКод") or "", "outcome_text": text, "winner": winner,
        "confidence": rec.get("ИсходДост") or "Не определена", "role": role, "result": result,
    }


def plan(db, companies, today, lookback):
    """Свежие два месяца проверяем каждый день, остальные по очереди: давно не виденные первыми."""
    scanned = {(r["inn"], r["month"]): r["scanned"] for r in db.execute("SELECT * FROM scans")}
    chunks = [(i, c["inn"], *m) for c in companies for i, m in enumerate(months(today, lookback))]
    return sorted(chunks, key=lambda c: (c[0] >= 2, "" if c[0] < 2 else scanned.get((c[1], c[2]), ""), c[0]))


def collect(db, key, cfg, today=None, fetch=fetch):
    today = today or date.today()
    day, inns = today.isoformat(), {c["inn"] for c in cfg["companies"]}
    chunks = plan(db, cfg["companies"], today, cfg["lookback_months"])
    recent = (today - timedelta(days=14)).isoformat()
    used = done = 0
    error = None
    try:
        for _, inn, month, start, end in chunks:
            seen_before = db.execute("SELECT 1 FROM scans WHERE inn=? AND month=?", (inn, month)).fetchone()
            known = db.execute("SELECT 1 FROM scans WHERE inn=? AND scanned<?", (inn, day)).fetchone()
            page = pages = 1
            total = 0
            while page <= pages:
                if used >= cfg["max_requests_per_run"]:
                    raise ApiError(f"исчерпан лимит на запуск ({used} запросов)")
                used += 1
                data = fetch(key, inn=inn, date_from=start.isoformat(), date_to=end.isoformat(),
                             limit=PAGE, page=page, sort="-date").get("data") or {}
                pages, total = data.get("СтрВсего") or 0, data.get("ЗапВсего") or 0
                for rec in data.get("Записи") or []:
                    case = normalize(rec, inns)
                    save_case(db, case, day, announce_new=bool(seen_before or (known and case["date"] >= recent)))
                db.commit()
                page += 1
            db.execute("INSERT OR REPLACE INTO scans VALUES (?,?,?,?)", (inn, month, day, total))
            db.commit()
            done += 1
    except ApiError as e:
        error = str(e)
    return {"requests": used, "chunks_done": done, "chunks_total": len(chunks), "error": error}
