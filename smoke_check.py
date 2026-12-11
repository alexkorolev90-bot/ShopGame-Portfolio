"""Smoke-проверка «как в жизни»: поднимаем настоящий сервер и проходим сценарий.

Запуск:  python smoke_check.py

Проверяется: главная страница, /api/state, статика, закупка, «продать день»,
автозаказ, вывод денег, «сгенерировать 5 дней», страница /history с фильтрами
и сверкой, сброс прогресса и баннер запуска в консоли. Используется отдельная
база data/smoke_check.db, поэтому прогресс реальной партии не меняется.
Отчёт пишется в smoke_report.txt (в консоли PowerShell кириллица может
ломаться, поэтому результат сохраняем в UTF-8 файл).
"""

import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
PORT = 8123
BASE = f"http://127.0.0.1:{PORT}"
REPORT = ROOT / "smoke_report.txt"

# В системе может быть ALL_PROXY — для локального адреса он не нужен
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
lines = []


def log(text):
    """Печатает строку и запоминает её для отчёта."""
    print(text)
    lines.append(text)


def get(path):
    """GET-запрос без прокси, возвращает (код, тело)."""
    with opener.open(BASE + path, timeout=10) as response:
        return response.status, response.read().decode("utf-8")


def post(path, data=None):
    """POST-запрос (без прокси), возвращает финальный URL."""
    body = urllib.parse.urlencode(data or {}).encode("utf-8")
    request = urllib.request.Request(BASE + path, data=body, method="POST")
    with opener.open(request, timeout=10) as response:
        return response.geturl()


def main():
    """Сценарий проверки: страница, JSON, статика, закупка, день, сброс."""
    # В консоли Windows кодировка может быть cp866 — печатаем в UTF-8 без падений
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    # Отдельная база для проверки: прогресс реальной партии не затрагивается
    smoke_db = ROOT / "data" / "smoke_check.db"
    env = dict(
        os.environ,
        PYTHONIOENCODING="utf-8",
        SHOP_DB_PATH=str(smoke_db),
    )
    # Вывод сервера пишем в файл: PIPE может заполниться и заблокировать сервер
    log_path = ROOT / "data" / "smoke_server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    server_log = open(log_path, "w", encoding="utf-8", errors="replace")
    server = subprocess.Popen(
        [sys.executable, "-u", "main.py", str(PORT)],
        cwd=str(ROOT),
        stdout=server_log,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    try:
        state = None
        for _ in range(60):
            if server.poll() is not None:
                log("СЕРВЕР НЕ ЗАПУСТИЛСЯ")
                break
            try:
                _, body = get("/api/state")
                state = json.loads(body)
                break
            except Exception:  # noqa: BLE001 — сервер ещё поднимается
                time.sleep(0.25)

        if state is None:
            log("НЕ УДАЛОСЬ ПОЛУЧИТЬ /api/state")
            return 1

        log(f"Старт: день={state['state']['day']} баланс={state['state']['balance']} "
            f"этап={state['state']['stage_name']} "
            f"товаров={len(state['products'])} скрыто={len(state['locked_products'])} "
            f"условий_перехода={len(state['progress']['conditions'])}")

        status, html = get("/")
        log(f"GET / → {status}, заголовок найден: "
            f"{'От ларька до торговой сети' in html}, "
            f"кнопка дня: {'Продать день' in html}, "
            f"кнопка 5 дней: {'Сгенерировать 5 дней' in html}, "
            f"вывод прибыли: {'Забрать прибыль' in html}, "
            f"автозаказ: {'Автоматизация закупок' in html}")

        status, css = get("/static/style.css")
        log(f"GET /static/style.css → {status}, байт: {len(css)}")

        status, history_html = get("/history")
        log(f"GET /history → {status}, сверка: {'Сверка итогов' in history_html}, "
            f"журнал: {'Журнал операций' in history_html}")

        bread = next(item for item in state["products"] if item["code"] == "bread")
        final_url = post("/buy", {"product_id": bread["id"], "qty": 10, "unit_price": "25"})
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /buy → " + (query.get("notice") or query.get("error") or ["?"])[0])

        final_url = post("/auto-order",
                         {"auto_order_enabled": "1", "threshold": "5", "qty": "4"})
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /auto-order → " + (query.get("notice") or query.get("error") or ["?"])[0])

        final_url = post("/sell-day")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /sell-day → " + (query.get("notice") or query.get("error") or ["?"])[0])

        _, body = get("/api/state")
        state = json.loads(body)
        log(f"После дня: день={state['state']['day']} баланс={state['state']['balance']} "
            f"этап={state['state']['stage_name']} "
            f"продано={state['state']['units_sold_text']} "
            f"поток={state['state']['flow_text']} истории={len(state['history'])} "
            f"автозакупок={len(state['automation']['log'])}")

        final_url = post("/generate-days", {"days": "5"})
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /generate-days → " + (query.get("notice") or query.get("error") or ["?"])[0])

        _, body = get("/api/state")
        state = json.loads(body)
        log(f"После 5 дней: день={state['state']['day']} баланс={state['state']['balance']} "
            f"баланс_текст={state['state']['balance_text']} "
            f"истории={len(state['history'])}")

        final_url = post("/withdraw", {"amount": "100"})
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /withdraw → " + (query.get("notice") or query.get("error") or ["?"])[0])

        final_url = post("/check-balance")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /check-balance → " + (query.get("notice") or query.get("error") or ["?"])[0]
            + f" (redirect: {urllib.parse.urlparse(final_url).path})")

        status, filtered = get("/history?type=purchase")
        log(f"GET /history?type=purchase → {status}, "
            f"есть закупки: {'Закупка' in filtered}, "
            f"есть сверка: {'Баланс сходится' in filtered or 'Расхождение' in filtered}")

        final_url = post("/reset-progress")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        log("POST /reset-progress → "
            + (query.get("notice") or query.get("error") or ["?"])[0])

        _, body = get("/api/state")
        state = json.loads(body)
        log(f"После сброса: день={state['state']['day']} баланс={state['state']['balance']} "
            f"этап={state['state']['stage_name']} истории={len(state['history'])}")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        server_log.close()

        output = ""
        if log_path.exists():
            output = log_path.read_text(encoding="utf-8", errors="replace")
        log("--- Вывод сервера ---")
        for line in output.strip().splitlines():
            log(line)
        REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Временные файлы проверки убираем, чтобы не путались с рабочими
        log_path.unlink(missing_ok=True)
        smoke_db.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except Exception:  # noqa: BLE001 — причину сбоя тоже пишем в отчёт
        import traceback

        error_text = traceback.format_exc()
        print(error_text)
        REPORT.write_text(
            "\n".join(lines) + "\n--- ОШИБКА ПРОВЕРКИ ---\n" + error_text,
            encoding="utf-8",
        )
        sys.exit(1)
