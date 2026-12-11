"""Константы и настройки игры «От ларька до торговой сети».

Все числа, которые влияют на баланс игры, собраны в этом модуле,
чтобы их было легко найти и изменить без правки логики.
Модуль не содержит «магии»: только данные и маленькие помощники.
"""

import os
from pathlib import Path

# --- Пути проекта ---
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"
TEMPLATES_DIR = FRONTEND_DIR / "templates"
STATIC_DIR = FRONTEND_DIR / "static"

DEFAULT_DB_PATH = DATA_DIR / "shopgame.db"


def load_env_file(path=None):
    """Читает .env (если он есть) и кладёт значения в os.environ.

    Реализовано без сторонних библиотек: формат KEY=VALUE,
    строки с '#' — комментарии. Уже заданные переменные окружения
    не перезаписываются (приоритет у системных значений).
    """
    env_path = Path(path) if path else BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env_file()

# --- Настройки сервера ---
HOST = os.getenv("SHOP_HOST", "127.0.0.1")
PORT = int(os.getenv("SHOP_PORT", "8000"))

# --- Путь к базе данных (можно переопределить через .env) ---
_env_db_path = os.getenv("SHOP_DB_PATH", "").strip()
if _env_db_path:
    DB_PATH = Path(_env_db_path)
    if not DB_PATH.is_absolute():
        DB_PATH = BASE_DIR / DB_PATH
else:
    DB_PATH = DEFAULT_DB_PATH

# Пустая строка = случайные продажи, число = воспроизводимая симуляция (удобно для тестов)
RANDOM_SEED = os.getenv("SHOP_RANDOM_SEED", "").strip()

# --- Стартовые значения игры ---
START_BALANCE = 1000.0
START_DAY = 1
START_STAGE = 1

# Базовый поток покупателей в день для «Ларька» (дальше умножается на уровень)
BASE_CUSTOMERS = 20

# Поставщик откажет, если предлагаемая цена закупки ниже базовой более чем на 10%
MIN_BUY_PRICE_DEVIATION = 0.10

# Разброс фактического спроса в течение дня (±15%) — имитация «живого» дня
DEMAND_NOISE_LOW = 0.85
DEMAND_NOISE_HIGH = 1.15

# Сколько дней истории показывать в интерфейсе
HISTORY_DAYS = 10

# Сколько операций показывать в журнале на странице /history
HISTORY_OPERATIONS_LIMIT = 100

# --- Автоматизация закупок (автозаказ) ---
# Одна общая настройка на все товары: если остаток меньше порога, закупаем N штук
# по базовой закупочной цене поставщика.
AUTO_ORDER_DEFAULT_ENABLED = False
AUTO_ORDER_DEFAULT_THRESHOLD = 5
AUTO_ORDER_DEFAULT_QTY = 10
AUTO_ORDER_MAX_QTY = 500

# Сколько авто-закупок показывать в интерфейсе
AUTO_ORDER_LOG_LIMIT = 5

# Сколько дней проживает кнопка «Сгенерировать 5 дней»
BULK_DAYS = 5
BULK_DAYS_MAX = 30


# --- Этапы развития бизнеса ---
# Этап повышается, когда выполнены ОБА условия: и деньги, и проданные штуки.
# stage            — номер этапа (1..3)
# name             — как называется бизнес в интерфейсе
# min_balance      — сколько денег должно быть на балансе
# min_units_sold   — сколько штук всего должно быть продано за партию
# flow_mult        — множитель потока покупателей на этом этапе
# unlocks          — новые возможности, которые появляются на этом этапе
STAGES = [
    {
        "stage": 1,
        "name": "Ларёк",
        "min_balance": 0.0,
        "min_units_sold": 0,
        "flow_mult": 1.0,
        "description": "Один прилавок у дома: хлеб, молоко и яйца.",
        "unlocks": [
            "Товары: хлеб, молоко, яйца",
            "Закупка, своя цена продажи, продажа дня",
        ],
    },
    {
        "stage": 2,
        "name": "Магазин",
        "min_balance": 10000.0,
        "min_units_sold": 50,
        "flow_mult": 1.6,
        "description": "Свой зал, больше полок и покупателей. Открылись сыр и колбаса.",
        "unlocks": [
            "Новые товары: сыр и колбаса",
            "Поток покупателей ×1.6",
        ],
    },
    {
        "stage": 3,
        "name": "Сеть",
        "min_balance": 40000.0,
        "min_units_sold": 250,
        "flow_mult": 2.5,
        "description": "Несколько точек: кофе и бытовая химия, максимальный поток покупателей.",
        "unlocks": [
            "Новые товары: кофе и бытовая химия",
            "Поток покупателей ×2.5",
        ],
    },
]


def find_stage(stage_number):
    """Возвращает описание этапа по его номеру (или None, если такого нет)."""
    for item in STAGES:
        if item["stage"] == stage_number:
            return item
    return None


def next_stage(stage_number):
    """Следующий этап после указанного (или None, если это последний этап)."""
    return find_stage(int(stage_number) + 1)


def max_stage_number():
    """Номер максимального этапа (для проверки «дальше некуда»)."""
    return max(item["stage"] for item in STAGES)


# --- Ассортимент ---
# code             — короткий код (используется в кодах параметров адаптации)
# buy_price        — базовая закупочная цена у поставщика
# base_sell_price  — рекомендованная цена продажи (база для оценки эластичности)
# base_demand      — сколько штук в день покупают при потоке покупателей 1.0
# min_stage        — на каком этапе бизнеса товар появляется в продаже
PRODUCTS = [
    {"code": "bread", "name": "Хлеб", "buy_price": 25.0, "base_sell_price": 40.0,
     "base_demand": 8.0, "min_stage": 1},
    {"code": "milk", "name": "Молоко", "buy_price": 40.0, "base_sell_price": 65.0,
     "base_demand": 6.0, "min_stage": 1},
    {"code": "eggs", "name": "Яйца (10 шт.)", "buy_price": 55.0, "base_sell_price": 85.0,
     "base_demand": 4.0, "min_stage": 1},
    {"code": "cheese", "name": "Сыр", "buy_price": 200.0, "base_sell_price": 320.0,
     "base_demand": 3.0, "min_stage": 2},
    {"code": "sausage", "name": "Колбаса", "buy_price": 180.0, "base_sell_price": 280.0,
     "base_demand": 3.0, "min_stage": 2},
    {"code": "coffee", "name": "Кофе", "buy_price": 400.0, "base_sell_price": 650.0,
     "base_demand": 2.0, "min_stage": 3},
    {"code": "chemistry", "name": "Бытовая химия", "buy_price": 150.0, "base_sell_price": 260.0,
     "base_demand": 3.0, "min_stage": 3},
]


# --- Параметры адаптации ---

# Правило 1: закупки 3 дня подряд → спрос на товар +10% (накопительно, но не выше +50%)
ADAPT_DEMAND_STREAK_DAYS = 3
ADAPT_DEMAND_STEP_PCT = 10.0
ADAPT_DEMAND_MAX_PCT = 50.0
# Если товар не закупали, повышенный спрос постепенно остывает: −5 п.п. за день
ADAPT_DEMAND_DECAY_PCT = 5.0

# Правило 2: поток покупателей зависит от итогов дня
ADAPT_FLOW_MISS_STEP_PCT = -5.0     # были пустые полки (спрос не закрыт)
ADAPT_FLOW_PROFIT_STEP_PCT = 3.0    # прибыльный день без дефицита
ADAPT_FLOW_MIN_PCT = -30.0
ADAPT_FLOW_MAX_PCT = 30.0

# Правило 3: ценовая эластичность спроса
#   demand_factor = 1 − ELASTICITY × (цена продажи / базовая цена − 1)
PRICE_ELASTICITY = 1.2
PRICE_FACTOR_MIN = 0.30
PRICE_FACTOR_MAX = 1.80
