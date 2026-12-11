"""Адаптация игры под действия игрока (Этап 3).

Три правила, которые меняют мир игры:

1. Спрос на конкретный товар. Если игрок закупает товар
   ADAPT_DEMAND_STREAK_DAYS дней подряд — спрос растёт на +10%
   (накопительно, потолок +50%). Если закупок нет — спрос остывает
   на −5 п.п. за день.

2. Поток покупателей. Прибыльный день без дефицита → +3%,
   пустые полки (спрос не закрыт) → −5%. Диапазон −30%…+30%.

3. Ценовая чувствительность (считается на лету, не хранится):
   спрос падает, если цена продажи выше рекомендованной,
   и растёт, если игрок демпингует.
"""

from . import config, formatting, repository

FLOW_CODE = "flow_buyers"


# --- Правило 3: эластичность спроса по цене --------------------------------

def price_ratio(product):
    """Отношение цены продажи к рекомендованной (1.0 = как рекомендовано)."""
    base = float(product["base_sell_price"])
    if base <= 0:
        return 1.0
    return float(product["sell_price"]) / base


def price_factor(product):
    """Множитель спроса из-за цены (0.30…1.80)."""
    deviation = price_ratio(product) - 1.0
    factor = 1.0 - config.PRICE_ELASTICITY * deviation
    return max(config.PRICE_FACTOR_MIN, min(config.PRICE_FACTOR_MAX, factor))


def price_factor_pct(product):
    """Тот же множитель, но в процентах — для подсказок в интерфейсе."""
    return round((price_factor(product) - 1.0) * 100, 1)


def price_ratio_pct(product):
    """Отклонение цены продажи от рекомендованной, %."""
    return round((price_ratio(product) - 1.0) * 100, 1)


def price_hint(product):
    """Подсказка вида: 'Цена +20% к базовой → спрос −24%'."""
    return (
        f"Цена {formatting.fmt_pct(price_ratio_pct(product))} к базовой"
        f" → спрос {formatting.fmt_pct(price_factor_pct(product))}"
    )


# --- Правило 1: спрос на товар ---------------------------------------------

def purchase_streak_days(conn, product_id, current_day):
    """Сколько дней подряд (включая текущий) игрок закупал этот товар."""
    days = {row["day"] for row in repository.get_purchase_days(conn, product_id)}
    streak = 0
    day = current_day
    while day in days:
        streak += 1
        day -= 1
    return streak


def demand_param_code(product):
    """Код параметра адаптации для спроса на товар: demand_bread и т.п."""
    return "demand_" + product["code"]


def demand_pct(conn, product):
    """Текущее повышение спроса на товар, % (0, если параметра нет)."""
    param = repository.get_adaptation_param(conn, demand_param_code(product))
    return float(param["value_pct"]) if param else 0.0


def apply_purchase_adaptation(conn, product, day):
    """Вызывается после закупки. Возвращает текст сообщения или None."""
    code = demand_param_code(product)
    param = repository.get_adaptation_param(conn, code)
    if param is None:
        return None

    # За один день спрос повышаем только один раз
    if param["last_change_day"] == day:
        return None

    streak = purchase_streak_days(conn, product["id"], day)
    if streak < config.ADAPT_DEMAND_STREAK_DAYS:
        return None

    current = float(param["value_pct"])
    if current >= config.ADAPT_DEMAND_MAX_PCT:
        repository.set_adaptation(
            conn, code, current, day,
            f"Спрос на максимуме: закупки {streak} дн. подряд",
        )
        return f"Спрос на «{product['name']}» уже на максимуме (+{current:.0f}%)."

    new_value = min(current + config.ADAPT_DEMAND_STEP_PCT, config.ADAPT_DEMAND_MAX_PCT)
    repository.set_adaptation(
        conn, code, new_value, day,
        f"Закупки {streak} дн. подряд → спрос +{config.ADAPT_DEMAND_STEP_PCT:.0f}%",
    )
    return (
        f"Адаптация: спрос на «{product['name']}» вырос до "
        f"{formatting.fmt_pct(new_value)} (закупки {streak} дня подряд)."
    )


# --- Правило 2: поток покупателей ------------------------------------------

def flow_pct(conn):
    """Текущий модификатор потока покупателей, %."""
    param = repository.get_adaptation_param(conn, FLOW_CODE)
    return float(param["value_pct"]) if param else 0.0


def apply_day_adaptation(conn, state, products, lost_units, profit):
    """Вызывается после «Продать день». Обновляет спрос и поток покупателей.

    Возвращает список сообщений для интерфейса.
    """
    messages = []
    played_day = state["day"]

    # 1. Спрос остывает у товаров, которые сегодня не закупали
    for product in products:
        code = demand_param_code(product)
        param = repository.get_adaptation_param(conn, code)
        if param is None or float(param["value_pct"]) <= 0:
            continue
        bought_today = any(
            row["day"] == played_day
            for row in repository.get_purchase_days(conn, product["id"], limit=1)
        )
        if bought_today:
            continue
        old_value = float(param["value_pct"])
        new_value = max(0.0, old_value - config.ADAPT_DEMAND_DECAY_PCT)
        repository.set_adaptation(
            conn, code, new_value, played_day,
            f"Не было закупок — спрос остыл на {config.ADAPT_DEMAND_DECAY_PCT:.0f} п.п.",
        )
        messages.append(
            f"Спрос на «{product['name']}» снизился до {formatting.fmt_pct(new_value)}"
            " (товар не закупали)."
        )

    # 2. Поток покупателей зависит от итога дня
    old_flow = float(state["customer_flow_pct"])
    new_flow = old_flow
    note = "Поток покупателей без изменений"
    if lost_units > 0:
        new_flow = max(config.ADAPT_FLOW_MIN_PCT,
                       old_flow + config.ADAPT_FLOW_MISS_STEP_PCT)
        note = f"Дефицит: {lost_units} шт. спроса не закрыто"
        if new_flow != old_flow:
            messages.append(
                f"Поток покупателей снизился до {formatting.fmt_pct(new_flow)}:"
                " полки были пусты."
            )
    elif profit > 0:
        new_flow = min(config.ADAPT_FLOW_MAX_PCT,
                       old_flow + config.ADAPT_FLOW_PROFIT_STEP_PCT)
        note = "Прибыльный день без дефицита"
        if new_flow != old_flow:
            messages.append(
                f"Поток покупателей вырос до {formatting.fmt_pct(new_flow)}:"
                " удачный день."
            )

    repository.set_adaptation(conn, FLOW_CODE, new_flow, played_day, note)
    repository.update_state(conn, customer_flow_pct=new_flow)
    return messages
