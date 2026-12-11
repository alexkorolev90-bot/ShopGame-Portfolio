"""Маленькие помощники форматирования чисел для интерфейса и сообщений."""


def fmt_money(value):
    """Денежный формат: 1234.5 → '1 234.50 ₽'."""
    return f"{float(value):,.2f}".replace(",", " ") + " ₽"


def fmt_pct(value, digits=0):
    """Процент со знаком: 7.0 → '+7%', 0 → '0%', -5 → '−5%'."""
    number = float(value)
    if abs(number) < 0.05:
        return "0%"
    sign = "+" if number > 0 else "−"
    return f"{sign}{abs(number):.{digits}f}%"


def fmt_int(value):
    """Целое число с разделителем разрядов: 12345 → '12 345'."""
    return f"{int(value):,}".replace(",", " ")


def pct_class(value):
    """CSS-класс для «бейджа»: рост, падение или нейтрально."""
    if float(value) > 0.05:
        return "badge--up"
    if float(value) < -0.05:
        return "badge--down"
    return "badge--neutral"
