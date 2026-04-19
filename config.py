"""
Конфигурация VK-бота — замени VK_GROUP_TOKEN на свой ключ доступа сообщества!
"""

import os


def _get_int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# 🔑 Ключ доступа сообщества (VK Community Access Token)
#    Получить: Управление сообществом → Работа с API → Ключи доступа → Создать ключ
#    Нужны права: Сообщения сообщества (читать и писать)
VK_GROUP_TOKEN = os.getenv("VK_GROUP_TOKEN", "vk1.a.FRvHqVvpRVxiNGYPQDlgwRACrDmV4sZaqig2_zuuVqnvMxCcRkhXsbA0eaQQzEAjMKZPwrVmsILzYuRm-69FrrZHQMrN3E9eN9yL06DQaCZtWtVtOqZBj0U70zeOsZJomLR_C4eaCyiU5IHg_Vx4c8lqvAcRvTFukhHAfhBrQ1neV4n0c_oQ6ZC7IIFE5M_rxbHkQtK3DP6TXmubq-Q4aQ")

# 🆔 ID сообщества (положительное число). Найти: адрес группы → public12345 → 12345
VK_GROUP_ID = _get_int_env("VK_GROUP_ID", 237137508)

# Задержка между попытками переподключения к VK API (секунды)
STARTUP_RETRY_DELAY = _get_int_env("STARTUP_RETRY_DELAY", 10)

# 📁 Путь к базе данных (общий с Telegram-версией, если нужно)
DB_PATH = os.getenv("DB_PATH", "medbot.db")
