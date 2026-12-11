"""Вымышленные дела для показа интерфейса. С реальными делами ничего общего."""
import json
import random
from datetime import timedelta

from collect import normalize
from store import save_case


def fill(db, today, cfg):
    rnd, wb = random.Random(7), {"ИНН": cfg["companies"][0]["inn"], "Наим": "ООО «РВБ»"}
    inns = {c["inn"] for c in cfg["companies"]}
    outcomes = [("Истец", "Иск удовлетворён"), ("Истец", "Иск удовлетворён частично"), ("Ответчик", "В иске отказано"),
                ("Не определен", ""), ("Не определен", "Производство прекращено")]
    for i in range(1, 61):
        win, text = rnd.choice(outcomes)
        other, wb_claims = {"ИНН": "", "Наим": f"Вымышленный продавец №{i}"}, rnd.random() < .2
        day = today - timedelta(days=rnd.randint(0, 300))
        case = normalize({
            "Номер": f"ДЕМО-{i:03d}", "СтрКАД": "", "Дата": day.isoformat(), "Тип": "Г",
            "ПрАктив": not text or rnd.random() < .3, "Суд": rnd.choice(["Демо-суд №1", "Демо-суд №2"]),
            "Ист": [wb if wb_claims else other], "Ответ": [other if wb_claims else wb],
            "СуммИск": rnd.randint(50, 9000) * 1000, "ИсходТекст": text, "Победитель": win,
            "ИсходДост": rnd.choice(["Высокая", "Средняя", "Низкая"])}, inns)
        save_case(db, case, today.isoformat(), announce_new=i < 6)
    number = db.execute("SELECT number FROM cases WHERE result='проиграл' LIMIT 1").fetchone()[0]
    db.execute("INSERT INTO analyses VALUES (?,?,?,?)", ("demo.pdf", number, today.isoformat(), json.dumps({
        "wb_result": "проиграл", "is_final": False, "category": "удержание штрафа",
        "dispute": "Вымышленный пример: продавец оспорил удержанный штраф.", "claimed": "Вернуть удержанную сумму",
        "awarded": "Требование удовлетворено", "why": "Вымышленный пример: площадка не доказала нарушение.",
        "winning_arguments": ["Акт приёмки без замечаний"], "failed_arguments": [], "laws": [],
        "representatives": "", "quote": "", "takeaway": "Сохранять акты приёмки по каждой поставке."}, ensure_ascii=False)))
