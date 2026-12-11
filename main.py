"""Точка входа проекта.

Запуск:  python main.py        (или python main.py 8080 — другой порт)
"""

import sys

from backend.app import run


def main():
    # Чтобы русский текст не ломал консоль при перенаправлении вывода в файл
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

    port = None
    # Необязательный аргумент командной строки — номер порта
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            print(f"Аргумент «{sys.argv[1]}» не похож на номер порта — использую стандартный.")

    run(port=port)


if __name__ == "__main__":
    main()
