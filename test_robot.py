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
                self.assertIn("начнёт заполняться с 12.12.2026", bot.wins_text(s))
        t = s["days"]["2026-12-12"]
        self.assertEqual((s["first_run"], t["new"], t["decided"], t["against"], t["wb"]), (False, 1, 2, 1, 1))
        self.assertEqual([c["number"] for c in t["top"]], ["А40-1/2026"])
        w = s["wins"]
        self.assertEqual((w["since"], w["tracked"], w["count"]), ("2026-12-06", "2026-12-12", 1))
        self.assertEqual([(c["number"], c["day"]) for c in w["list"]], [("А40-1/2026", "2026-12-12")])
        text = bot.wins_text(s)
        self.assertIn("А40-1/2026", text)
        self.assertNotIn("А40-2/2026", text)


class Bot(unittest.TestCase):
    STATS = {"day": "2026-12-12", "first_run": False, "months": 12,
             "days": {"2026-12-12": {"new": 0, "decided": 1, "against": 1, "wb": 0, "top_new": [], "top": [
                 {"number": "А40-1/2026", "url": "https://kad.arbitr.ru/Card/1", "amount": 1500000, "court": "АС <Москвы>", "result": "проиграл"}]}},
             "wins": {"since": "2026-12-06", "tracked": "2026-12-12", "count": 0, "list": []},
             "week": {"new": 0, "decided": 0, "against": 0, "wb": 0, "top": [], "top_new": []},
             "total": {"cases": 10, "decided": 4, "against": 3, "wb": 1, "pending": 5, "top": []}}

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

    def test_day_command(self):
        for text, want in [("/day", "2026-12-12"), ("/day 12.12", "2026-12-12"), ("/day 13.12", "2025-12-13"),
                           ("/day 10.12.2026", "2026-12-10"), ("/day завтра", None), ("/day 31.02", None)]:
            arg = text.split()[1] if " " in text else ""
            self.assertEqual(bot.parse_day(arg, self.STATS), want, text)
        bot.answer({"chat": {"id": 5}, "from": {"id": 8}, "text": "/day 12.12"})
        self.assertIn("за 12.12.2026", self.sent[0]["text"])
        self.assertTrue(self.sent[0]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("#2026-12-12"))
        bot.answer({"chat": {"id": 5}, "from": {"id": 8}, "text": "/day 01.01.2020"})
        self.assertIn("Отчёта нет", self.sent[1]["text"])

    def test_wins_button(self):
        bot.answer({"chat": {"id": 5, "type": "private"}, "from": {"id": 8}, "text": "/start"})
        button = self.sent[0]["reply_markup"]["keyboard"][0][0]["text"]
        bot.answer({"chat": {"id": -5, "type": "group"}, "from": {"id": 8}, "text": "/start"})
        self.assertNotIn("keyboard", self.sent[1]["reply_markup"])
        for text in (button, "/wins"):
            bot.answer({"chat": {"id": 5}, "from": {"id": 8}, "text": text})
            self.assertIn("Новых побед пока нет", self.sent[-1]["text"])
            self.assertTrue(self.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("#wins"))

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

    def test_case_numbers(self):
        self.assertEqual(analyze.case_from_filename("A40-278544-2019_20191211_Reshenija.pdf"), "А40-278544/2019")
        self.assertIsNone(analyze.case_from_filename("решение.pdf"))
        self.assertEqual(analyze.normalize_number("дело № A41-5/26"), "А41-5/2026")


if __name__ == "__main__":
    unittest.main()
