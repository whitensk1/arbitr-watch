#!/usr/bin/env python3
"""Telegram-бот «Суды Wildberries». Нужен только Python 3.8+, без библиотек.

  bot.py serve   работает постоянно: отвечает на команды и раз в день публикует сводку
  bot.py post    опубликовать сводку в канал один раз (для планировщика cron)
  bot.py once    ответить на накопившиеся команды и выйти (для cron раз в минуту)
  bot.py show    показать текст сводки, ничего не отправляя
"""
import html
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "data" / "bot_state.json"
MSK = timezone(timedelta(hours=3))
HELP = ("Статистика арбитражных дел Wildberries.\n\n/stats – сводка за день и за всё время\n"
        "/week – за 7 дней\n/top – крупнейшие удачные дела против WB\n/id – ваш номер в Telegram")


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
    if x is None:
        return "сумма не указана"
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


def period_lines(p):
    out = [f"Новых дел: <b>{num(p['new'])}</b>", f"Новых результатов: <b>{num(p['decided'])}</b>"]
    if p["decided"]:
        out += [f"  удачных против WB: <b>{num(p['against'])}</b>", f"  выиграл WB: <b>{num(p['wb'])}</b>"]
    if p["top"]:
        out += ["", "<b>Крупнейшие удачные:</b>", *case_lines(p["top"])]
    return out


def total_lines(s):
    t = s["total"]
    share = f" ({round(t['against'] / t['decided'] * 100)}%)" if t["decided"] else ""
    return [f"<b>Дела за {s['months']} мес.: {num(t['cases'])}</b>", f"С результатом: {num(t['decided'])}",
            f"  удачных против WB: {num(t['against'])}{share}", f"  выиграл WB: {num(t['wb'])}",
            f"Рассматриваются: {num(t['pending'])}"]


def text_for(s, kind="stats"):
    day = day_ru(s["day"])
    if kind == "top":
        lines = ["<b>Крупнейшие удачные дела против WB</b>", "", *case_lines(s["total"]["top"])]
    elif kind == "week":
        lines = [f"<b>Суды Wildberries за 7 дней, по {day}</b>", "", *(
            ["Робот только начал следить за изменениями, цифры появятся завтра."] if s["first_run"] else period_lines(s["week"]))]
    elif s["first_run"]:
        lines = [f"<b>Суды Wildberries, {day}</b>", "", *total_lines(s)]
    else:
        lines = [f"<b>Суды Wildberries, {day}</b>", "", *period_lines(s["today"]), "", *total_lines(s)]
    if (datetime.now(MSK).date() - date.fromisoformat(s["day"])).days > 1:
        lines += ["", f"Внимание: данные не обновлялись с {day}."]
    return "\n".join(lines)


def send(chat, text):
    extra = {}
    if os.environ.get("SITE_URL"):
        extra["reply_markup"] = {"inline_keyboard": [[{"text": "Все дела на сайте", "url": os.environ["SITE_URL"]}]]}
    api("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
        link_preview_options={"is_disabled": True}, **extra)


def post(force=False):
    """Публикует сводку в канал. Одну и ту же сводку дважды не отправляет."""
    s = get_stats()
    if not force and state().get("posted") == s["day"]:
        return f"сводка за {day_ru(s['day'])} уже опубликована, новых данных нет"
    send(env("CHANNEL_ID"), text_for(s))
    state(posted=s["day"])
    return f"опубликована сводка за {day_ru(s['day'])}"


def answer(msg):
    chat, user = msg["chat"]["id"], str(msg.get("from", {}).get("id", ""))
    words = (msg.get("text") or "").split()
    cmd = words[0].split("@")[0].lower() if words else ""
    admins = os.environ.get("ADMIN_IDS", "").replace(",", " ").split()
    if cmd in ("/stats", "/week", "/top"):
        send(chat, text_for(get_stats(), cmd[1:]))
    elif cmd == "/post" and user in admins:
        send(chat, html.escape(post(force=True)))
    elif cmd == "/id":
        send(chat, "Ваш номер: " + user)
    elif cmd in ("/start", "/help"):
        send(chat, HELP)


def poll(wait):
    for u in api("getUpdates", wait=wait, offset=state().get("offset", 0), timeout=wait, allowed_updates=["message"]):
        state(offset=u["update_id"] + 1)
        if "message" in u:
            try:
                answer(u["message"])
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
            print("\n\n———\n\n".join(text_for(s, k) for k in ("stats", "week", "top")))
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
