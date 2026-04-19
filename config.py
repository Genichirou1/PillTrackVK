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
VK_GROUP_TOKEN = os.getenv("VK_GROUP_TOKEN", "vk1.a.xuqOvhisP5UvBSVH-u8vRarnb_NzgdU0pAHkxJSTvL9XHiNlY8edz35spTDs2aRuiko_YKHMWvBRvXm3VxS7WacsyFw_ICCor_8DO_v9IRcYg809aHQxn4FkAu8eEO7PRB3c72fZE15QOsd1u1mXna3VliIrRTWMmPd4q8INzc5Heuaqo3Z_Dvy4VuNPOGR_ssZsGn1VLHYJzqP36Yfo8Q")

# 🆔 ID сообщества (положительное число). Найти: адрес группы → public12345 → 12345
VK_GROUP_ID = _get_int_env("VK_GROUP_ID", 237137508)

# Задержка между попытками переподключения к VK API (секунды)
STARTUP_RETRY_DELAY = _get_int_env("STARTUP_RETRY_DELAY", 10)

# 📁 Путь к базе данных (общий с Telegram-версией, если нужно)
DB_PATH = os.getenv("DB_PATH", "medbot.db")
