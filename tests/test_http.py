"""Проверка веб-слоя: страницы, JSON-состояние и POST-действия.

Поднимаем настоящий http.server на свободном порту и обращаемся к нему
через стандартный urllib. База данных — временная, поэтому рабочая
data/shopgame.db не меняется.
"""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from backend import app as app_module
from backend.game import GameService


class QuietHandler(app_module.ShopRequestHandler):
    """Тот же обработчик, но без логов запросов в консоль тестов."""

    def log_message(self, fmt, *args):
        """Молчим: логи сервера в тестах не нужны."""
        return


class HttpInterfaceTest(unittest.TestCase):
    """Сквозные проверки интерфейса через HTTP."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.game = GameService(db_path=Path(self.tmp_dir.name) / "http.db", seed=7)
        self.game.init_storage()

        # Подменяем сервис веб-слоя на «песочницу» с временной базой
        self._saved_game = app_module.game
        app_module.game = self.game

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        # В системе может быть задан ALL_PROXY: для локального сервера прокси не нужен
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        app_module.game = self._saved_game
        self.tmp_dir.cleanup()

    # --- помощники ---

    def url(self, path):
        """Полный адрес локального тестового сервера."""
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        """GET-запрос: возвращает (код, тело)."""
        with self.opener.open(self.url(path), timeout=10) as response:
            return response.status, response.read().decode("utf-8")

    def get_status(self, path):
        """Код ответа без разбора тела (404 и прочие ошибки)."""
        try:
            with self.opener.open(self.url(path), timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code

    def post(self, path, data=None):
        """POST-запрос: возвращает (код, финальный URL после редиректа, query)."""
        body = urllib.parse.urlencode(data or {}).encode("utf-8")
        request = urllib.request.Request(self.url(path), data=body, method="POST")
        with self.opener.open(request, timeout=10) as response:
            final_url = response.geturl()
            query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
            response.read()
            return response.status, final_url, query

    def api_state(self):
        """Разобранный ответ /api/state."""
        status, body = self.get("/api/state")
        self.assertEqual(status, 200)
        return json.loads(body)

    # --- страницы ---

    def test_index_page_renders(self):
        status, html = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("От ларька до торговой сети", html)
        self.assertIn("Продать день", html)
        self.assertIn("Сгенерировать 5 дней", html)
        self.assertIn("Хлеб", html)
        self.assertIn("Этап бизнеса", html)
        self.assertIn("Забрать прибыль", html)
        self.assertIn("Автоматизация закупок", html)
        self.assertIn("/history", html)
        self.assertIn("/static/style.css", html)

    def test_history_page_renders(self):
        status, html = self.get("/history")
        self.assertEqual(status, 200)
        self.assertIn("История операций", html)
        self.assertIn("Сверка итогов", html)
        self.assertIn("Сверить итоги", html)
        self.assertIn("Журнал операций", html)

    def test_static_files_served(self):
        status, css = self.get("/static/style.css")
        self.assertEqual(status, 200)
        self.assertIn(".card", css)

        status, js = self.get("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("data-confirm", js)

    def test_static_missing_file_returns_404(self):
        self.assertEqual(self.get_status("/static/no-such-file.css"), 404)
        # Защита от выхода за пределы папки static
        self.assertEqual(self.get_status("/static/../backend/app.py"), 404)

    def test_unknown_page_returns_404(self):
        self.assertEqual(self.get_status("/unknown-page"), 404)

    # --- JSON-состояние ---

    def test_api_state_structure(self):
        data = self.api_state()
        for key in ("state", "progress", "products", "locked_products",
                    "adaptation", "history", "stages", "automation"):
            self.assertIn(key, data)
        self.assertEqual(data["state"]["day"], 1)
        self.assertEqual(data["state"]["stage_name"], "Ларёк")
        self.assertEqual(data["state"]["units_sold_total"], 0)
        self.assertEqual(len(data["stages"]), 3)
        self.assertFalse(data["automation"]["enabled"])

    # --- действия ---

    def test_buy_and_sell_day_via_http(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")

        status, final_url, query = self.post(
            "/buy", {"product_id": bread["id"], "qty": 10, "unit_price": "25"}
        )
        self.assertEqual(status, 200)
        self.assertIn("notice", query)
        self.assertIn("Закуплено", query["notice"][0])

        state = self.api_state()
        self.assertEqual(state["products"][0]["stock"], 10)
        self.assertAlmostEqual(state["state"]["balance"], 750.0)

        status, _, query = self.post("/sell-day")
        self.assertEqual(status, 200)
        self.assertIn("notice", query)

        state = self.api_state()
        self.assertEqual(state["state"]["day"], 2)
        self.assertEqual(len(state["history"]), 1)

    def test_buy_error_is_shown_as_message(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        status, _, query = self.post(
            "/buy", {"product_id": bread["id"], "qty": 10000, "unit_price": "25"}
        )
        self.assertEqual(status, 200)
        self.assertIn("error", query)
        self.assertIn("Недостаточно средств", query["error"][0])

    def test_insufficient_funds_message_is_unified(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        _, _, buy_query = self.post(
            "/buy", {"product_id": bread["id"], "qty": 10000, "unit_price": "25"}
        )
        _, _, withdraw_query = self.post("/withdraw", {"amount": "100000"})
        for text in (buy_query["error"][0], withdraw_query["error"][0]):
            self.assertIn("Недостаточно средств: нужно", text)
            self.assertIn("есть", text)

    def test_withdraw_via_http(self):
        status, final_url, query = self.post("/withdraw", {"amount": "300"})
        self.assertEqual(status, 200)
        self.assertIn("notice", query)

        state = self.api_state()
        self.assertAlmostEqual(state["state"]["balance"], 700.0)
        self.assertAlmostEqual(state["state"]["player_withdrawn"], 300.0)

    def test_generate_days_via_http(self):
        _, _, query = self.post("/generate-days", {"days": "5"})
        self.assertIn("notice", query)
        self.assertIn("Сгенерировано дней: 5", query["notice"][0])

        state = self.api_state()
        self.assertEqual(state["state"]["day"], 6)
        self.assertEqual(len(state["history"]), 5)

    def test_auto_order_via_http(self):
        _, _, query = self.post(
            "/auto-order",
            {"auto_order_enabled": "1", "threshold": "4", "qty": "6"},
        )
        self.assertIn("notice", query)
        automation = self.api_state()["automation"]
        self.assertTrue(automation["enabled"])
        self.assertEqual(automation["threshold"], 4)
        self.assertEqual(automation["qty"], 6)

        # Без чекбокса автозаказ выключается
        _, _, query = self.post("/auto-order", {"threshold": "4", "qty": "6"})
        self.assertIn("notice", query)
        self.assertFalse(self.api_state()["automation"]["enabled"])

    def test_check_balance_via_http_redirects_to_history(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        self.post("/buy", {"product_id": bread["id"], "qty": 5, "unit_price": "25"})
        self.post("/sell-day")

        status, final_url, query = self.post("/check-balance")
        self.assertEqual(status, 200)
        self.assertIn("/history", final_url)
        self.assertIn("notice", query)
        self.assertIn("Сверка сошлась", query["notice"][0])

    def test_history_page_filters_via_http(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        self.post("/buy", {"product_id": bread["id"], "qty": 5, "unit_price": "25"})
        self.post("/withdraw", {"amount": "100"})

        status, html = self.get("/history?type=withdraw")
        self.assertEqual(status, 200)
        self.assertIn("Вывод денег", html)
        self.assertNotIn("Закупка</span>", html)

        status, html = self.get(f"/history?product={bread['id']}")
        self.assertEqual(status, 200)
        self.assertIn("Хлеб", html)

    def test_set_price_via_http(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        _, _, query = self.post(
            "/set-price", {"product_id": bread["id"], "sell_price": "50"}
        )
        self.assertIn("notice", query)
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        self.assertEqual(bread["sell_price"], "50.00")

    def test_reset_progress_via_http(self):
        bread = next(item for item in self.api_state()["products"] if item["code"] == "bread")
        self.post("/buy", {"product_id": bread["id"], "qty": 5, "unit_price": "25"})
        self.post("/sell-day")

        _, _, query = self.post("/reset-progress")
        self.assertIn("notice", query)

        state = self.api_state()
        self.assertEqual(state["state"]["day"], 1)
        self.assertAlmostEqual(state["state"]["balance"], 1000.0)
        self.assertEqual(state["products"][0]["stock"], 0)
        self.assertEqual(state["history"], [])

    def test_reset_adaptation_via_http(self):
        _, _, query = self.post("/reset-adaptation")
        self.assertIn("notice", query)
        self.assertEqual(self.api_state()["state"]["flow_pct"], 0.0)

    def test_unknown_action_returns_404(self):
        try:
            status, _, _ = self.post("/no-such-action")
        except urllib.error.HTTPError as error:
            status = error.code
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
