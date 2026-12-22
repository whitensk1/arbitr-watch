import io
import tempfile
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

import analyze
import bot
import collect
import stats
import store

INNS = {"9714053621", "7721546864"}
WB, OTHER = {"ИНН": "9714053621", "Наим": "ООО РВБ"}, {"ИНН": "123", "Наим": "ООО Ромашка"}
CFG = {"companies": [{"inn": "9714053621"}], "lookback_months": 3, "max_requests_per_run": 10}


def rec(**kw):
    return {"Номер": "А40-1/2026", "Дата": "2026-12-01", "Тип": "Г", "Ист": [OTHER], "Ответ": [WB],
            "ПрАктив": False, "Победитель": "Истец", "ИсходТекст": "Иск удовлетворен", **kw}


def answer(records, pages=1):
    return {"data": {"СтрВсего": pages, "ЗапВсего": len(records), "Записи": records}}


class Result(unittest.TestCase):
    def check(self, want, **kw):
        self.assertEqual(collect.normalize(rec(**kw), INNS)["result"], want)

    def test_results(self):
        self.check("проиграл")
        self.check("выиграл", Победитель="Ответчик")
        self.check("выиграл", Ист=[WB], Ответ=[OTHER])
        self.check("частично", ИсходТекст="Иск удовлетворен частично")
        self.check("рассматривается", Победитель="Не определен", ПрАктив=True)
        self.check("без победителя", Победитель="Не определен")
        self.check("вне подсчёта", Ответ=[OTHER])
        self.check("вне подсчёта", Ист=[WB])
        self.check("вне подсчёта", Тип="Б")

    def test_party_without_inn(self):
        for name, want in [('ООО "РВБ"', True), ("ООО «Вайлдберриз»", True), ("ООО РВБ-Строй", False), ("ООО Сервб", False)]:
            self.assertEqual(collect.is_wb({"ИНН": "", "Наим": name}, INNS), want, name)
        self.assertFalse(collect.is_wb({"ИНН": "555", "Наим": "ООО Вайлдберриз"}, INNS))


class Collect(unittest.TestCase):
    def setUp(self):
        self.db = store.connect(":memory:")

    def run_with(self, fetch, day=date(2026, 12, 11), **cfg):
        return collect.collect(self.db, "k", {**CFG, **cfg}, today=day, fetch=fetch)

    def test_pages_and_changes(self):
        calls = []

        def first(key, **p):
            calls.append((p["date_from"], p["page"]))
            if p["date_from"] != "2026-12-01":
                return answer([])
            return answer([rec(Номер=f"А40-{p['page']}/2026", Победитель="Не определен", ИсходТекст="", ПрАктив=True)], 2)
        self.assertIsNone(self.run_with(first)["error"])
        self.assertEqual(calls[:3], [("2026-12-01", 1), ("2026-12-01", 2), ("2026-11-01", 1)])
        self.db.execute("DELETE FROM events")
        self.run_with(lambda key, **p: answer([rec()] if p["date_from"] == "2026-12-01" else []), date(2026, 12, 12))
        ev = self.db.execute("SELECT old,new FROM events WHERE kind='result'").fetchall()
        self.assertEqual([tuple(e) for e in ev], [("рассматривается", "проиграл")])

    def test_limit_resumes_with_unscanned_month(self):
        s = self.run_with(lambda key, **p: answer([]), max_requests_per_run=2)
        self.assertEqual((s["chunks_done"], s["requests"]), (2, 2))
        self.assertIn("лимит", s["error"])
        order = [c[2] for c in collect.plan(self.db, CFG["companies"], date(2026, 12, 11), 4)]
        self.assertEqual(order, ["2026-12", "2026-11", "2026-10", "2026-09"])

    def test_error_hides_key(self):
        err = urllib.error.HTTPError("https://x/?key=SECRET", 403, "no", {}, io.BytesIO())
        with mock.patch("urllib.request.urlopen", side_effect=err), self.assertRaises(collect.ApiError) as e:
            collect.fetch("SECRET", inn="1")
        self.assertNotIn("SECRET", str(e.exception))


class Summary(unittest.TestCase):
    def test_partial_depends_on_role(self):
        self.assertTrue(stats.against("частично", "ответчик"))
        self.assertFalse(stats.against("частично", "истец"))

    def test_daily_numbers(self):
        db = store.connect(":memory:")
        pend = dict(Победитель="Не определен", ИсходТекст="", ПрАктив=True)
        first = [rec(Номер="А40-1/2026", **pend), rec(Номер="А40-2/2026", **pend)]
        second = [rec(Номер="А40-1/2026", СуммИск=5), rec(Номер="А40-2/2026", Победитель="Ответчик"),
                  rec(Номер="А40-3/2026", **pend)]
        for day, recs in ((11, first), (12, second)):
            collect.collect(db, "k", CFG, today=date(2026, 12, day),
                            fetch=lambda key, r=recs, **p: answer(r if p["date_from"] == "2026-12-01" else []))
            s = stats.build(db, CFG)
            if day == 11:
                self.assertTrue(s["first_run"])
                self.assertEqual(s["days"]["2026-12-11"]["new"], 0)
                self.assertEqual(s["days"]["2026-12-01"]["new"], 2)
                self.assertIsNone(s["days"]["2026-12-01"]["decided"])
        t = s["days"]["2026-12-12"]
        self.assertEqual((s["first_run"], t["new"], t["decided"], t["against"], t["wb"]), (False, 1, 2, 1, 1))
        self.assertEqual([c["number"] for c in t["top"]], ["А40-1/2026"])
        w = s["wins"]
        self.assertEqual((w["since"], w["tracked"], w["count"]), ("2026-12-06", "2026-12-12", 1))
        self.assertEqual([(c["number"], c["day"]) for c in w["list"]], [("А40-1/2026", "2026-12-12")])

    def test_big_cases(self):
        db = store.connect(":memory:")
        pend = dict(Победитель="Не определен", ИсходТекст="", ПрАктив=True)
        big = lambda n, **kw: rec(Номер=f"А40-{n}/2026", СуммИск=2e6, **kw)
        first = [big(1), big(2, Дата="2026-05-01", **pend), big(3, Дата="2026-05-01"), big(4, Победитель="Ответчик"),
                 rec(Номер="А40-5/2026", СуммИск=1250000), big(6, ИсходТекст="Иск удовлетворен частично")]
        for day, recs in ((11, first), (12, [big(2, Дата="2026-05-01")])):
            collect.collect(db, "k", {**CFG, "lookback_months": 1}, today=date(2026, 12, day),
                            fetch=lambda key, r=recs, **p: answer(r))
        b = stats.build(db, CFG)["big"]
        self.assertEqual(b["since"], "2026-09-12")
        # 2: старое дело, решение увидели 12.12. 3: решено до первого сбора, когда именно, неизвестно.
        self.assertEqual([c["number"] for c in b["list"]], ["А40-1/2026", "А40-2/2026", "А40-6/2026"])
        self.assertEqual(stats.months_back("2026-05-31", 3), "2026-02-28")
        self.assertEqual(stats.months_back("2026-02-10", 3), "2025-11-10")


class Bot(unittest.TestCase):
    STATS = {"day": "2026-12-12", "first_run": False, "months": 12,
             "days": {"2026-12-12": {"new": 0, "decided": 1, "against": 1, "wb": 0, "top_new": [], "top": [
                 {"number": "А40-1/2026", "url": "https://kad.arbitr.ru/Card/1", "amount": 1500000, "court": "АС <Москвы>", "result": "проиграл"}]}},
             "big": {"since": "2026-09-12", "months": 3, "amount": 1250000, "tracked": "2026-12-12", "list": [
                 {"number": f"А40-{n}/2026", "url": f"https://kad.arbitr.ru/Card/{n}", "amount": 5e6, "court": "АС <Москвы>",
                  "result": "частично" if n == 1 else "проиграл", "active": n == 2, "plaintiffs": ["ООО \"А&Б\""]} for n in range(1, 24)]},
             "total": {"cases": 10, "decided": 4, "against": 3, "wb": 1, "pending": 5}}

    def setUp(self):
        self.sent = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(bot, "STATE", Path(tmp.name) / "s.json"),
                  mock.patch.object(bot, "get_stats", lambda: self.STATS),
                  mock.patch.object(bot, "api", lambda m, **k: self.sent.append(k)),
                  mock.patch.dict("os.environ", {"CHANNEL_ID": "@c", "ADMIN_IDS": "7", "SITE_URL": "https://s/"})):
            p.start()
            self.addCleanup(p.stop)

    def test_posts_same_day_once(self):
        bot.post()
        self.assertIn("уже опубликована", bot.post())
        self.assertEqual([m["chat_id"] for m in self.sent], ["@c"])
        self.assertIn("АС &lt;Москвы&gt;", self.sent[0]["text"])
        self.assertIn("(75%)", self.sent[0]["text"])

    def test_start_then_list(self):
        for text in ("/start", bot.FIND, "привет"):
            self.sent.clear()
            bot.answer({"chat": {"id": 5, "type": "private"}, "from": {"id": 8}, "text": text})
            self.assertIn("keyboard", self.sent[0]["reply_markup"])
            self.assertIn("Нашёл дел: <b>23</b>", self.sent[1]["text"])
            self.assertIn("частично: <b>1</b>", self.sent[1]["text"])
        data = self.sent[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        msg = {"chat": {"id": 5}, "message_id": 9}
        bot.press({"id": "q", "data": data, "message": msg})
        page = self.sent[-1]
        self.assertNotIn("message_id", page)
        self.assertIn("дела 1–10 из 23", page["text"])
        self.assertIn('1. <a href="https://kad.arbitr.ru/Card/1">А40-1/2026</a>', page["text"])
        nav = lambda: [b["callback_data"] for row in self.sent[-1]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(nav(), ["list:1"])
        bot.press({"id": "q", "data": "list:1", "message": msg})
        self.assertEqual((nav(), self.sent[-1]["message_id"]), (["list:0", "list:2"], 9))
        bot.press({"id": "q", "data": "list:99", "message": msg})
        self.assertIn("дела 21–23 из 23", self.sent[-1]["text"])
        self.assertEqual(nav(), ["list:1"])
        self.sent.clear()
        bot.press({"id": "q", "data": "чужое", "message": msg})
        self.assertEqual(len(self.sent), 1)

    def test_group_answers_only_to_start(self):
        bot.answer({"chat": {"id": -5, "type": "group"}, "from": {"id": 8}, "text": "привет"})
        self.assertEqual(self.sent, [])
        bot.answer({"chat": {"id": -5, "type": "group"}, "from": {"id": 8}, "text": "/start@wb_bot"})
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn("keyboard", self.sent[0]["reply_markup"])

    def test_only_admin_can_post(self):
        bot.answer({"chat": {"id": 5}, "from": {"id": 8}, "text": "/post"})
        self.assertEqual(self.sent, [])
        bot.answer({"chat": {"id": 5}, "from": {"id": 7}, "text": "/post@wb_bot"})
        self.assertEqual([m["chat_id"] for m in self.sent], ["@c", 5])

    def test_failed_post_is_retried(self):
        def fail(*a, **k):
            raise bot.BotError("нет связи")
        with mock.patch.object(bot, "api", fail), self.assertRaises(bot.BotError):
            bot.post()
        self.assertNotIn("posted", bot.state())


class Numbers(unittest.TestCase):
    def test_analyses_travel_by_file(self):
        with tempfile.TemporaryDirectory() as d:
            a, b, f = store.connect(":memory:"), store.connect(":memory:"), Path(d) / "a.json"
            a.execute("INSERT INTO analyses VALUES ('x.pdf','А40-1/2026','2026-12-11','{}')")
            analyze.sync(a, f)
            analyze.sync(b, f)
            self.assertEqual(b.execute("SELECT number FROM analyses").fetchone()[0], "А40-1/2026")

    def test_nothing_to_analyze_needs_no_library(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("sys.modules", {"anthropic": None}):
            s = analyze.analyze(store.connect(":memory:"), Path(d), {"max_analyses_per_run": 10})
        self.assertEqual((s["ok"], s["errors"]), (0, []))

    def test_case_numbers(self):
        self.assertEqual(analyze.case_from_filename("A40-278544-2019_20191211_Reshenija.pdf"), "А40-278544/2019")
        self.assertIsNone(analyze.case_from_filename("решение.pdf"))
        self.assertEqual(analyze.normalize_number("дело № A41-5/26"), "А41-5/2026")


if __name__ == "__main__":
    unittest.main()
