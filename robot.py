#!/usr/bin/env python3
"""Робот «Суды Wildberries». Команды: run, collect, analyze, report, demo."""
import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path

import analyze
import collect
import report
import stats
import store

ROOT = Path(__file__).resolve().parent


def load_env():
    path = ROOT / ".env"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        k, sep, v = line.strip().partition("=")
        if sep and not k.startswith("#") and v.strip():
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def do_collect(db, cfg):
    key = os.environ.get("CHECKO_API_KEY")
    if not key:
        print("Сбор: не задан CHECKO_API_KEY. Получите ключ на https://checko.ru/integration/api и впишите в .env")
        return False
    s = collect.collect(db, key, cfg)
    print(f"Сбор: {s['requests']} запросов, проверено порций {s['chunks_done']} из {s['chunks_total']}.")
    if s["error"]:
        print(f"Сбор остановлен: {s['error']}. Остальное робот доберёт при следующем запуске.")
    return not s["error"] or s["chunks_done"] > 0


def do_analyze(db, cfg):
    s = analyze.analyze(db, ROOT / "acts", cfg)
    print(f"Разбор: готово {s['ok']}, в очереди осталось {s['left']}.")
    for e in s["errors"]:
        print("Разбор, ошибка:", e)
    return not s["errors"]


def do_report(db, cfg):
    analyze.sync(db, ROOT / "analyses.json")
    n = report.build(db, ROOT / "report.html", cfg)
    print(f"Отчёт: {n} дел, файл {ROOT / 'report.html'}")
    summary = stats.build(db, cfg)
    if not summary:
        return True
    (ROOT / "data" / "stats.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    public = os.environ.get("PUBLIC_DIR")
    if public:
        if not Path(public).is_dir():
            print(f"Сайт: папки {public} нет, страница не обновлена")
            return False
        for src, name in ((ROOT / "report.html", "index.html"), (ROOT / "data" / "stats.json", "stats.json")):
            tmp = Path(public) / (name + ".tmp")  # сначала рядом, потом замена: посетитель не увидит половину файла
            shutil.copyfile(src, tmp)
            os.replace(tmp, Path(public) / name)
        print(f"Сайт обновлён: {public}")
    return True


def do_demo(cfg):
    import demo
    db = store.connect(":memory:")
    demo.fill(db, date.today(), cfg)
    report.build(db, ROOT / "demo.html", cfg, demo=True)
    print(f"Демо (вымышленные данные): {ROOT / 'demo.html'}")
    return True


def main():
    cmd = sys.argv[1] if len(sys.argv) == 2 else ""
    steps = {"run": (do_collect, do_analyze, do_report), "collect": (do_collect,),
             "analyze": (do_analyze, do_report), "report": (do_report,)}
    if cmd not in steps and cmd != "demo":
        print(__doc__)
        return 2
    load_env()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    if cmd == "demo":
        return 0 if do_demo(cfg) else 1
    db = store.connect(ROOT / "data" / "cases.db")
    results = [step(db, cfg) for step in steps[cmd]]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
