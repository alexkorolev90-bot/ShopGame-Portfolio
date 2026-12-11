"""Репозиторий: все SQL-запросы к базе собраны здесь.

Бизнес-логика (backend/game.py) не пишет SQL напрямую — она вызывает
функции этого модуля. Так проще менять схему и тестировать логику.
"""

from . import config, db


# --- Состояние игры ---------------------------------------------------------

def get_state(conn):
    """Возвращает строку состояния игры (день, баланс, этап, поток)."""
    return conn.execute("SELECT * FROM game_state WHERE id = 1").fetchone()


def update_state(conn, **fields):
    """Обновляет разрешённые поля состояния игры."""
    allowed = {"day", "balance", "stage", "level", "player_withdrawn",
               "customer_flow_pct"}
    to_set = {key: value for key, value in fields.items() if key in allowed}
    if not to_set:
        return
    to_set["updated_at"] = db.now_text()
    columns = ", ".join(f"{name} = ?" for name in to_set)
    values = list(to_set.values())
    conn.execute(f"UPDATE game_state SET {columns} WHERE id = 1", values)


# --- Товары ----------------------------------------------------------------

def get_all_products(conn):
    """Все товары из справочника."""
    return conn.execute("SELECT * FROM products ORDER BY min_stage, id").fetchall()


def get_products(conn, max_stage):
    """Товары, доступные на текущем этапе бизнеса."""
    return conn.execute(
        """SELECT * FROM products
            WHERE min_stage <= ? AND is_active = 1
            ORDER BY min_stage, id""",
        (max_stage,),
    ).fetchall()


def get_product(conn, product_id):
    """Один товар по идентификатору."""
    return conn.execute(
        "SELECT * FROM products WHERE id = ?", (product_id,)
    ).fetchone()


def update_product(conn, product_id, **fields):
    """Обновляет разрешённые поля товара."""
    allowed = {"sell_price", "avg_cost", "stock", "is_active"}
    to_set = {key: value for key, value in fields.items() if key in allowed}
    if not to_set:
        return
    columns = ", ".join(f"{name} = ?" for name in to_set)
    values = list(to_set.values()) + [product_id]
    conn.execute(f"UPDATE products SET {columns} WHERE id = ?", values)


# --- Закупки ---------------------------------------------------------------

def insert_purchase(conn, day, product_id, qty, unit_price, total, source="player"):
    """Пишет строку в историю закупок.

    source = 'player' — закупил игрок, 'auto' — сработал автозаказ.
    """
    conn.execute(
        """INSERT INTO purchases
           (day, product_id, qty, unit_price, total, source, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (day, product_id, qty, unit_price, total, source, db.now_text()),
    )


def get_purchase_days(conn, product_id, limit=60):
    """Уникальные дни, в которые закупали товар (от новых к старым)."""
    return conn.execute(
        """SELECT DISTINCT day FROM purchases
            WHERE product_id = ?
            ORDER BY day DESC
            LIMIT ?""",
        (product_id, limit),
    ).fetchall()


def get_auto_purchases(conn, limit=5):
    """Последние закупки, сделанные автозаказом (для интерфейса и лога)."""
    return conn.execute(
        """SELECT purchases.*, products.name AS product_name
             FROM purchases
             JOIN products ON products.id = purchases.product_id
            WHERE purchases.source = 'auto'
            ORDER BY purchases.id DESC
            LIMIT ?""",
        (limit,),
    ).fetchall()


def get_auto_spent(conn, from_day=None):
    """Сколько денег потратил автозаказ (можно — начиная с указанного дня)."""
    if from_day is None:
        row = conn.execute(
            "SELECT COALESCE(SUM(total), 0) AS total FROM purchases"
            " WHERE source = 'auto'"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COALESCE(SUM(total), 0) AS total FROM purchases"
            " WHERE source = 'auto' AND day >= ?",
            (int(from_day),),
        ).fetchone()
    return float(row["total"])


# --- Продажи и итоги дня ---------------------------------------------------

def insert_sale(conn, day, product_id, qty, unit_price, revenue, cogs):
    """Пишет строку в историю продаж."""
    conn.execute(
        """INSERT INTO sales (day, product_id, qty, unit_price, revenue, cogs, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (day, product_id, qty, unit_price, revenue, cogs, db.now_text()),
    )


def insert_day_log(conn, day, revenue, cogs, profit, units_sold,
                   demand_total, lost_units, balance_after, stage_after, note):
    """Сохраняет итог прожитого дня."""
    conn.execute(
        """INSERT INTO day_log
           (day, revenue, cogs, profit, units_sold, demand_total, lost_units,
            balance_after, stage_after, note, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (day, revenue, cogs, profit, units_sold, demand_total, lost_units,
         balance_after, stage_after, note, db.now_text()),
    )


def get_day_logs(conn, limit=10):
    """Последние прожитые дни (новые сверху)."""
    return conn.execute(
        "SELECT * FROM day_log ORDER BY day DESC LIMIT ?", (limit,)
    ).fetchall()


def get_units_sold_total(conn):
    """Сколько штук товара продано за всю партию (второе условие этапа)."""
    row = conn.execute(
        "SELECT COALESCE(SUM(units_sold), 0) AS total FROM day_log"
    ).fetchone()
    return int(row["total"])


# --- Вывод денег (прибыль себе) --------------------------------------------

def insert_withdrawal(conn, day, amount, balance_after):
    """Записывает факт вывода денег из кассы магазина."""
    conn.execute(
        """INSERT INTO withdrawals (day, amount, balance_after, created_at)
           VALUES (?, ?, ?, ?)""",
        (day, amount, balance_after, db.now_text()),
    )


def get_withdrawals(conn, limit=20):
    """История выводов денег (новые сверху)."""
    return conn.execute(
        "SELECT * FROM withdrawals ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


# --- Единый журнал операций (страница /history) ----------------------------

# Закупки, продажи и выводы денег приводятся к одному набору колонок,
# чтобы страница истории могла показать их одной таблицей.
OPERATIONS_SQL = """
SELECT 'purchase'  AS kind,
       purchases.day       AS day,
       purchases.product_id AS product_id,
       products.name       AS product_name,
       purchases.qty       AS qty,
       purchases.unit_price AS unit_price,
       purchases.total     AS amount,
       purchases.source    AS source,
       purchases.created_at AS created_at
  FROM purchases JOIN products ON products.id = purchases.product_id
UNION ALL
SELECT 'sale', sales.day, sales.product_id, products.name, sales.qty,
       sales.unit_price, sales.revenue, 'player', sales.created_at
  FROM sales JOIN products ON products.id = sales.product_id
UNION ALL
SELECT 'withdraw', withdrawals.day, NULL, NULL, NULL, NULL,
       withdrawals.amount, 'player', withdrawals.created_at
  FROM withdrawals
"""


def _operations_filter(kind, product_id):
    """WHERE-условие и параметры для фильтров журнала операций."""
    where = []
    params = []
    if kind in ("purchase", "sale"):
        where.append("kind = ?")
        params.append(kind)
    elif kind == "withdraw":
        where.append("kind = ?")
        params.append(kind)
    if product_id:
        where.append("product_id = ?")
        params.append(int(product_id))
    sql = (" WHERE " + " AND ".join(where)) if where else ""
    return sql, params


def get_operations(conn, kind="all", product_id=None, limit=100):
    """Журнал операций с фильтрами: тип операции и конкретный товар."""
    cond, params = _operations_filter(kind, product_id)
    sql = (
        f"SELECT * FROM ({OPERATIONS_SQL}) AS operations{cond}"
        " ORDER BY day DESC, created_at DESC, kind"
        " LIMIT ?"
    )
    return conn.execute(sql, params + [int(limit)]).fetchall()


def count_operations(conn, kind="all", product_id=None):
    """Сколько всего операций подходит под фильтр (для подписи «N из M»)."""
    cond, params = _operations_filter(kind, product_id)
    sql = f"SELECT COUNT(*) AS total FROM ({OPERATIONS_SQL}) AS operations{cond}"
    return int(conn.execute(sql, params).fetchone()["total"])


def get_money_totals(conn):
    """Суммы по всем операциям партии — для сверки баланса."""
    return conn.execute(
        """SELECT
             (SELECT COALESCE(SUM(total), 0)     FROM purchases)   AS purchases,
             (SELECT COALESCE(SUM(revenue), 0)   FROM sales)       AS revenue,
             (SELECT COALESCE(SUM(cogs), 0)      FROM sales)       AS cogs,
             (SELECT COALESCE(SUM(amount), 0)    FROM withdrawals) AS withdrawn,
             (SELECT COALESCE(SUM(units_sold),0) FROM day_log)     AS units_sold
        """
    ).fetchone()


# --- Параметры адаптации ---------------------------------------------------

def get_adaptation_params(conn, prefix=None):
    """Список параметров адаптации; prefix = 'demand_' вернёт только спрос."""
    if prefix:
        return conn.execute(
            "SELECT * FROM adaptation_params WHERE code LIKE ? ORDER BY id",
            (prefix + "%",),
        ).fetchall()
    return conn.execute("SELECT * FROM adaptation_params ORDER BY id").fetchall()


def get_adaptation_param(conn, code):
    """Один параметр адаптации по коду."""
    return conn.execute(
        "SELECT * FROM adaptation_params WHERE code = ?", (code,)
    ).fetchone()


def set_adaptation(conn, code, value_pct, last_change_day, note):
    """Обновляет значение параметра адаптации и причину изменения."""
    conn.execute(
        """UPDATE adaptation_params
              SET value_pct = ?, last_change_day = ?, note = ?, updated_at = ?
            WHERE code = ?""",
        (round(value_pct, 2), last_change_day, note, db.now_text(), code),
    )


# --- Сбросы ----------------------------------------------------------------

def reset_progress(conn):
    """Полный сброс партии: чистим историю и возвращаем стартовые значения.

    Настройки автозаказа (таблица settings) остаются — это удобство игрока,
    а не игровой прогресс.
    """
    conn.execute("DELETE FROM sales")
    conn.execute("DELETE FROM purchases")
    conn.execute("DELETE FROM day_log")
    conn.execute("DELETE FROM withdrawals")
    conn.execute(
        """UPDATE products
              SET stock = 0,
                  sell_price = base_sell_price,
                  avg_cost = buy_price,
                  is_active = 1"""
    )
    stamp = db.now_text()
    conn.execute(
        """UPDATE game_state
              SET day = ?, balance = ?, stage = ?, level = ?,
                  player_withdrawn = 0, customer_flow_pct = 0,
                  created_at = ?, updated_at = ?
            WHERE id = 1""",
        (
            config.START_DAY,
            config.START_BALANCE,
            config.START_STAGE,
            config.START_STAGE,
            stamp,
            stamp,
        ),
    )
    reset_adaptation(conn)


def reset_adaptation(conn):
    """Сброс только параметров адаптации (прогресс игры не трогаем)."""
    conn.execute(
        """UPDATE adaptation_params
              SET value_pct = 0,
                  last_change_day = 0,
                  note = 'Параметры адаптации сброшены',
                  updated_at = ?""",
        (db.now_text(),),
    )
    conn.execute(
        "UPDATE game_state SET customer_flow_pct = 0, updated_at = ? WHERE id = 1",
        (db.now_text(),),
    )


# --- Служебные настройки ---------------------------------------------------

def get_setting(conn, key, default=None):
    """Читает значение из таблицы settings."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    """Записывает значение в таблицу settings."""
    conn.execute(
        """INSERT INTO settings (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, str(value)),
    )
