#!/usr/bin/env python3
"""Telegram-бот «Суды Wildberries». Нужен только Python 3.8+, без библиотек.

  bot.py serve   работает постоянно: отвечает на команды и раз в день публикует сводку
  bot.py post    опубликовать сводку в канал один раз (для планировщика cron)
  bot.py once    ответить на накопившиеся команды и выйти (для cron раз в минуту)
  bot.py show    показать ответы бота и сводку, ничего не отправляя
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "bot_state.json"
MSK = timezone(timedelta(hours=3))
FIND = "🔎 Найти дела"
KEYBOARD = {"keyboard": [[{"text": FIND}]], "resize_keyboard": True, "is_persistent": True}
PAGE = 10  # дел в одном сообщении, иначе не влезает в предел Telegram


class BotError(Exception):
    pass


def load_env():
    path = ROOT / ".env"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        k, sep, v = line.strip().partition("=")
        if sep and not k.startswith("#") and v.strip():
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def env(name):
    value = os.environ.get(name)
    if not value:
        raise BotError(f"в .env не заполнено поле {name}")
    return value


def api(method, wait=0, **params):
    """Запрос к Telegram. Токен входит в адрес, поэтому адрес никогда не попадает в ошибки."""
    req = urllib.request.Request(f"https://api.telegram.org/bot{env('BOT_TOKEN')}/{method}",
                                 json.dumps(params).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=wait + 20) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:
        try:
            why = json.load(e).get("description")
        except ValueError:
            why = ""
        raise BotError(f"Telegram ответил {e.code}: {why}") from None
    except (OSError, ValueError) as e:
        raise BotError(f"Telegram недоступен ({type(e).__name__})") from None


def get_stats():
    url = os.environ.get("STATS_URL")
    try:
        if url:
            with urllib.request.urlopen(url, timeout=20) as r:
                return json.load(r)
        return json.loads((ROOT / "data" / "stats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BotError(f"не удалось прочитать сводку ({type(e).__name__})") from None


def state(**new):
    try:
        s = json.loads(STATE.read_text())
    except (OSError, ValueError):
        s = {}
    if new:
        s.update(new)
        STATE.parent.mkdir(exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(s))
        tmp.replace(STATE)
    return s


num = lambda x: f"{x:,}".replace(",", " ")
day_ru = lambda s: ".".join(reversed(s.split("-")))


def money(x):
    if not x:
        return "неуказанную сумму"
    return f"{x / 1e6:.1f} млн ₽".replace(".", ",") if x >= 1e6 else num(round(x)) + " ₽"


def case_lines(top):
    out = []
    for c in top:
        n = html.escape(c["number"])
        if c["url"].startswith("https://kad.arbitr.ru/"):
            n = f'<a href="{html.escape(c["url"])}">{n}</a>'
        part = ", частично" if c["result"] == "частично" else ""
        out.append(f"• {n}, иск на {money(c['amount'])}{part}\n  {html.escape(c['court'])}")
    return out


def stale(s):
    day = date.fromisoformat(s["day"])
    return ["", f"Внимание: данные не обновлялись с {day_ru(s['day'])}."] if (datetime.now(MSK).date() - day).days > 1 else []


def found_text(s):
    b = s["big"]
    cases = b["list"]
    out = [f"<b>Дела, которые Wildberries проиграл, {day_ru(b['since'])} – {day_ru(s['day'])}</b>",
           f"Сумма иска больше {num(b['amount'])} ₽", ""]
    note = (["", f"Здесь дела, поданные в суд за эти три месяца. Более старые добавятся, если решение по ним вышло с {day_ru(b['tracked'])}."]
            if b["since"] < b["tracked"] else [])
    if not cases:
        return "\n".join(out + ["Таких дел не нашлось.", *note, *stale(s)])
    part, active = sum(c["result"] == "частично" for c in cases), sum(c["active"] for c in cases)
    out += [f"Нашёл дел: <b>{num(len(cases))}</b>", f"🟢 WB проиграл полностью: <b>{num(len(cases) - part)}</b>",
            f"🟡 WB проиграл частично: <b>{num(part)}</b>"]
    if active:
        out += ["", f"⏳ Из них ещё не закончены: {num(active)}. Решение по ним могут обжаловать."]
    return "\n".join(out + note + stale(s))


def list_page(s, page):
    """Страница списка и кнопки для перехода. Сначала дела с самой большой суммой иска."""
    cases = s["big"]["list"]
    last = max(0, (len(cases) - 1) // PAGE)
    page = min(page, last)
    start = page * PAGE
    out = [f"<b>WB проиграл: дела {start + 1}–{min(start + PAGE, len(cases))} из {num(len(cases))}</b>",
           "Нажмите на номер, и дело откроется в картотеке судов."] if cases else ["Таких дел не нашлось."]
    for i, c in enumerate(cases[start:start + PAGE], start + 1):
        line, court = case_lines([c])[0].split("\n")
        who = html.escape(", ".join(c["plaintiffs"])[:80])
        out += ["", f"{i}. {line[2:]}", court.strip()] + ([f"Истец: {who}"] if who else [])
        if c["active"]:
            out.append("⏳ дело ещё не закончено")
    nav = [{"text": t, "callback_data": f"list:{n}"} for t, n in (("← Назад", page - 1), ("Дальше →", page + 1)) if 0 <= n <= last]
    return "\n".join(out), {"inline_keyboard": [nav] if nav else []}


def result_lines(p):
    if not p["decided"]:
        return ["Новых результатов нет."]
    out = [f"Новых результатов: <b>{num(p['decided'])}</b>", f"🟢 выиграли у WB: <b>{num(p['against'])}</b>",
           f"🔴 выиграл WB: <b>{num(p['wb'])}</b>"]
    return out + (["", "<b>Крупнейшие победы над WB</b>", *case_lines(p["top"])] if p["top"] else [])


def new_lines(p):
    if not p["new"]:
        return ["Новых дел нет."]
    return [f"Новых дел: <b>{num(p['new'])}</b>", "", "<b>Крупнейшие новые дела</b>", *case_lines(p["top_new"])]


def total_lines(s):
    t = s["total"]
    share = f" ({round(t['against'] / t['decided'] * 100)}%)" if t["decided"] else ""
    return [f"<b>Дела за {s['months']} мес.: {num(t['cases'])}</b>", f"🟢 выиграли у WB: {num(t['against'])}{share}",
            f"🔴 выиграл WB: {num(t['wb'])}", f"⚪ ещё рассматриваются: {num(t['pending'])}"]


def day_text(s, day):
    p = s["days"].get(day)
    title = f"<b>Суды Wildberries за {day_ru(day)}</b>"
    if p is None:
        return f"{title}\n\nОтчёта нет. Есть дни с {day_ru(min(s['days']))} по {day_ru(max(s['days']))}."
    if p["decided"] is None:
        return "\n".join([title, "", *new_lines(p), "", "Кто выиграл в этот день, неизвестно: робот тогда ещё не следил за результатами."])
    return "\n".join([title, "", *result_lines(p), "", *new_lines(p)])


def post_text(s):
    if s["first_run"]:
        lines = [f"<b>Суды Wildberries, {day_ru(s['day'])}</b>", "", *total_lines(s)]
    else:
        lines = [day_text(s, s["day"]), "", *total_lines(s)]
    return "\n".join(lines + stale(s))


def send(chat, text, markup=None):
    api("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
        link_preview_options={"is_disabled": True}, **({"reply_markup": markup} if markup else {}))


def site_button(s):
    if not os.environ.get("SITE_URL"):
        return None
    title, tab = ("Все дела на сайте", "all") if s["first_run"] else ("Открыть отчёт за день", s["day"])
    return {"inline_keyboard": [[{"text": title, "url": f"{os.environ['SITE_URL']}#{tab}"}]]}


def post(force=False):
    """Публикует сводку в канал. Одну и ту же сводку дважды не отправляет."""
    s = get_stats()
    if not force and state().get("posted") == s["day"]:
        return f"сводка за {day_ru(s['day'])} уже опубликована, новых данных нет"
    send(env("CHANNEL_ID"), post_text(s), site_button(s))
    state(posted=s["day"])
    return f"опубликована сводка за {day_ru(s['day'])}"


def answer(msg):
    chat, user = msg["chat"]["id"], str(msg.get("from", {}).get("id", ""))
    private = msg["chat"].get("type") == "private"
    words = (msg.get("text") or "").split()
    cmd = words[0].split("@")[0].lower() if words else ""
    admins = os.environ.get("ADMIN_IDS", "").replace(",", " ").split()
    if cmd == "/post" and user in admins:
        send(chat, html.escape(post(force=True)))
    elif cmd == "/id":
        send(chat, "Ваш номер: " + user)
    elif cmd == "/start" or private:
        # В личной переписке на любое сообщение отвечаем поиском: команды помнить не нужно.
        if private:
            send(chat, "Ищу дела, которые Wildberries проиграл…", KEYBOARD)  # кнопка внизу экрана
        s = get_stats()
        send(chat, found_text(s), {"inline_keyboard": [[{"text": "📋 Показать список", "callback_data": "list"}]]}
             if s["big"]["list"] else None)


def press(query):
    """Кнопка под сообщением: «list» присылает список, «list:2» перелистывает его."""
    api("answerCallbackQuery", callback_query_id=query["id"])
    msg, m = query.get("message"), re.fullmatch(r"list(?::(\d{1,4}))?", query.get("data", ""))
    if not msg or not m:
        return
    text, markup = list_page(get_stats(), int(m[1] or 0))
    if m[1] is None:
        send(msg["chat"]["id"], text, markup)
    else:
        api("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"], text=text, parse_mode="HTML",
            link_preview_options={"is_disabled": True}, reply_markup=markup)


def poll(wait):
    for u in api("getUpdates", wait=wait, offset=state().get("offset", 0), timeout=wait, allowed_updates=["message", "callback_query"]):
        state(offset=u["update_id"] + 1)
        try:
            if "message" in u:
                answer(u["message"])
            elif "callback_query" in u:
                press(u["callback_query"])
        except BotError as e:
            print("Ошибка ответа:", e, flush=True)


def serve():
    # POST_HOUR=off: только ответы на команды, а сводку публикует GitHub
    hour, next_try = os.environ.get("POST_HOUR", "10"), 0
    hour = 24 if hour == "off" else int(hour)
    print("Бот запущен", flush=True)
    while True:
        try:
            if datetime.now(MSK).hour >= hour and time.time() >= next_try:
                next_try = time.time() + 600
                if state().get("posted") != get_stats()["day"]:
                    print(post(), flush=True)
            poll(50)
        except BotError as e:
            print("Ошибка:", e, flush=True)
            time.sleep(15)


def main():
    cmd = sys.argv[1] if len(sys.argv) == 2 else ""
    load_env()
    try:
        if cmd == "serve":
            serve()
        elif cmd == "post":
            print(post())
        elif cmd == "once":
            poll(0)
        elif cmd == "show":
            s = get_stats()
            print("\n\n———\n\n".join([found_text(s), list_page(s, 0)[0], post_text(s)]))
        else:
            print(__doc__)
            return 2
    except BotError as e:
        print("Ошибка:", e)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
