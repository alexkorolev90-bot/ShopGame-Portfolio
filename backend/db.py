"""Слой SQLite: подключение, создание схемы и первичное наполнение данными.

Таблицы описаны обычным SQL без ORM — так проще показать, какие данные
и в каком виде хранит игра.
"""

import sqlite3
from datetime import datetime
from pathlib import Path

from . import config


# Схема базы. Все команды идемпотентны (IF NOT EXISTS), поэтому init_db
# можно вызывать при каждом запуске приложения.
SCHEMA = """
-- Товары и текущие остатки на складе магазина
CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,          -- короткий код товара
    name            TEXT    NOT NULL,                 -- название для интерфейса
    buy_price       REAL    NOT NULL,                 -- базовая закупочная цена
    base_sell_price REAL    NOT NULL,                 -- рекомендованная цена продажи
    sell_price      REAL    NOT NULL,                 -- текущая цена продажи (ставит игрок)
    avg_cost        REAL    NOT NULL,                 -- средняя себестоимость остатка
    stock           INTEGER NOT NULL DEFAULT 0,       -- остаток на складе, шт.
    base_demand     REAL    NOT NULL,                 -- базовый спрос, шт./день
    min_stage       INTEGER NOT NULL DEFAULT 1,       -- с какого этапа бизнеса доступен
    is_active       INTEGER NOT NULL DEFAULT 1        -- флаг «товар в игре»
);

-- Состояние партии: одна строка (id = 1)
CREATE TABLE IF NOT EXISTS game_state (
    id                INTEGER PRIMARY KEY CHECK (id = 1),
    day               INTEGER NOT NULL,
    balance           REAL    NOT NULL,
    stage             INTEGER NOT NULL,               -- текущий этап бизнеса
    level             INTEGER NOT NULL,               -- зеркало stage (совместимость со старыми базами)
    player_withdrawn  REAL    NOT NULL DEFAULT 0,     -- сколько игрок забрал себе за партию
    customer_flow_pct REAL    NOT NULL DEFAULT 0,     -- модификатор потока покупателей, %
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);

-- История закупок
CREATE TABLE IF NOT EXISTS purchases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         INTEGER NOT NULL,
    product_id  INTEGER NOT NULL,
    qty         INTEGER NOT NULL,
    unit_price  REAL    NOT NULL,
    total       REAL    NOT NULL,
    source      TEXT    NOT NULL DEFAULT 'player',    -- player (игрок) или auto (автозаказ)
    created_at  TEXT    NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products (id)
);

-- История продаж (по товарам за каждый прожитый день)
CREATE TABLE IF NOT EXISTS sales (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         INTEGER NOT NULL,
    product_id  INTEGER NOT NULL,
    qty         INTEGER NOT NULL,
    unit_price  REAL    NOT NULL,
    revenue     REAL    NOT NULL,
    cogs        REAL    NOT NULL,                     -- себестоимость проданного
    created_at  TEXT    NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products (id)
);

-- Итоги каждого дня: выручка, себестоимость, прибыль, поток покупателей
CREATE TABLE IF NOT EXISTS day_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    day            INTEGER NOT NULL,
    revenue        REAL    NOT NULL,
    cogs           REAL    NOT NULL,
    profit         REAL    NOT NULL,
    units_sold     INTEGER NOT NULL,
    demand_total   INTEGER NOT NULL,                  -- сколько хотели купить всего
    lost_units     INTEGER NOT NULL,                  -- сколько не смогли купить (дефицит)
    balance_after  REAL    NOT NULL,
    stage_after    INTEGER NOT NULL,
    note           TEXT,
    created_at     TEXT    NOT NULL
);

-- Вывод денег: игрок забирает прибыль из кассы магазина
CREATE TABLE IF NOT EXISTS withdrawals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    day           INTEGER NOT NULL,                   -- в какой день игры забрали
    amount        REAL    NOT NULL,                   -- сколько забрали
    balance_after REAL    NOT NULL,                   -- сколько осталось в кассе
    created_at    TEXT    NOT NULL
);

-- Параметры адаптации: меняются от действий игрока
CREATE TABLE IF NOT EXISTS adaptation_params (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,          -- demand_bread, flow_buyers, ...
    name            TEXT    NOT NULL,                 -- человекочитаемое название
    value_pct       REAL    NOT NULL DEFAULT 0,      -- текущее изменение в процентах
    last_change_day INTEGER NOT NULL DEFAULT 0,      -- день последнего изменения
    note            TEXT,                             -- почему изменилось
    updated_at      TEXT    NOT NULL
);

-- Служебные настройки «ключ — значение»
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now_text():
    """Текущее время строкой — единый формат для всех таблиц."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_connection(db_path=None):
    """Открывает соединение с базой и настраивает его.

    row_factory = sqlite3.Row позволяет обращаться к колонкам по имени:
    product["name"] вместо product[1].
    """
    path = Path(db_path) if db_path else config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn):
    """Создаёт таблицы (если их нет) и наполняет базу стартовыми данными."""
    conn.executescript(SCHEMA)
    _migrate(conn)
    _seed_products(conn)
    _seed_state(conn)
    _seed_settings(conn)
    _seed_adaptation(conn)
    conn.commit()


# --- Миграции: доводим базу, созданную прошлой версией игры, до новой схемы ---

def _column_names(conn, table):
    """Имена колонок существующей таблицы (PRAGMA table_info)."""
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_column(conn, table, column, ddl):
    """Добавляет колонку, если её ещё нет. Возвращает True, если колонка добавлена."""
    if column in _column_names(conn, table):
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    return True


def _rename_column(conn, table, old_name, new_name):
    """Переименовывает колонку, если она называется по-старому.

    Нужна для баз, созданных до перехода с «уровней» на «этапы».
    """
    columns = _column_names(conn, table)
    if old_name in columns and new_name not in columns:
        conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old_name} TO {new_name}")


def _migrate(conn):
    """Приводит старую базу к актуальной схеме. Все шаги идемпотентны."""
    _rename_column(conn, "products", "min_level", "min_stage")
    _rename_column(conn, "day_log", "level_after", "stage_after")

    if _ensure_column(conn, "game_state", "stage", "INTEGER NOT NULL DEFAULT 1"):
        # В старых базах этап хранился в колонке level — переносим значение
        conn.execute("UPDATE game_state SET stage = level")
    _ensure_column(conn, "game_state", "player_withdrawn", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "purchases", "source", "TEXT NOT NULL DEFAULT 'player'")


def _seed_products(conn):
    """Добавляет товары из config.PRODUCTS и обновляет их статичные параметры.

    Игровые данные (остаток, цена продажи, себестоимость) не трогаем.
    """
    for item in config.PRODUCTS:
        row = conn.execute(
            "SELECT id FROM products WHERE code = ?", (item["code"],)
        ).fetchone()
        if row is None:
            conn.execute(
                """INSERT INTO products
                   (code, name, buy_price, base_sell_price, sell_price, avg_cost,
                    stock, base_demand, min_stage, is_active)
                   VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, 1)""",
                (
                    item["code"],
                    item["name"],
                    item["buy_price"],
                    item["base_sell_price"],
                    item["base_sell_price"],  # на старте цена продажи = рекомендованная
                    item["buy_price"],        # пока склада нет, себестоимость = закупка
                    item["base_demand"],
                    item["min_stage"],
                ),
            )
        else:
            conn.execute(
                """UPDATE products
                      SET name = ?, buy_price = ?, base_sell_price = ?,
                          base_demand = ?, min_stage = ?
                    WHERE code = ?""",
                (
                    item["name"],
                    item["buy_price"],
                    item["base_sell_price"],
                    item["base_demand"],
                    item["min_stage"],
                    item["code"],
                ),
            )


def _seed_state(conn):
    """Создаёт единственную строку состояния игры."""
    row = conn.execute("SELECT id FROM game_state WHERE id = 1").fetchone()
    if row is not None:
        return
    stamp = now_text()
    conn.execute(
        """INSERT INTO game_state
           (id, day, balance, stage, level, player_withdrawn,
            customer_flow_pct, created_at, updated_at)
           VALUES (1, ?, ?, ?, ?, 0, 0, ?, ?)""",
        (
            config.START_DAY,
            config.START_BALANCE,
            config.START_STAGE,
            config.START_STAGE,  # level — зеркало stage для совместимости
            stamp,
            stamp,
        ),
    )


def _seed_settings(conn):
    """Записывает настройки по умолчанию (автозаказ), не затирая выбор игрока."""
    defaults = {
        "auto_order_enabled": "1" if config.AUTO_ORDER_DEFAULT_ENABLED else "0",
        "auto_order_threshold": str(config.AUTO_ORDER_DEFAULT_THRESHOLD),
        "auto_order_qty": str(config.AUTO_ORDER_DEFAULT_QTY),
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value)
        )


def _seed_adaptation(conn):
    """Создаёт параметры адаптации: спрос по каждому товару и поток покупателей."""
    stamp = now_text()
    for item in config.PRODUCTS:
        code = "demand_" + item["code"]
        name = "Спрос на «" + item["name"] + "»"
        conn.execute(
            """INSERT OR IGNORE INTO adaptation_params
               (code, name, value_pct, last_change_day, note, updated_at)
               VALUES (?, ?, 0, 0, 'Изменений пока не было', ?)""",
            (code, name, stamp),
        )
        # Если название товара поменялось в конфиге — обновим подпись параметра
        conn.execute(
            "UPDATE adaptation_params SET name = ? WHERE code = ?", (name, code)
        )

    conn.execute(
        """INSERT OR IGNORE INTO adaptation_params
           (code, name, value_pct, last_change_day, note, updated_at)
           VALUES ('flow_buyers', 'Поток покупателей', 0, 0,
                   'Изменений пока не было', ?)""",
        (stamp,),
    )
