"""Бизнес-логика игры: закупка, продажа дня, этапы, вывод денег,
автозаказ, журнал операций, сбросы и данные для интерфейса.

Сервис GameService — единственная точка входа в игровые операции.
Он работает с базой через backend/repository.py и не знает ничего
о HTTP и HTML: поэтому его легко тестировать (см. tests/test_game.py).
"""

import random
from contextlib import closing
from pathlib import Path

from . import adaptation, config, db, formatting, repository


def expected_demand(product, flow_mult, flow_pct, demand_pct):
    """Ожидаемый спрос на товар за день, шт. (без случайного разброса).

    Спрос = базовый спрос × поток этапа × адаптация потока ×
             адаптация спроса на товар × множитель цены.
    """
    return (
        float(product["base_demand"])
        * flow_mult
        * (1.0 + flow_pct / 100.0)
        * (1.0 + demand_pct / 100.0)
        * adaptation.price_factor(product)
    )


def detect_stage(balance, units_sold):
    """Определяет этап бизнеса по двум условиям: деньги и проданные штуки.

    Этап повышается только когда выполнены ОБА условия. Возвращается
    максимальный этап, условия которого выполнены.
    """
    stage = config.START_STAGE
    for item in config.STAGES:
        if balance >= item["min_balance"] and units_sold >= item["min_units_sold"]:
            stage = item["stage"]
    return stage


def insufficient_funds(needed, balance):
    """Единый текст ошибки о нехватке денег (одинаков для всех операций)."""
    return (
        f"Недостаточно средств: нужно {formatting.fmt_money(needed)}, "
        f"есть {formatting.fmt_money(balance)}."
    )


def _as_int(value, default=0):
    """Аккуратно приводит значение к целому: '' и мусор → default."""
    try:
        return int(str(value).strip().replace(",", ".").split(".")[0])
    except (TypeError, ValueError, AttributeError):
        return default


def _share(value, base, target):
    """Прогресс от base к target в процентах (0…100)."""
    span = float(target) - float(base)
    if span <= 0:
        return 100.0
    percent = (float(value) - float(base)) / span * 100.0
    return max(0.0, min(100.0, percent))


# Подписи типов операций для журнала на странице /history
OPERATION_KINDS = {
    "purchase": "Закупка",
    "sale": "Продажа",
    "withdraw": "Вывод денег",
}

OPERATION_CSS = {
    "purchase": "badge--neutral",
    "sale": "badge--up",
    "withdraw": "badge--down",
}


class GameService:
    """Игровые операции поверх SQLite."""

    def __init__(self, db_path=None, seed=None):
        if db_path:
            self.db_path = Path(db_path)
        else:
            self.db_path = config.DB_PATH
        # seed нужен только для тестов: с ним «случайность» воспроизводима
        if seed is None and config.RANDOM_SEED:
            seed = int(config.RANDOM_SEED)
        self.random = random.Random(seed)

    # --- служебное ---------------------------------------------------------

    def _connect(self):
        """Открывает соединение и гарантирует, что схема уже создана."""
        conn = db.get_connection(self.db_path)
        db.init_db(conn)
        return conn

    def init_storage(self):
        """Создаёт базу при первом запуске приложения."""
        with closing(self._connect()):
            pass

    # --- закупка -----------------------------------------------------------

    def buy(self, product_id, qty, unit_price):
        """Закупка товара игроком.

        Возвращает пару (успех: bool, сообщение: str).
        """
        try:
            product_id = int(product_id)
            qty = int(qty)
            unit_price = round(float(str(unit_price).replace(",", ".")), 2)
        except (TypeError, ValueError):
            return False, "Проверьте ввод: количество и цена должны быть числами."

        if qty <= 0:
            return False, "Количество должно быть больше нуля."
        if unit_price <= 0:
            return False, "Цена закупки должна быть больше нуля."

        with closing(self._connect()) as conn:
            ok, message = self._buy_in_conn(
                conn, product_id, qty, unit_price,
                source="player", apply_adaptation=True,
            )
            if ok:
                conn.commit()
        return ok, message

    def _buy_in_conn(self, conn, product_id, qty, unit_price,
                     source="player", apply_adaptation=True):
        """Внутренняя закупка: один код и для игрока, и для автозаказа.

        Коммит делает вызывающая сторона — так автозаказ выполняется
        в той же транзакции, что и закрытие дня.
        """
        state = repository.get_state(conn)
        product = repository.get_product(conn, product_id)
        if product is None:
            return False, "Такого товара нет в справочнике."

        if int(product["min_stage"]) > int(state["stage"]):
            stage = config.find_stage(int(product["min_stage"]))
            stage_name = stage["name"] if stage else "следующем этапе"
            return False, (
                f"Товар «{product['name']}» откроется на этапе «{stage_name}»."
            )

        # Поставщик не готов работать в минус по цене
        min_price = round(
            float(product["buy_price"]) * (1 - config.MIN_BUY_PRICE_DEVIATION), 2
        )
        if unit_price < min_price:
            return False, (
                f"Поставщик отказал: минимальная цена закупки «{product['name']}» — "
                f"{formatting.fmt_money(min_price)}."
            )

        total = round(qty * unit_price, 2)
        balance = float(state["balance"])
        if total > balance + 1e-9:
            return False, insufficient_funds(total, balance)

        # Средняя себестоимость остатка (взвешенная по количеству)
        new_stock = int(product["stock"]) + qty
        new_avg_cost = round(
            (int(product["stock"]) * float(product["avg_cost"]) + qty * unit_price)
            / new_stock,
            2,
        )

        repository.update_product(
            conn, product_id, stock=new_stock, avg_cost=new_avg_cost
        )
        repository.update_state(conn, balance=round(balance - total, 2))
        repository.insert_purchase(
            conn,
            day=int(state["day"]),
            product_id=product_id,
            qty=qty,
            unit_price=unit_price,
            total=total,
            source=source,
        )

        adaptation_note = None
        if apply_adaptation:
            # Адаптация: серия закупок игрока повышает спрос на товар
            fresh = repository.get_product(conn, product_id)  # свежие данные
            adaptation_note = adaptation.apply_purchase_adaptation(
                conn, fresh, int(state["day"])
            )

        message = (
            f"Закуплено {qty} шт. «{product['name']}» по "
            f"{formatting.fmt_money(unit_price)} "
            f"(итого {formatting.fmt_money(total)}, остаток {new_stock} шт.)."
        )
        if adaptation_note:
            message += " " + adaptation_note
        return True, message

    # --- цена продажи ------------------------------------------------------

    def set_sell_price(self, product_id, price):
        """Игрок меняет цену продажи — это влияет на спрос (эластичность)."""
        try:
            product_id = int(product_id)
            price = round(float(str(price).replace(",", ".")), 2)
        except (TypeError, ValueError):
            return False, "Проверьте ввод: цена должна быть числом."
        if price <= 0:
            return False, "Цена продажи должна быть больше нуля."

        with closing(self._connect()) as conn:
            product = repository.get_product(conn, product_id)
            if product is None:
                return False, "Такого товара нет в справочнике."
            repository.update_product(conn, product_id, sell_price=price)
            conn.commit()
            product = repository.get_product(conn, product_id)

        factor_pct = adaptation.price_factor_pct(product)
        return True, (
            f"Цена «{product['name']}» теперь {formatting.fmt_money(price)}. "
            f"Спрос из-за цены: {formatting.fmt_pct(factor_pct)}."
        )

    # --- «Продать день» ----------------------------------------------------

    def sell_day(self):
        """Симулирует один торговый день. Возвращает (успех, сообщение)."""
        with closing(self._connect()) as conn:
            state = repository.get_state(conn)
            played_day = int(state["day"])
            old_stage = int(state["stage"])
            stage_info = config.find_stage(old_stage) or config.STAGES[0]
            flow_pct = float(state["customer_flow_pct"])
            products = repository.get_products(conn, old_stage)

            revenue_total = 0.0
            cogs_total = 0.0
            units_sold = 0
            demand_total = 0
            lost_total = 0

            for product in products:
                demand_boost = adaptation.demand_pct(conn, product)
                expected = expected_demand(
                    product, stage_info["flow_mult"], flow_pct, demand_boost
                )
                noise = self.random.uniform(
                    config.DEMAND_NOISE_LOW, config.DEMAND_NOISE_HIGH
                )
                wanted = max(0, int(round(expected * noise)))
                stock = int(product["stock"])
                sold = min(stock, wanted)
                lost = wanted - sold
                revenue = round(sold * float(product["sell_price"]), 2)
                cogs = round(sold * float(product["avg_cost"]), 2)

                if sold > 0:
                    repository.update_product(conn, product["id"], stock=stock - sold)
                    repository.insert_sale(
                        conn, played_day, product["id"], sold,
                        float(product["sell_price"]), revenue, cogs,
                    )

                revenue_total += revenue
                cogs_total += cogs
                units_sold += sold
                demand_total += wanted
                lost_total += lost

            revenue_total = round(revenue_total, 2)
            cogs_total = round(cogs_total, 2)
            profit = round(revenue_total - cogs_total, 2)
            balance_after = round(float(state["balance"]) + revenue_total, 2)
            # Второе условие этапа — сколько штук продано за всю партию
            units_total = repository.get_units_sold_total(conn) + units_sold

            # 1. Адаптация считается по дню, который только что прожили
            adapt_messages = adaptation.apply_day_adaptation(
                conn, state, products, lost_total, profit
            )

            # 2. Наступает новый день: баланс и этап (этап не понижается)
            new_stage = max(old_stage, detect_stage(balance_after, units_total))
            repository.update_state(
                conn, day=played_day + 1, balance=balance_after,
                stage=new_stage, level=new_stage,
            )

            # 3. Автозаказ в конце дня: полки пополняются сами
            auto_messages, _auto_spent = self._run_auto_order(conn)
            final_balance = float(repository.get_state(conn)["balance"])

            note = None
            if new_stage > old_stage:
                new_info = config.find_stage(new_stage)
                note = f"Этап повышен до «{new_info['name']}»"

            repository.insert_day_log(
                conn, played_day, revenue_total, cogs_total, profit, units_sold,
                demand_total, lost_total, final_balance, new_stage, note,
            )
            conn.commit()

        customers = int(
            round(
                config.BASE_CUSTOMERS
                * stage_info["flow_mult"]
                * (1 + flow_pct / 100.0)
            )
        )
        message = (
            f"День {played_day} закрыт. Покупателей: {customers}. "
            f"Продано {units_sold} шт. на {formatting.fmt_money(revenue_total)}, "
            f"себестоимость {formatting.fmt_money(cogs_total)}, "
            f"прибыль {formatting.fmt_money(profit)}."
        )
        if profit < 0:
            message += " День ушёл в минус: проверьте цены и закупки."
        if lost_total > 0:
            message += (
                f" Дефицит: {lost_total} шт. покупатели не нашли на полках."
            )
        if new_stage > old_stage:
            new_info = config.find_stage(new_stage)
            message += (
                f" Новый этап: «{new_info['name']}» — {new_info['description']}"
            )
        if auto_messages:
            message += " " + " ".join(auto_messages)
        if adapt_messages:
            message += " " + " ".join(adapt_messages)
        return True, message

    def simulate_days(self, days=config.BULK_DAYS):
        """Проживает несколько дней подряд — кнопка «Сгенерировать 5 дней»."""
        try:
            days = int(days)
        except (TypeError, ValueError):
            return False, "Проверьте ввод: количество дней должно быть числом."
        if days < 1:
            return False, "Количество дней должно быть больше нуля."
        if days > config.BULK_DAYS_MAX:
            return False, (
                f"За один раз можно прожить не больше {config.BULK_DAYS_MAX} дней."
            )

        with closing(self._connect()) as conn:
            start_day = int(repository.get_state(conn)["day"])
            auto_before = repository.get_auto_spent(conn)

        for _ in range(days):
            ok, message = self.sell_day()
            if not ok:
                return False, message

        with closing(self._connect()) as conn:
            rows = [
                row for row in repository.get_day_logs(conn, days)
                if int(row["day"]) >= start_day
            ]
            state = repository.get_state(conn)
            auto_after = repository.get_auto_spent(conn)

        if not rows:
            return False, "Не удалось прожить дни: история дней пуста."

        revenue = round(sum(float(row["revenue"]) for row in rows), 2)
        profit = round(sum(float(row["profit"]) for row in rows), 2)
        units = sum(int(row["units_sold"]) for row in rows)
        lost = sum(int(row["lost_units"]) for row in rows)
        first_day = min(int(row["day"]) for row in rows)
        last_day = max(int(row["day"]) for row in rows)

        message = (
            f"Сгенерировано дней: {len(rows)} (дни {first_day}–{last_day}). "
            f"Выручка {formatting.fmt_money(revenue)}, "
            f"прибыль {formatting.fmt_money(profit)}, "
            f"продано {units} шт., дефицит {lost} шт."
        )
        stage = config.find_stage(int(state["stage"]))
        if stage:
            message += f" Текущий этап: «{stage['name']}»."
        auto_spent = round(auto_after - auto_before, 2)
        if auto_spent > 0:
            message += f" Автозаказ потратил {formatting.fmt_money(auto_spent)}."
        notes = [row["note"] for row in rows if row["note"]]
        if notes:
            message += " " + ". ".join(notes) + "."
        return True, message

    # --- вывод денег -------------------------------------------------------

    def withdraw(self, amount):
        """Игрок забирает деньги из кассы магазина себе.

        Разрешена любая сумма в пределах текущего баланса.
        """
        try:
            amount = round(float(str(amount).replace(",", ".").replace(" ", "")), 2)
        except (TypeError, ValueError):
            return False, "Проверьте ввод: сумма должна быть числом."

        if amount <= 0:
            return False, "Сумма вывода должна быть больше нуля."

        with closing(self._connect()) as conn:
            state = repository.get_state(conn)
            balance = float(state["balance"])
            if amount > balance + 1e-9:
                return False, insufficient_funds(amount, balance)

            new_balance = round(balance - amount, 2)
            withdrawn_total = round(float(state["player_withdrawn"]) + amount, 2)
            repository.update_state(
                conn, balance=new_balance, player_withdrawn=withdrawn_total
            )
            repository.insert_withdrawal(conn, int(state["day"]), amount, new_balance)
            conn.commit()

        return True, (
            f"Вы забрали {formatting.fmt_money(amount)}. "
            f"В кассе магазина осталось {formatting.fmt_money(new_balance)}, "
            f"всего выведено за партию {formatting.fmt_money(withdrawn_total)}."
        )


    # --- автозаказ ---------------------------------------------------------

    def get_auto_order(self):
        """Текущая настройка автозаказа (словарь для интерфейса и тестов)."""
        with closing(self._connect()) as conn:
            return self._read_auto_order(conn)

    @staticmethod
    def _read_auto_order(conn):
        """Читает настройки автозаказа из таблицы settings."""
        enabled = repository.get_setting(
            conn, "auto_order_enabled",
            "1" if config.AUTO_ORDER_DEFAULT_ENABLED else "0",
        ) == "1"
        threshold = _as_int(
            repository.get_setting(conn, "auto_order_threshold"),
            config.AUTO_ORDER_DEFAULT_THRESHOLD,
        )
        qty = _as_int(
            repository.get_setting(conn, "auto_order_qty"),
            config.AUTO_ORDER_DEFAULT_QTY,
        )
        return {"enabled": enabled, "threshold": threshold, "qty": qty}

    def save_auto_order(self, enabled, threshold, qty):
        """Сохраняет настройку «если остаток < порога, закупить N штук».

        Настройка одна на все товары: порог и количество штук.
        """
        threshold = _as_int(threshold, None)
        qty = _as_int(qty, None)
        if threshold is None or qty is None:
            return False, "Проверьте ввод: порог и количество — целые числа."
        if threshold < 1:
            return False, "Порог остатка должен быть не меньше 1 шт."
        if qty < 1 or qty > config.AUTO_ORDER_MAX_QTY:
            return False, (
                f"Количество для автозаказа — от 1 до {config.AUTO_ORDER_MAX_QTY} шт."
            )

        enabled = bool(enabled)
        with closing(self._connect()) as conn:
            repository.set_setting(conn, "auto_order_enabled", "1" if enabled else "0")
            repository.set_setting(conn, "auto_order_threshold", threshold)
            repository.set_setting(conn, "auto_order_qty", qty)
            conn.commit()

        if enabled:
            return True, (
                f"Автозаказ включён: если остаток товара меньше {threshold} шт., "
                f"в конце дня закупаем {qty} шт. по базовой цене поставщика."
            )
        return True, "Автозаказ выключен: закупки снова только вручную."

    def _run_auto_order(self, conn):
        """Автозаказ в конце дня. Возвращает (сообщения, потрачено денег)."""
        settings = self._read_auto_order(conn)
        if not settings["enabled"]:
            return [], 0.0

        state = repository.get_state(conn)
        products = repository.get_products(conn, int(state["stage"]))
        messages = []
        spent = 0.0
        for product in products:
            if int(product["stock"]) >= settings["threshold"]:
                continue
            price = float(product["buy_price"])
            ok, message = self._buy_in_conn(
                conn, product["id"], settings["qty"], price,
                source="auto", apply_adaptation=False,
            )
            if not ok:
                messages.append(f"Автозаказ «{product['name']}» не выполнен: {message}")
                continue
            total = round(settings["qty"] * price, 2)
            spent = round(spent + total, 2)
            messages.append(
                f"Автозаказ: {settings['qty']} шт. «{product['name']}» "
                f"на {formatting.fmt_money(total)}."
            )
        return messages, spent

    # --- сбросы ------------------------------------------------------------

    def reset_progress(self):
        """Полный сброс партии."""
        with closing(self._connect()) as conn:
            repository.reset_progress(conn)
            conn.commit()
        stage = config.find_stage(config.START_STAGE)
        stage_name = stage["name"] if stage else "—"
        return True, (
            "Прогресс сброшен: снова день 1, баланс "
            f"{formatting.fmt_money(config.START_BALANCE)}, этап «{stage_name}». "
            "Выведенные деньги и параметры адаптации тоже обнулены."
        )

    def reset_adaptation(self):
        """Сброс только параметров адаптации (прогресс остаётся)."""
        with closing(self._connect()) as conn:
            repository.reset_adaptation(conn)
            conn.commit()
        return True, (
            "Параметры адаптации сброшены: спрос и поток покупателей вернулись "
            "к базовым значениям. Баланс, склад и история дней сохранены."
        )

    # --- сверка и журнал операций ------------------------------------------

    @staticmethod
    def _check_view(state, totals):
        """Расчёт сверки: баланс = старт − закупки + выручка − вывод денег."""
        start = round(float(config.START_BALANCE), 2)
        purchases = round(float(totals["purchases"]), 2)
        revenue = round(float(totals["revenue"]), 2)
        cogs = round(float(totals["cogs"]), 2)
        withdrawn = round(float(totals["withdrawn"]), 2)
        expected = round(start - purchases + revenue - withdrawn, 2)
        balance = round(float(state["balance"]), 2)
        diff = round(balance - expected, 2)
        return {
            "start_text": formatting.fmt_money(start),
            "purchases_text": formatting.fmt_money(purchases),
            "revenue_text": formatting.fmt_money(revenue),
            "cogs_text": formatting.fmt_money(cogs),
            "profit_text": formatting.fmt_money(revenue - cogs),
            "withdrawn_text": formatting.fmt_money(withdrawn),
            "expected_text": formatting.fmt_money(expected),
            "balance_text": formatting.fmt_money(balance),
            "diff_text": formatting.fmt_money(diff),
            "units_sold_text": formatting.fmt_int(totals["units_sold"]) + " шт.",
            "is_ok": abs(diff) < 0.01,
        }

    def check_balance(self):
        """Сверяет баланс с суммой всех операций. Возвращает (успех, текст)."""
        with closing(self._connect()) as conn:
            view = self._check_view(
                repository.get_state(conn), repository.get_money_totals(conn)
            )

        formula = (
            f"{view['start_text']} (старт) − {view['purchases_text']} (закупки) "
            f"+ {view['revenue_text']} (выручка) "
            f"− {view['withdrawn_text']} (выведено)"
        )
        if view["is_ok"]:
            return True, (
                f"Сверка сошлась: {formula} = {view['balance_text']}. "
                "Все операции учтены в балансе."
            )
        return False, (
            f"Расхождение {view['diff_text']}: {formula} = {view['expected_text']}, "
            f"а баланс в игре {view['balance_text']}."
        )

    def get_history_page(self, kind="all", product_id=None):
        """Данные страницы /history: журнал операций, фильтры, итоги, сверка."""
        kind = kind if kind in OPERATION_KINDS else "all"
        product_id = _as_int(product_id, None)
        if product_id is not None and product_id <= 0:
            product_id = None

        with closing(self._connect()) as conn:
            state = repository.get_state(conn)
            products_all = repository.get_all_products(conn)
            rows = repository.get_operations(
                conn, kind=kind, product_id=product_id,
                limit=config.HISTORY_OPERATIONS_LIMIT,
            )
            matched = repository.count_operations(
                conn, kind=kind, product_id=product_id
            )
            totals = repository.get_money_totals(conn)
            view = self._check_view(state, totals)

        operations = []
        for row in rows:
            qty = row["qty"]
            unit_price = row["unit_price"]
            operations.append({
                "day": int(row["day"]),
                "kind": row["kind"],
                "kind_text": OPERATION_KINDS.get(row["kind"], row["kind"]),
                "kind_css": OPERATION_CSS.get(row["kind"], "badge--neutral"),
                "product_name": row["product_name"] or "—",
                "qty_text": f"{int(qty)} шт." if qty is not None else "—",
                "unit_price_text": (
                    formatting.fmt_money(unit_price) if unit_price is not None else "—"
                ),
                "amount_text": formatting.fmt_money(row["amount"]),
                "source_text": "автозаказ" if row["source"] == "auto" else "игрок",
                "is_auto": row["source"] == "auto",
                "created_at": row["created_at"],
            })

        return {
            "state": {
                "day": int(state["day"]),
                "balance_text": formatting.fmt_money(state["balance"]),
                "player_withdrawn_text": formatting.fmt_money(
                    state["player_withdrawn"]
                ),
            },
            "filter": {
                "kind": kind,
                "product_id": product_id,
                "kinds": [
                    {"value": "all", "title": "Все операции"},
                    {"value": "purchase", "title": "Закупки"},
                    {"value": "sale", "title": "Продажи"},
                    {"value": "withdraw", "title": "Вывод денег"},
                ],
                "products": [
                    {"id": int(item["id"]), "name": item["name"]}
                    for item in products_all
                ],
                "is_filtered": kind != "all" or product_id is not None,
            },
            "operations": operations,
            "shown": len(operations),
            "matched": matched,
            "limit": config.HISTORY_OPERATIONS_LIMIT,
            "check": view,
        }

    # --- данные для интерфейса --------------------------------------------

    def get_dashboard(self):
        """Собирает всё, что нужно главной странице (словарь для шаблона)."""
        with closing(self._connect()) as conn:
            state = repository.get_state(conn)
            stage = config.find_stage(int(state["stage"])) or config.STAGES[0]
            following = config.next_stage(int(state["stage"]))
            flow_pct = float(state["customer_flow_pct"])
            products_all = repository.get_all_products(conn)
            params = {
                row["code"]: row for row in repository.get_adaptation_params(conn)
            }
            history_rows = repository.get_day_logs(conn, config.HISTORY_DAYS)
            units_total = repository.get_units_sold_total(conn)
            auto_settings = self._read_auto_order(conn)
            auto_rows = repository.get_auto_purchases(
                conn, config.AUTO_ORDER_LOG_LIMIT
            )

            products = []
            locked_products = []
            demand_badges = []

            for product in products_all:
                is_open = int(product["min_stage"]) <= int(state["stage"])
                param = params.get(adaptation.demand_param_code(product))
                boost = float(param["value_pct"]) if param else 0.0
                forecast = int(round(expected_demand(
                    product, stage["flow_mult"], flow_pct, boost
                )))
                locked_stage = config.find_stage(int(product["min_stage"]))
                item = {
                    "id": product["id"],
                    "code": product["code"],
                    "name": product["name"],
                    "stock": int(product["stock"]),
                    "buy_price": float(product["buy_price"]),
                    "buy_price_text": formatting.fmt_money(product["buy_price"]),
                    "base_sell_price_text": formatting.fmt_money(
                        product["base_sell_price"]
                    ),
                    "sell_price": f"{float(product['sell_price']):.2f}",
                    "avg_cost_text": formatting.fmt_money(product["avg_cost"]),
                    "margin_text": formatting.fmt_money(
                        float(product["sell_price"]) - float(product["avg_cost"])
                    ),
                    "demand_pct": boost,
                    "demand_text": formatting.fmt_pct(boost),
                    "demand_css": formatting.pct_class(boost),
                    "demand_note": param["note"] if param else "",
                    "forecast": forecast,
                    "price_hint": adaptation.price_hint(product),
                    "price_ratio_pct": adaptation.price_ratio_pct(product),
                    "is_open": is_open,
                    "stage_name": locked_stage["name"] if locked_stage else "",
                }
                if is_open:
                    products.append(item)
                    demand_badges.append({
                        "name": "Спрос на «" + product["name"] + "»",
                        "value_text": formatting.fmt_pct(boost),
                        "css": formatting.pct_class(boost),
                        "note": item["demand_note"],
                    })
                else:
                    locked_products.append(item)

            flow_param = params.get(adaptation.FLOW_CODE)
            state_view = {
                "day": int(state["day"]),
                "balance": float(state["balance"]),
                "balance_text": formatting.fmt_money(state["balance"]),
                "stage": int(state["stage"]),
                "stage_name": stage["name"],
                "stage_description": stage["description"],
                "stage_flow_mult": stage["flow_mult"],
                "units_sold_total": units_total,
                "units_sold_text": formatting.fmt_int(units_total) + " шт.",
                "player_withdrawn": float(state["player_withdrawn"]),
                "player_withdrawn_text": formatting.fmt_money(
                    state["player_withdrawn"]
                ),
                "flow_pct": flow_pct,
                "flow_text": formatting.fmt_pct(flow_pct),
                "flow_css": formatting.pct_class(flow_pct),
                "customers_forecast": int(round(
                    config.BASE_CUSTOMERS * stage["flow_mult"] * (1 + flow_pct / 100.0)
                )),
            }

            # Прогресс до следующего этапа: два условия одновременно
            progress = {
                "has_next": False,
                "next_stage": None,
                "next_stage_name": "",
                "percent": 100.0,
                "conditions": [],
            }
            if following:
                money_share = _share(
                    float(state["balance"]),
                    float(stage["min_balance"]),
                    float(following["min_balance"]),
                )
                units_share = _share(
                    units_total,
                    int(stage["min_units_sold"]),
                    int(following["min_units_sold"]),
                )
                money_left = max(
                    0.0, float(following["min_balance"]) - float(state["balance"])
                )
                units_left = max(
                    0, int(following["min_units_sold"]) - units_total
                )
                progress = {
                    "has_next": True,
                    "next_stage": following["stage"],
                    "next_stage_name": following["name"],
                    "percent": round(min(money_share, units_share), 1),
                    "conditions": [
                        {
                            "title": "Деньги на балансе",
                            "have_text": formatting.fmt_money(state["balance"]),
                            "need_text": formatting.fmt_money(
                                following["min_balance"]
                            ),
                            "percent": round(money_share, 1),
                            "is_done": float(state["balance"]) >= float(
                                following["min_balance"]
                            ),
                            "left_text": (
                                "выполнено"
                                if money_left <= 0
                                else "не хватает "
                                + formatting.fmt_money(money_left)
                            ),
                        },
                        {
                            "title": "Продано товаров",
                            "have_text": formatting.fmt_int(units_total) + " шт.",
                            "need_text": formatting.fmt_int(
                                following["min_units_sold"]
                            ) + " шт.",
                            "percent": round(units_share, 1),
                            "is_done": units_total >= int(
                                following["min_units_sold"]
                            ),
                            "left_text": (
                                "выполнено"
                                if units_left <= 0
                                else "осталось "
                                + formatting.fmt_int(units_left)
                                + " шт."
                            ),
                        },
                    ],
                }

            automation = {
                "enabled": auto_settings["enabled"],
                "threshold": auto_settings["threshold"],
                "qty": auto_settings["qty"],
                "rule_text": (
                    f"Если остаток меньше {auto_settings['threshold']} шт. — "
                    f"в конце дня закупаем {auto_settings['qty']} шт. "
                    "по базовой цене поставщика."
                ),
                "log": [
                    {
                        "day": int(row["day"]),
                        "product_name": row["product_name"],
                        "qty_text": f"{int(row['qty'])} шт.",
                        "total_text": formatting.fmt_money(row["total"]),
                    }
                    for row in auto_rows
                ],
            }

        history = []
        for row in history_rows:
            log_stage = config.find_stage(int(row["stage_after"]))
            history.append({
                "day": int(row["day"]),
                "revenue_text": formatting.fmt_money(row["revenue"]),
                "profit_text": formatting.fmt_money(row["profit"]),
                "is_negative": float(row["profit"]) < 0,
                "units_sold": int(row["units_sold"]),
                "lost_units": int(row["lost_units"]),
                "balance_text": formatting.fmt_money(row["balance_after"]),
                "stage_name": log_stage["name"] if log_stage else "",
                "note": row["note"] or "",
            })

        return {
            "state": state_view,
            "progress": progress,
            "products": products,
            "locked_products": locked_products,
            "adaptation": {
                "flow": {
                    "name": "Поток покупателей",
                    "value_text": state_view["flow_text"],
                    "css": state_view["flow_css"],
                    "note": flow_param["note"] if flow_param else "",
                },
                "demand": demand_badges,
            },
            "history": history,
            "automation": automation,
            "stage_unlocks": stage["unlocks"],
            "next_stage_unlocks": following["unlocks"] if following else [],
            "stages": [
                {
                    "stage": item["stage"],
                    "name": item["name"],
                    "min_balance_text": formatting.fmt_money(item["min_balance"]),
                    "min_units_text": formatting.fmt_int(item["min_units_sold"]) + " шт.",
                    "description": item["description"],
                }
                for item in config.STAGES
            ],
        }
