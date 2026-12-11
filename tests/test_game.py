"""Тесты: игра «От ларька до торговой сети».

Запуск из корня проекта:
    python -m unittest discover -s tests -v

Тесты проверяют именно бизнес-логику (backend/game.py, backend/adaptation.py)
на временной базе SQLite — реальный data/shopgame.db не затрагивается.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend import adaptation, config, db, repository
from backend.game import GameService, detect_stage


class GameTestCase(unittest.TestCase):
    """Общая обвязка: временная база и помощники для проверок."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test.db"
        self.game = GameService(db_path=self.db_path, seed=42)
        self.game.init_storage()

    def tearDown(self):
        self.tmp_dir.cleanup()

    # --- помощники ---

    def open_conn(self):
        conn = db.get_connection(self.db_path)
        db.init_db(conn)
        return conn

    def state(self):
        conn = self.open_conn()
        try:
            return dict(repository.get_state(conn))
        finally:
            conn.close()

    def product(self, code):
        conn = self.open_conn()
        try:
            for row in repository.get_all_products(conn):
                if row["code"] == code:
                    return dict(row)
            return None
        finally:
            conn.close()

    def adaptation_value(self, code):
        conn = self.open_conn()
        try:
            row = repository.get_adaptation_param(conn, code)
            return float(row["value_pct"]) if row else None
        finally:
            conn.close()

    def set_balance(self, value):
        conn = self.open_conn()
        try:
            repository.update_state(conn, balance=float(value))
            conn.commit()
        finally:
            conn.close()

    def add_units_sold(self, units, day=1):
        """Вписывает проданные штуки в историю дней (для проверки этапов)."""
        conn = self.open_conn()
        try:
            repository.insert_day_log(
                conn, day=day, revenue=0.0, cogs=0.0, profit=0.0,
                units_sold=int(units), demand_total=int(units), lost_units=0,
                balance_after=float(config.START_BALANCE),
                stage_after=config.START_STAGE, note=None,
            )
            conn.commit()
        finally:
            conn.close()

    def auto_purchases(self):
        conn = self.open_conn()
        try:
            return [dict(row) for row in repository.get_auto_purchases(conn, limit=50)]
        finally:
            conn.close()

    def open_operations(self, kind="all", product_id=None):
        conn = self.open_conn()
        try:
            return [dict(row) for row in repository.get_operations(
                conn, kind=kind, product_id=product_id
            )]
        finally:
            conn.close()


class StartStateTest(GameTestCase):
    """Проверяем стартовое состояние партии."""

    def test_start_state(self):
        state = self.state()
        self.assertEqual(state["day"], config.START_DAY)
        self.assertAlmostEqual(state["balance"], config.START_BALANCE)
        self.assertEqual(state["stage"], config.START_STAGE)
        self.assertAlmostEqual(state["player_withdrawn"], 0.0)
        self.assertAlmostEqual(state["customer_flow_pct"], 0.0)

    def test_start_products_have_no_stock(self):
        self.assertEqual(self.product("bread")["stock"], 0)
        self.assertEqual(
            self.product("bread")["sell_price"],
            self.product("bread")["base_sell_price"],
        )

    def test_dashboard_only_shows_open_products(self):
        dashboard = self.game.get_dashboard()
        codes = [item["code"] for item in dashboard["products"]]
        self.assertIn("bread", codes)
        self.assertNotIn("cheese", codes)  # сыр открывается на этапе 2
        locked_codes = [item["code"] for item in dashboard["locked_products"]]
        self.assertIn("cheese", locked_codes)
        cheese = next(
            item for item in dashboard["locked_products"] if item["code"] == "cheese"
        )
        self.assertEqual(cheese["stage_name"], "Магазин")


class BuyTest(GameTestCase):
    """Закупка товара."""

    def test_buy_updates_balance_and_stock(self):
        bread = self.product("bread")
        ok, message = self.game.buy(bread["id"], 10, bread["buy_price"])

        self.assertTrue(ok, message)
        self.assertAlmostEqual(self.state()["balance"], config.START_BALANCE - 250.0)
        self.assertEqual(self.product("bread")["stock"], 10)
        self.assertAlmostEqual(self.product("bread")["avg_cost"], bread["buy_price"])

    def test_buy_weights_average_cost(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 10, 30.0)   # 300
        self.game.buy(bread["id"], 10, 40.0)   # 400
        product = self.product("bread")
        self.assertEqual(product["stock"], 20)
        self.assertAlmostEqual(product["avg_cost"], 35.0)

    def test_buy_rejects_too_low_price(self):
        bread = self.product("bread")
        ok, message = self.game.buy(bread["id"], 5, 10.0)
        self.assertFalse(ok)
        self.assertIn("Поставщик отказал", message)
        self.assertEqual(self.product("bread")["stock"], 0)

    def test_buy_rejects_not_enough_money(self):
        bread = self.product("bread")
        ok, message = self.game.buy(bread["id"], 1000, bread["buy_price"])
        self.assertFalse(ok)
        self.assertIn("Недостаточно средств", message)

    def test_buy_rejects_locked_product(self):
        cheese = self.product("cheese")
        ok, message = self.game.buy(cheese["id"], 1, cheese["buy_price"])
        self.assertFalse(ok)
        self.assertIn("откроется", message)

    def test_buy_rejects_bad_input(self):
        bread = self.product("bread")
        ok, message = self.game.buy(bread["id"], "abc", 25)
        self.assertFalse(ok)
        self.assertIn("числами", message)


class SetPriceTest(GameTestCase):
    """Управление ценой продажи."""

    def test_set_sell_price(self):
        bread = self.product("bread")
        ok, message = self.game.set_sell_price(bread["id"], 50.0)
        self.assertTrue(ok, message)
        self.assertAlmostEqual(self.product("bread")["sell_price"], 50.0)

    def test_set_sell_price_rejects_zero(self):
        bread = self.product("bread")
        ok, _ = self.game.set_sell_price(bread["id"], 0)
        self.assertFalse(ok)


class SellDayTest(GameTestCase):
    """Симуляция торгового дня."""

    def test_sell_day_advances_and_logs(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 10, bread["buy_price"])
        ok, message = self.game.sell_day()

        self.assertTrue(ok, message)
        self.assertEqual(self.state()["day"], config.START_DAY + 1)
        dashboard = self.game.get_dashboard()
        self.assertEqual(len(dashboard["history"]), 1)
        self.assertEqual(dashboard["history"][0]["day"], config.START_DAY)

    def test_sell_day_without_stock_gives_deficit(self):
        ok, message = self.game.sell_day()
        self.assertTrue(ok, message)
        dashboard = self.game.get_dashboard()
        row = dashboard["history"][0]
        self.assertEqual(row["units_sold"], 0)
        self.assertGreater(row["lost_units"], 0)
        # Дефицит снижает поток покупателей на 5 п.п.
        self.assertAlmostEqual(self.state()["customer_flow_pct"], -5.0)

    def test_sell_day_sells_not_more_than_stock(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 3, bread["buy_price"])
        self.game.sell_day()
        # Спрос на хлеб больше 3 шт., поэтому остаток должен обнулиться
        self.assertEqual(self.product("bread")["stock"], 0)

    def test_profitable_day_grows_customer_flow(self):
        self.set_balance(5000)
        for code in ("bread", "milk", "eggs"):
            product = self.product(code)
            # Закупаем с запасом, чтобы дефицита не было нигде
            self.game.buy(product["id"], 30, product["buy_price"])
        self.game.sell_day()
        self.assertGreater(self.state()["customer_flow_pct"], 0.0)


class AdaptationTest(GameTestCase):
    """Адаптация: спрос и поток покупателей меняются от действий игрока."""

    def test_demand_grows_after_three_days_of_purchases(self):
        bread = self.product("bread")
        # День 1 и 2: закупка + прожитый день
        for _ in range(2):
            self.game.buy(bread["id"], 10, bread["buy_price"])
            self.game.sell_day()
        self.assertAlmostEqual(self.adaptation_value("demand_bread"), 0.0)

        # День 3: третья закупка подряд — спрос должен вырасти
        self.game.buy(bread["id"], 10, bread["buy_price"])
        self.assertAlmostEqual(
            self.adaptation_value("demand_bread"), config.ADAPT_DEMAND_STEP_PCT
        )

    def test_demand_grows_only_once_per_day(self):
        bread = self.product("bread")
        self.set_balance(5000)
        for _ in range(2):
            self.game.buy(bread["id"], 5, bread["buy_price"])
            self.game.sell_day()
        # На третий день закупаем дважды — спрос растёт только на один шаг
        self.game.buy(bread["id"], 5, bread["buy_price"])
        self.game.buy(bread["id"], 5, bread["buy_price"])
        self.assertAlmostEqual(
            self.adaptation_value("demand_bread"), config.ADAPT_DEMAND_STEP_PCT
        )

    def test_demand_decays_without_purchases(self):
        bread = self.product("bread")
        self.set_balance(5000)
        for _ in range(3):
            self.game.buy(bread["id"], 10, bread["buy_price"])
            self.game.sell_day()
        self.assertAlmostEqual(
            self.adaptation_value("demand_bread"), config.ADAPT_DEMAND_STEP_PCT
        )

        # Проживаем день без закупки хлеба — спрос остывает
        self.game.sell_day()
        self.assertAlmostEqual(
            self.adaptation_value("demand_bread"),
            config.ADAPT_DEMAND_STEP_PCT - config.ADAPT_DEMAND_DECAY_PCT,
        )

    def test_price_factor_elasticity(self):
        base = {"base_sell_price": 100.0, "sell_price": 100.0}
        self.assertAlmostEqual(adaptation.price_factor(base), 1.0)

        expensive = {"base_sell_price": 100.0, "sell_price": 120.0}
        self.assertAlmostEqual(adaptation.price_factor(expensive), 0.76)

        cheap = {"base_sell_price": 100.0, "sell_price": 50.0}
        self.assertAlmostEqual(adaptation.price_factor(cheap), 1.6)

        # Верхняя граница множителя
        too_cheap = {"base_sell_price": 100.0, "sell_price": 1.0}
        self.assertAlmostEqual(adaptation.price_factor(too_cheap), config.PRICE_FACTOR_MAX)


class StageTest(GameTestCase):
    """Развитие бизнеса: Ларёк → Магазин → Сеть (деньги + проданные штуки)."""

    def test_detect_stage_requires_both_conditions(self):
        # Денег хватает, штук нет — этап не меняется
        self.assertEqual(detect_stage(10000, 0), 1)
        self.assertEqual(detect_stage(10000, 49), 1)
        # Штук хватает, денег нет — тоже нет
        self.assertEqual(detect_stage(9999, 60), 1)
        self.assertEqual(detect_stage(0, 500), 1)
        # Оба условия выполнены — этап повышается
        self.assertEqual(detect_stage(10000, 50), 2)
        self.assertEqual(detect_stage(40000, 250), 3)
        self.assertEqual(detect_stage(100000, 1000), 3)

    def test_stage_grows_only_on_both_conditions(self):
        self.set_balance(50000)
        self.game.sell_day()  # склад пустой: продано 0 шт.
        self.assertEqual(self.state()["stage"], 1)

    def test_stage_up_opens_new_products(self):
        self.set_balance(10000)
        self.add_units_sold(60)
        self.game.sell_day()
        self.assertEqual(self.state()["stage"], 2)
        self.assertEqual(self.state()["level"], 2)  # зеркало для старых баз

        cheese = self.product("cheese")
        ok, message = self.game.buy(cheese["id"], 1, cheese["buy_price"])
        self.assertTrue(ok, message)

    def test_stage_does_not_drop_after_withdraw(self):
        self.set_balance(10000)
        self.add_units_sold(60)
        self.game.sell_day()
        self.assertEqual(self.state()["stage"], 2)

        # Забираем все деньги: достигнутый этап не понижается
        ok, _ = self.game.withdraw(self.state()["balance"])
        self.assertTrue(ok)
        self.game.sell_day()
        self.assertEqual(self.state()["stage"], 2)

    def test_dashboard_shows_both_progress_conditions(self):
        dashboard = self.game.get_dashboard()
        progress = dashboard["progress"]
        self.assertTrue(progress["has_next"])
        self.assertEqual(progress["next_stage_name"], "Магазин")
        self.assertEqual(len(progress["conditions"]), 2)
        self.assertFalse(any(item["is_done"] for item in progress["conditions"]))
        self.assertEqual(dashboard["state"]["stage_name"], "Ларёк")
        self.assertEqual(dashboard["state"]["units_sold_text"], "0 шт.")


class WithdrawTest(GameTestCase):
    """Вывод денег из кассы магазина."""

    def test_withdraw_reduces_balance(self):
        ok, message = self.game.withdraw(400)
        self.assertTrue(ok, message)
        state = self.state()
        self.assertAlmostEqual(state["balance"], 600.0)
        self.assertAlmostEqual(state["player_withdrawn"], 400.0)

    def test_withdraw_any_amount_within_balance(self):
        self.game.withdraw(100)
        ok, _ = self.game.withdraw(900)
        self.assertTrue(ok)
        self.assertAlmostEqual(self.state()["balance"], 0.0)

    def test_withdraw_rejects_more_than_balance(self):
        ok, message = self.game.withdraw(1000.5)
        self.assertFalse(ok)
        self.assertIn("Недостаточно средств", message)
        self.assertAlmostEqual(self.state()["balance"], config.START_BALANCE)

    def test_withdraw_rejects_bad_input(self):
        ok, message = self.game.withdraw("abc")
        self.assertFalse(ok)
        self.assertIn("числом", message)

        ok, message = self.game.withdraw(0)
        self.assertFalse(ok)
        self.assertIn("больше нуля", message)

    def test_withdraw_writes_history_row(self):
        self.game.withdraw(250)
        conn = self.open_conn()
        try:
            rows = [dict(row) for row in repository.get_withdrawals(conn)]
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["amount"], 250.0)
        self.assertAlmostEqual(rows[0]["balance_after"], 750.0)

    def test_withdraw_keeps_accounting_consistent(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 10, bread["buy_price"])
        self.game.sell_day()
        self.game.withdraw(100)

        ok, message = self.game.check_balance()
        self.assertTrue(ok, message)


class AutoOrderTest(GameTestCase):
    """Автоматизация закупок: одна настройка на все товары."""

    def test_auto_order_is_disabled_by_default(self):
        settings = self.game.get_auto_order()
        self.assertFalse(settings["enabled"])
        self.assertEqual(settings["threshold"], config.AUTO_ORDER_DEFAULT_THRESHOLD)
        self.assertEqual(settings["qty"], config.AUTO_ORDER_DEFAULT_QTY)

    def test_save_auto_order_settings(self):
        ok, message = self.game.save_auto_order(True, 4, 7)
        self.assertTrue(ok, message)

        settings = self.game.get_auto_order()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["threshold"], 4)
        self.assertEqual(settings["qty"], 7)

    def test_save_auto_order_rejects_bad_values(self):
        ok, message = self.game.save_auto_order(True, 0, 5)
        self.assertFalse(ok)
        self.assertIn("Порог", message)

        ok, message = self.game.save_auto_order(True, 5, 0)
        self.assertFalse(ok)
        self.assertIn("Количество", message)

        ok, _ = self.game.save_auto_order(True, "abc", 5)
        self.assertFalse(ok)

    def test_auto_order_buys_in_the_end_of_day(self):
        self.game.save_auto_order(True, 5, 3)
        self.game.sell_day()

        purchases = self.auto_purchases()
        self.assertEqual(len(purchases), 3)  # три открытых товара
        self.assertTrue(all(item["source"] == "auto" for item in purchases))
        self.assertEqual(self.product("bread")["stock"], 3)
        # 3×(25+40+55) = 360 ₽ потратила автоматизация
        self.assertAlmostEqual(
            self.state()["balance"], config.START_BALANCE - 360.0
        )

    def test_auto_order_skips_products_with_stock(self):
        self.game.save_auto_order(True, 1, 5)
        bread = self.product("bread")
        self.game.buy(bread["id"], 40, bread["buy_price"])
        self.game.sell_day()

        auto_names = {item["product_name"] for item in self.auto_purchases()}
        self.assertNotIn("Хлеб", auto_names)
        self.assertIn("Молоко", auto_names)

    def test_auto_order_does_not_raise_item_demand(self):
        self.game.save_auto_order(True, 50, 5)
        self.set_balance(5000)
        for _ in range(3):
            self.game.sell_day()
        self.assertTrue(self.auto_purchases())
        # Автозакупки не считаются «серией закупок» игрока
        self.assertAlmostEqual(self.adaptation_value("demand_bread"), 0.0)

    def test_auto_order_respects_balance(self):
        self.set_balance(10)
        self.game.save_auto_order(True, 5, 3)
        ok, message = self.game.sell_day()
        self.assertTrue(ok, message)
        self.assertIn("не выполнен", message)
        self.assertEqual(self.auto_purchases(), [])

    def test_auto_order_settings_survive_reset(self):
        self.game.save_auto_order(True, 3, 4)
        self.game.reset_progress()
        settings = self.game.get_auto_order()
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["threshold"], 3)


class SimulateDaysTest(GameTestCase):
    """Кнопка «Сгенерировать 5 дней»."""

    def test_simulate_five_days(self):
        ok, message = self.game.simulate_days(5)
        self.assertTrue(ok, message)
        self.assertIn("Сгенерировано дней: 5", message)
        self.assertEqual(self.state()["day"], config.START_DAY + 5)
        self.assertEqual(len(self.game.get_dashboard()["history"]), 5)

    def test_simulate_days_aggregates_money(self):
        self.set_balance(5000)
        for code in ("bread", "milk", "eggs"):
            product = self.product(code)
            self.game.buy(product["id"], 30, product["buy_price"])
        ok, message = self.game.simulate_days(5)
        self.assertTrue(ok, message)
        self.assertIn("Выручка", message)
        self.assertIn("прибыль", message)
        self.assertIn("Текущий этап", message)

    def test_simulate_days_rejects_bad_input(self):
        ok, message = self.game.simulate_days(0)
        self.assertFalse(ok)
        self.assertIn("больше нуля", message)

        ok, _ = self.game.simulate_days("abc")
        self.assertFalse(ok)

        ok, message = self.game.simulate_days(config.BULK_DAYS_MAX + 1)
        self.assertFalse(ok)
        self.assertIn("не больше", message)

    def test_simulate_days_accounting_consistent(self):
        # Стартового баланса 1000 ₽ хватает на 20 шт. хлеба (500 ₽)
        bread = self.product("bread")
        ok, message = self.game.buy(bread["id"], 20, bread["buy_price"])
        self.assertTrue(ok, message)
        ok, message = self.game.simulate_days(5)
        self.assertTrue(ok, message)
        ok, message = self.game.check_balance()
        self.assertTrue(ok, message)


class HistoryPageTest(GameTestCase):
    """Страница /history: журнал операций, фильтры и сверка."""

    def prepare(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 10, bread["buy_price"])
        self.game.sell_day()
        self.game.withdraw(50)

    def test_history_lists_all_operation_kinds(self):
        self.prepare()
        page = self.game.get_history_page()
        kinds = {item["kind"] for item in page["operations"]}
        self.assertEqual(kinds, {"purchase", "sale", "withdraw"})
        self.assertEqual(page["shown"], page["matched"])
        self.assertEqual(page["matched"], 3)

    def test_history_filter_by_kind(self):
        self.prepare()
        page = self.game.get_history_page(kind="purchase")
        self.assertEqual([item["kind"] for item in page["operations"]], ["purchase"])
        self.assertEqual(page["matched"], 1)
        self.assertTrue(page["filter"]["is_filtered"])

    def test_history_filter_by_product(self):
        self.prepare()
        bread = self.product("bread")
        page = self.game.get_history_page(kind="sale", product_id=bread["id"])
        self.assertEqual(len(page["operations"]), 1)
        self.assertEqual(page["operations"][0]["product_name"], "Хлеб")

        milk = self.product("milk")
        page = self.game.get_history_page(product_id=milk["id"])
        self.assertEqual(page["operations"], [])

    def test_history_unknown_filter_falls_back_to_all(self):
        self.prepare()
        page = self.game.get_history_page(kind="no-such-kind", product_id="abc")
        self.assertEqual(page["filter"]["kind"], "all")
        self.assertIsNone(page["filter"]["product_id"])
        self.assertEqual(page["matched"], 3)

    def test_history_operation_texts(self):
        self.prepare()
        page = self.game.get_history_page(kind="withdraw")
        row = page["operations"][0]
        self.assertEqual(row["kind_text"], "Вывод денег")
        self.assertEqual(row["qty_text"], "—")
        self.assertEqual(row["amount_text"], "50.00 ₽")

    def test_history_check_is_ok(self):
        self.prepare()
        page = self.game.get_history_page()
        self.assertTrue(page["check"]["is_ok"])
        self.assertEqual(page["check"]["diff_text"], "0.00 ₽")

        ok, message = self.game.check_balance()
        self.assertTrue(ok, message)
        self.assertIn("Сверка сошлась", message)

    def test_check_balance_detects_mismatch(self):
        self.prepare()
        self.set_balance(9999)
        ok, message = self.game.check_balance()
        self.assertFalse(ok)
        self.assertIn("Расхождение", message)
        self.assertFalse(self.game.get_history_page()["check"]["is_ok"])


class ResetTest(GameTestCase):
    """Две независимые кнопки сброса."""

    def test_reset_adaptation_keeps_progress(self):
        bread = self.product("bread")
        self.set_balance(5000)
        for _ in range(3):
            self.game.buy(bread["id"], 10, bread["buy_price"])
            self.game.sell_day()
        stock_before = self.product("bread")["stock"]
        day_before = self.state()["day"]

        ok, message = self.game.reset_adaptation()
        self.assertTrue(ok, message)
        self.assertAlmostEqual(self.adaptation_value("demand_bread"), 0.0)
        self.assertAlmostEqual(self.state()["customer_flow_pct"], 0.0)
        self.assertEqual(self.state()["day"], day_before)
        self.assertEqual(self.product("bread")["stock"], stock_before)

    def test_reset_progress_clears_everything(self):
        bread = self.product("bread")
        self.game.buy(bread["id"], 10, bread["buy_price"])
        self.game.sell_day()

        ok, message = self.game.reset_progress()
        self.assertTrue(ok, message)

        state = self.state()
        self.assertEqual(state["day"], config.START_DAY)
        self.assertAlmostEqual(state["balance"], config.START_BALANCE)
        self.assertEqual(state["stage"], config.START_STAGE)
        self.assertAlmostEqual(state["player_withdrawn"], 0.0)
        self.assertEqual(self.product("bread")["stock"], 0)
        self.assertAlmostEqual(self.adaptation_value("demand_bread"), 0.0)
        self.assertEqual(self.game.get_dashboard()["history"], [])

    def test_reset_progress_clears_withdrawals(self):
        self.game.withdraw(200)
        self.game.reset_progress()
        conn = self.open_conn()
        try:
            rows = repository.get_withdrawals(conn)
        finally:
            conn.close()
        self.assertEqual(rows, [])


class MigrationTest(unittest.TestCase):
    """База, созданная прошлой версией игры, обновляется до новой схемы."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "old.db"
        self.game = GameService(db_path=self.db_path, seed=1)
        self.game.init_storage()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_renames_level_columns_to_stage(self):
        conn = db.get_connection(self.db_path)
        try:
            conn.execute(
                "ALTER TABLE products RENAME COLUMN min_stage TO min_level"
            )
            conn.execute(
                "ALTER TABLE day_log RENAME COLUMN stage_after TO level_after"
            )
            conn.commit()
        finally:
            conn.close()

        # Повторная инициализация должна вернуть актуальные имена колонок
        self.game.init_storage()

        conn = db.get_connection(self.db_path)
        try:
            product_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(products)")
            }
            log_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(day_log)")
            }
            state_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(game_state)")
            }
        finally:
            conn.close()

        self.assertIn("min_stage", product_columns)
        self.assertNotIn("min_level", product_columns)
        self.assertIn("stage_after", log_columns)
        self.assertNotIn("level_after", log_columns)
        self.assertIn("stage", state_columns)
        self.assertIn("player_withdrawn", state_columns)

    def test_migrated_base_keeps_stage_from_level(self):
        # Имитируем старую базу: колонок stage, player_withdrawn и source ещё нет,
        # а достигнутый этап лежит в колонке level.
        conn = db.get_connection(self.db_path)
        try:
            conn.execute("UPDATE game_state SET level = 2")
            conn.execute("ALTER TABLE game_state DROP COLUMN stage")
            conn.execute("ALTER TABLE game_state DROP COLUMN player_withdrawn")
            conn.execute("ALTER TABLE purchases DROP COLUMN source")
            conn.commit()
        except sqlite3.OperationalError as error:  # старый SQLite без DROP COLUMN
            self.skipTest(f"SQLite не поддерживает DROP COLUMN: {error}")
        finally:
            conn.close()

        self.game.init_storage()

        conn = db.get_connection(self.db_path)
        try:
            state = dict(repository.get_state(conn))
        finally:
            conn.close()
        # Этап перенесён из старой колонки level
        self.assertEqual(state["stage"], 2)
        self.assertAlmostEqual(state["player_withdrawn"], 0.0)

        # После миграции игра продолжает работать: закупка пишется с source
        bread = None
        conn = db.get_connection(self.db_path)
        try:
            bread = dict(repository.get_product(
                conn,
                conn.execute(
                    "SELECT id FROM products WHERE code = 'bread'"
                ).fetchone()["id"],
            ))
        finally:
            conn.close()
        ok, message = self.game.buy(bread["id"], 1, bread["buy_price"])
        self.assertTrue(ok, message)
        conn = db.get_connection(self.db_path)
        try:
            source = conn.execute(
                "SELECT source FROM purchases ORDER BY id DESC LIMIT 1"
            ).fetchone()["source"]
        finally:
            conn.close()
        self.assertEqual(source, "player")


if __name__ == "__main__":
    unittest.main()
