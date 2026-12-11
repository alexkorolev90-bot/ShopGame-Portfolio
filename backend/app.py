"""Веб-слой без «тяжёлых» фреймворков: стандартный http.server + jinja2.

Запуск одной командой `python main.py`: без Docker, сборщиков фронтенда
и установки чего-либо кроме jinja2. Роутинг и разбор форм — явные.
"""

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import config
from .game import GameService

# Один экземпляр сервиса на всё приложение (single-player игра, одна база)
game = GameService()

# jinja2 рендерит HTML-шаблоны из frontend/templates
templates = Environment(
    loader=FileSystemLoader(str(config.TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


def _error_page(title, text):
    """Простая страница ошибки, чтобы не отдавать «голый» текст."""
    return (
        "<!DOCTYPE html><html lang='ru'><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body style='font-family:sans-serif;padding:40px'>"
        f"<h1>{title}</h1><p>{text}</p><p><a href='/'>← на главную</a></p>"
        "</body></html>"
    )


class ShopRequestHandler(BaseHTTPRequestHandler):
    """Обработчик HTTP-запросов: главная страница и POST-действия."""

    server_version = "ShopGame/1.0"

    # --- GET ---------------------------------------------------------------

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._render_index(
                    notice=self._first(query, "notice"),
                    error=self._first(query, "error"),
                )
            elif parsed.path == "/history":
                # Журнал операций с фильтрами: ?type=purchase&product=3
                self._render_history(
                    kind=self._first(query, "type", "all"),
                    product_id=self._first(query, "product", ""),
                    notice=self._first(query, "notice"),
                    error=self._first(query, "error"),
                )
            elif parsed.path == "/api/state":
                # JSON-состояние игры — удобно для проверки «данных» без браузера
                self._send_json(game.get_dashboard())
            elif parsed.path.startswith("/static/"):
                self._send_static(parsed.path)
            else:
                self._send_html(
                    _error_page("404", "Такой страницы нет."), status=404
                )
        except Exception as exc:  # noqa: BLE001 — показываем ошибку понятным текстом
            self._send_html(_error_page("Ошибка сервера", str(exc)), status=500)

    # --- POST --------------------------------------------------------------

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length).decode("utf-8") if length else ""
        form = parse_qs(raw_body)
        location = "/"

        try:
            if parsed.path == "/buy":
                ok, message = game.buy(
                    self._first(form, "product_id"),
                    self._first(form, "qty"),
                    self._first(form, "unit_price"),
                )
            elif parsed.path == "/set-price":
                ok, message = game.set_sell_price(
                    self._first(form, "product_id"),
                    self._first(form, "sell_price"),
                )
            elif parsed.path == "/sell-day":
                ok, message = game.sell_day()
            elif parsed.path == "/generate-days":
                ok, message = game.simulate_days(
                    self._first(form, "days", config.BULK_DAYS)
                )
            elif parsed.path == "/withdraw":
                ok, message = game.withdraw(self._first(form, "amount"))
            elif parsed.path == "/auto-order":
                # Чекбокс приходит только когда включён
                enabled = bool(self._first(form, "auto_order_enabled", ""))
                ok, message = game.save_auto_order(
                    enabled,
                    self._first(form, "threshold"),
                    self._first(form, "qty"),
                )
            elif parsed.path == "/check-balance":
                ok, message = game.check_balance()
                location = "/history"
            elif parsed.path == "/reset-progress":
                ok, message = game.reset_progress()
            elif parsed.path == "/reset-adaptation":
                ok, message = game.reset_adaptation()
            else:
                self._send_html(
                    _error_page("404", "Такого действия нет."), status=404
                )
                return
        except Exception as exc:  # noqa: BLE001
            self._redirect(location, error="Ошибка: " + str(exc))
            return

        # После любого действия — редирект (защита от F5-повторов)
        if ok:
            self._redirect(location, notice=message)
        else:
            self._redirect(location, error=message)

    # --- ответы ------------------------------------------------------------

    def _render_index(self, notice="", error=""):
        """Рендерит главную страницу по данным из базы."""
        dashboard = game.get_dashboard()
        html = templates.get_template("index.html").render(
            notice=notice, error=error, **dashboard
        )
        self._send_html(html)

    def _render_history(self, kind="all", product_id="", notice="", error=""):
        """Рендерит страницу истории операций с фильтрами и сверкой."""
        page = game.get_history_page(kind=kind, product_id=product_id or None)
        html = templates.get_template("history.html").render(
            notice=notice, error=error, **page
        )
        self._send_html(html)

    def _send_html(self, html, status=200):
        """Отправляет HTML-страницу."""
        self._send_bytes(
            html.encode("utf-8"),
            "text/html; charset=utf-8",
            status=status,
            no_store=True,
        )

    def _send_json(self, data, status=200):
        """Отправляет JSON (для /api/state)."""
        body = json.dumps(data, ensure_ascii=False, indent=2)
        self._send_bytes(
            body.encode("utf-8"), "application/json; charset=utf-8", status=status
        )

    def _send_bytes(self, body, content_type, status=200, no_store=False):
        """Общий метод отправки тела ответа."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, url_path):
        """Отдаёт CSS/JS из frontend/static (с защитой от выхода за папку)."""
        relative = url_path[len("/static/"):]
        base = config.STATIC_DIR.resolve()
        target = (base / relative).resolve()
        if base not in target.parents or not target.is_file():
            self._send_html(_error_page("404", "Файл не найден."), status=404)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/"):
            content_type += "; charset=utf-8"
        self._send_bytes(target.read_bytes(), content_type)

    def _redirect(self, location="/", notice=None, error=None):
        """Редирект 303 на указанную страницу с сообщением в query-параметрах."""
        params = {}
        if notice:
            params["notice"] = notice
        if error:
            params["error"] = error
        target = location or "/"
        if params:
            target += ("&" if "?" in target else "?") + urlencode(params)

        self.send_response(303)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # --- вспомогательное ---------------------------------------------------

    @staticmethod
    def _first(params, key, default=""):
        """Первое значение из parse_qs (или default)."""
        values = params.get(key)
        return values[0] if values else default

    def log_message(self, fmt, *args):
        """Компактный лог запросов в консоль."""
        print(f"[{self.log_date_time_string()}] {fmt % args}")


def run(host=None, port=None):
    """Запуск сервера: подготовка базы и старт http-сервера."""
    bind_host = host or config.HOST
    bind_port = int(port or config.PORT)

    game.init_storage()
    server = ThreadingHTTPServer((bind_host, bind_port), ShopRequestHandler)
    url = f"http://{bind_host}:{bind_port}/"

    print("=" * 60)
    print("Игра «От ларька до торговой сети»")
    print(f"Откройте в браузере: {url}")
    print(f"Данные хранятся в: {config.DB_PATH}")
    print("Остановить сервер: Ctrl+C")
    print("=" * 60)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        server.server_close()
