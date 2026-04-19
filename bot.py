#!/usr/bin/env python3
"""
💊 MedBot VK — назойливый бот для напоминания о таблетках (ВКонтакте)
"""

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta, date as date_cls

from vkbottle import Keyboard, KeyboardButtonColor, Callback, Text, GroupEventType
from vkbottle.bot import Bot, Message, MessageEvent, rules

import db
import scheduler
import config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=config.VK_GROUP_TOKEN)

# ──────────────────────────────────────────────
# ПРОСТОЙ FSM ПО user_id (без БД — как MemoryStorage в aiogram)
# ──────────────────────────────────────────────

# {user_id: {"state": "<state_name>", "data": {...}}}
_states: dict[int, dict] = {}


def set_state(user_id: int, state: str | None, **data):
    if state is None:
        _states.pop(user_id, None)
        return
    cur = _states.get(user_id, {"state": None, "data": {}})
    cur["state"] = state
    cur["data"].update(data)
    _states[user_id] = cur


def get_state(user_id: int) -> str | None:
    return _states.get(user_id, {}).get("state")


def get_data(user_id: int) -> dict:
    return _states.get(user_id, {}).get("data", {})


def update_data(user_id: int, **kwargs):
    cur = _states.get(user_id, {"state": None, "data": {}})
    cur["data"].update(kwargs)
    _states[user_id] = cur


def clear_state(user_id: int):
    _states.pop(user_id, None)


# Имена состояний — просто строки, чтобы не тащить enum
# AddMed
S_ADD_NAME = "add_name"
S_ADD_DOSE = "add_dose"
S_ADD_TIMES = "add_times"
S_ADD_FREQ = "add_freq"
S_ADD_CUSTOM = "add_custom"          # либо выбор дней, либо ввод числа интервала
S_ADD_CODE = "add_code"
S_ADD_NOTES = "add_notes"
# EditMed
S_EDIT_NAME = "edit_name"
S_EDIT_DOSE = "edit_dose"
S_EDIT_TIMES = "edit_times"
S_EDIT_CODE = "edit_code"
S_EDIT_NOTES = "edit_notes"
# Settings
S_SET_DELAY = "set_delay"
S_SET_REPEAT = "set_repeat"
S_SET_QUIET = "set_quiet"
S_SET_FOLLOWUPS = "set_followups"
S_SET_TZ = "set_tz"
# Vacation
S_VAC_DATE = "vac_date"
S_VAC_NOTE = "vac_note"


# ──────────────────────────────────────────────
# ТЕКСТЫ
# ──────────────────────────────────────────────

CONFIRMATION_SUCCESS = [
    "✅ Отлично! {med} засчитан! Ты молодец 💪",
    "🎉 Верно! Продолжай в том же духе! {med} принят!",
    "👏 Код верный! {med} отмечен. Здоровье на первом месте!",
    "🏆 Правильный код! {med} засчитан. Так держать!",
]

STREAK_MESSAGES = {
    3: "🔥 3 дня подряд! Ты входишь во вкус!",
    7: "⭐ Неделя! Настоящий чемпион по приёму таблеток!",
    14: "🏅 2 недели! Ты герой! Организм тебя благодарит!",
    30: "🏆 МЕСЯЦ! Легендарный результат! Ты непобедим!",
}


# ──────────────────────────────────────────────
# ХЕЛПЕРЫ ДЛЯ КЛАВИАТУР
# ──────────────────────────────────────────────

def _cb(action: str, **extra) -> str:
    """
    Собираем payload для callback-кнопки.
    В VK payload — произвольный JSON-объект, который приходит обратно в event.
    """
    payload = {"a": action, **extra}
    return json.dumps(payload, ensure_ascii=False)


def main_menu_kb() -> str:
    kb = Keyboard(one_time=False, inline=False, resize_keyboard=True)
    kb.add(Text("💊 Мои лекарства"), color=KeyboardButtonColor.PRIMARY)
    kb.add(Text("➕ Добавить лекарство"), color=KeyboardButtonColor.POSITIVE)
    kb.row()
    kb.add(Text("📊 Статистика"))
    kb.add(Text("✅ Подтвердить приём"), color=KeyboardButtonColor.POSITIVE)
    kb.row()
    kb.add(Text("🏖 Выходные дни"))
    kb.add(Text("⚙️ Настройки"))
    kb.row()
    kb.add(Text("❓ Помощь"))
    return kb.get_json()


def freq_kb() -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("📅 Каждый день", payload=_cb("freq", f="daily")))
    kb.add(Callback("📅 Через день", payload=_cb("freq", f="every_other")))
    kb.row()
    kb.add(Callback("📅 По будням", payload=_cb("freq", f="weekdays")))
    kb.add(Callback("📅 По выходным", payload=_cb("freq", f="weekends")))
    kb.row()
    kb.add(Callback("🗓 Выбрать дни", payload=_cb("freq", f="custom")))
    kb.add(Callback("🔢 Раз в N дней", payload=_cb("freq", f="interval")))
    return kb.get_json()


def days_kb(selected: list = None) -> str:
    selected = selected or []
    days = [("Пн", "1"), ("Вт", "2"), ("Ср", "3"), ("Чт", "4"),
            ("Пт", "5"), ("Сб", "6"), ("Вс", "7")]
    kb = Keyboard(inline=True)
    for i, (name, val) in enumerate(days):
        check = "✅" if val in selected else "☐"
        kb.add(Callback(f"{check} {name}", payload=_cb("day", d=val)))
        if (i + 1) % 4 == 0:
            kb.row()
    kb.row()
    kb.add(Callback("✔️ Готово", payload=_cb("days_done")),
           color=KeyboardButtonColor.POSITIVE)
    return kb.get_json()


def med_action_kb(med_id: int) -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("✏️ Редактировать", payload=_cb("med_edit", id=med_id)))
    kb.add(Callback("⏸ Пауза/▶️", payload=_cb("med_toggle", id=med_id)))
    kb.row()
    kb.add(Callback("🗑 Удалить", payload=_cb("med_delete", id=med_id)),
           color=KeyboardButtonColor.NEGATIVE)
    kb.add(Callback("📊 История", payload=_cb("med_history", id=med_id)))
    return kb.get_json()


def edit_field_kb(med_id: int) -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("💊 Название", payload=_cb("ef", id=med_id, f="name")))
    kb.add(Callback("💉 Доза", payload=_cb("ef", id=med_id, f="dose")))
    kb.row()
    kb.add(Callback("⏰ Время", payload=_cb("ef", id=med_id, f="times")))
    kb.add(Callback("🔐 Код", payload=_cb("ef", id=med_id, f="code")))
    kb.row()
    kb.add(Callback("📝 Заметки", payload=_cb("ef", id=med_id, f="notes")))
    kb.add(Callback("❌ Отмена", payload=_cb("cancel")),
           color=KeyboardButtonColor.NEGATIVE)
    return kb.get_json()


def cancel_kb() -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("❌ Отмена", payload=_cb("cancel")),
           color=KeyboardButtonColor.NEGATIVE)
    return kb.get_json()


def quick_values_kb(values: list, action: str, label: str = "мин") -> str:
    kb = Keyboard(inline=True)
    for i, v in enumerate(values):
        kb.add(Callback(f"{v} {label}", payload=_cb(action, v=v)))
        if (i + 1) % 3 == 0:
            kb.row()
    kb.row()
    kb.add(Callback("❌ Отмена", payload=_cb("settings_cancel")),
           color=KeyboardButtonColor.NEGATIVE)
    return kb.get_json()


def settings_kb() -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("⏱ Задержка", payload=_cb("s", v="delay"))); kb.row()
    kb.add(Callback("🔔 Частота повторов", payload=_cb("s", v="repeat"))); kb.row()
    kb.add(Callback("🔁 Кол-во повторов", payload=_cb("s", v="followups"))); kb.row()
    kb.add(Callback("🌙 Тихие часы", payload=_cb("s", v="quiet"))); kb.row()
    kb.add(Callback("🌍 Часовой пояс", payload=_cb("s", v="timezone"))); kb.row()
    kb.add(Callback("📊 Сбросить статистику", payload=_cb("s", v="reset")),
           color=KeyboardButtonColor.NEGATIVE)
    return kb.get_json()


def vacation_quick_kb() -> str:
    today = date_cls.today()
    kb = Keyboard(inline=True)
    kb.add(Callback("📅 Сегодня", payload=_cb("vac_add", d=today.isoformat())))
    kb.add(Callback("📅 Завтра", payload=_cb("vac_add", d=(today + timedelta(1)).isoformat())))
    kb.row()
    kb.add(Callback("📅 Послезавтра", payload=_cb("vac_add", d=(today + timedelta(2)).isoformat())))
    kb.row()
    days_to_sat = (5 - today.weekday()) % 7 or 7
    sat = today + timedelta(days_to_sat)
    sun = sat + timedelta(1)
    kb.add(Callback(f"🏖 Сб {sat.strftime('%d.%m')}", payload=_cb("vac_add", d=sat.isoformat())))
    kb.add(Callback(f"🏖 Вс {sun.strftime('%d.%m')}", payload=_cb("vac_add", d=sun.isoformat())))
    kb.row()
    kb.add(Callback("✏️ Ввести дату", payload=_cb("vac_manual")))
    kb.row()
    kb.add(Callback("🗓 Диапазон дат", payload=_cb("vac_range")))
    return kb.get_json()


def vacation_list_kb(days: list) -> str:
    kb = Keyboard(inline=True)
    for d in days[:10]:  # VK лимит — до 10 кнопок в inline-клавиатуре
        label = datetime.strptime(d["date"], "%Y-%m-%d").strftime("%d.%m.%Y")
        note = f" — {d['note']}" if d.get("note") else ""
        # VK ограничивает длину текста кнопки — режем
        text = f"❌ {label}{note}"[:40]
        kb.add(Callback(text, payload=_cb("vac_del", d=d["date"])))
        kb.row()
    kb.add(Callback("➕ Добавить ещё", payload=_cb("vac_open")),
           color=KeyboardButtonColor.POSITIVE)
    return kb.get_json()


def skip_kb() -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("Пропустить", payload=_cb("vac_note_skip")))
    return kb.get_json()


def tz_kb() -> str:
    common_tz = [
        ("🇷🇺 Москва (+3)", "Europe/Moscow"),
        ("🇷🇺 Калининград (+2)", "Europe/Kaliningrad"),
        ("🇷🇺 Самара (+4)", "Europe/Samara"),
        ("🇷🇺 Екатеринбург (+5)", "Asia/Yekaterinburg"),
        ("🇷🇺 Омск (+6)", "Asia/Omsk"),
        ("🇷🇺 Красноярск (+7)", "Asia/Krasnoyarsk"),
        ("🇷🇺 Иркутск (+8)", "Asia/Irkutsk"),
        ("🇷🇺 Владивосток (+10)", "Asia/Vladivostok"),
    ]
    kb = Keyboard(inline=True)
    for i, (label, tz) in enumerate(common_tz):
        kb.add(Callback(label[:40], payload=_cb("set_tz", tz=tz)))
        if (i + 1) % 2 == 0:
            kb.row()
    kb.row()
    kb.add(Callback("❌ Отмена", payload=_cb("settings_cancel")),
           color=KeyboardButtonColor.NEGATIVE)
    return kb.get_json()


def delete_confirm_kb(med_id: int) -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("✅ Да, удалить", payload=_cb("med_del_ok", id=med_id)),
           color=KeyboardButtonColor.NEGATIVE)
    kb.add(Callback("❌ Отмена", payload=_cb("cancel")))
    return kb.get_json()


def reset_confirm_kb() -> str:
    kb = Keyboard(inline=True)
    kb.add(Callback("✅ Сбросить", payload=_cb("confirm_reset")),
           color=KeyboardButtonColor.NEGATIVE)
    kb.add(Callback("❌ Отмена", payload=_cb("cancel")))
    return kb.get_json()


def format_frequency(freq: str, custom_days: str = None, interval: int = None) -> str:
    mapping = {
        "daily": "Каждый день",
        "every_other": "Через день",
        "weekdays": "По будням",
        "weekends": "По выходным",
    }
    if freq in mapping:
        return mapping[freq]
    if freq == "custom" and custom_days:
        day_names = {"1": "Пн", "2": "Вт", "3": "Ср", "4": "Чт",
                     "5": "Пт", "6": "Сб", "7": "Вс"}
        days = [day_names.get(d, d) for d in custom_days.split(",")]
        return f"По дням: {', '.join(days)}"
    if freq == "interval" and interval:
        return f"Раз в {interval} дней"
    return freq


async def answer_event(event: MessageEvent, text: str = None, alert: bool = False):
    """
    Ответ на callback-кнопку в VK (аналог callback.answer в aiogram).
    Если text задан — показываем snackbar/alert; иначе просто подтверждаем.
    """
    try:
        if text:
            event_data = {
                "type": "show_snackbar" if not alert else "show_snackbar",
                "text": text[:90],  # лимит VK
            }
            await bot.api.messages.send_message_event_answer(
                event_id=event.object.event_id,
                user_id=event.object.user_id,
                peer_id=event.object.peer_id,
                event_data=json.dumps(event_data, ensure_ascii=False),
            )
        else:
            # Пустой event_answer — без видимого ответа
            await bot.api.messages.send_message_event_answer(
                event_id=event.object.event_id,
                user_id=event.object.user_id,
                peer_id=event.object.peer_id,
            )
    except Exception as e:
        logger.warning(f"send_message_event_answer failed: {e}")


# ──────────────────────────────────────────────
# START / HELP
# ──────────────────────────────────────────────

@bot.on.message(text=["/start", "Начать", "начать"])
async def cmd_start(message: Message):
    user_info = (await bot.api.users.get(user_ids=[message.from_id]))[0]
    full_name = f"{user_info.first_name} {user_info.last_name}"
    db.ensure_user(message.from_id, full_name, None)

    await message.answer(
        f"👋 Привет, {user_info.first_name}!\n\n"
        "Я MedBot — твой назойливый страж здоровья 💊\n\n"
        "Я буду напоминать тебе о таблетках, проверять что ты их принял, "
        "и не отстану пока не получу подтверждение!\n\n"
        "🔐 Как работает система кодов?\n"
        "При добавлении лекарства ты придумываешь секретный код (слово или число). "
        "Через 30 минут после назначенного времени я спрошу этот код — "
        "это доказательство что ты действительно принял таблетку!\n\n"
        "Используй кнопки ниже 👇",
        keyboard=main_menu_kb(),
    )


@bot.on.message(text=["❓ Помощь", "/help", "помощь"])
async def show_help(message: Message):
    await message.answer(
        "📖 Как пользоваться MedBot:\n\n"
        "1️⃣ Добавить лекарство — укажи название, дозу, время приёма и частоту\n"
        "2️⃣ Придумай код — секретное слово/число для подтверждения\n"
        "3️⃣ Получай напоминания в нужное время\n"
        "4️⃣ Подтверди приём — введи код когда я спрошу\n\n"
        "⚙️ Команды:\n"
        "/confirm — подтвердить приём таблетки\n"
        "/stats — статистика приёма\n"
        "/pause — приостановить все напоминания\n"
        "/resume — возобновить напоминания\n"
        "/snooze 15 — отложить напоминание на N минут\n\n"
        "💡 Совет: чем проще код — тем легче вспомнить!",
        keyboard=main_menu_kb(),
    )


# ──────────────────────────────────────────────
# ADD MEDICINE (FSM)
# ──────────────────────────────────────────────

@bot.on.message(text="➕ Добавить лекарство")
async def add_med_start(message: Message):
    set_state(message.from_id, S_ADD_NAME)
    await message.answer(
        "💊 Добавление лекарства\n\n"
        "Шаг 1/6: Как называется лекарство?\n"
        "Пример: Аспирин, Витамин Д, Омепразол"
    )


# Главный текстовый диспетчер FSM — отлавливаем ЛЮБОЕ сообщение и смотрим состояние.
# ВАЖНО: регистрируем этот обработчик В САМОМ КОНЦЕ файла (см. ниже),
# чтобы он имел наименьший приоритет и срабатывал только если ни один
# конкретный text-фильтр не подошёл.
async def fsm_dispatcher(message: Message):
    """
    Центральный диспетчер текстовых сообщений при активном FSM-состоянии.
    Обрабатывает ВСЕ состояния, где ждём текстовый ввод.
    Если состояния нет — пропускаем в общие обработчики ниже (через return).
    """
    state = get_state(message.from_id)
    if not state:
        # Нет активного состояния → это обычное сообщение
        # Проверим, не является ли оно кодом подтверждения (auto-detect)
        await _maybe_auto_code(message)
        return

    text = message.text.strip() if message.text else ""

    # ── AddMed ──
    if state == S_ADD_NAME:
        if not text:
            await message.answer("❌ Название не может быть пустым")
            return
        update_data(message.from_id, name=text)
        set_state(message.from_id, S_ADD_DOSE)
        await message.answer(
            f"✅ Лекарство: {text}\n\n"
            "Шаг 2/6: Укажи дозировку:\n"
            "Пример: 1 таблетка, 500мг, 2 капсулы"
        )
        return

    if state == S_ADD_DOSE:
        update_data(message.from_id, dose=text)
        set_state(message.from_id, S_ADD_TIMES)
        await message.answer(
            "Шаг 3/6: В какое время принимать?\n"
            "Укажи одно или несколько времён через запятую:\n"
            "Пример: 08:00 или 08:00, 14:00, 20:00"
        )
        return

    if state == S_ADD_TIMES:
        valid, errors = _parse_times(text)
        if errors:
            await message.answer(
                f"❌ Не могу распознать: {', '.join(errors)}\n"
                "Используй формат ЧЧ:ММ, например: 08:00, 14:30"
            )
            return
        update_data(message.from_id, times=",".join(valid))
        set_state(message.from_id, S_ADD_FREQ)
        await message.answer(
            f"✅ Время приёма: {', '.join(valid)}\n\n"
            "Шаг 4/6: Как часто принимать?",
            keyboard=freq_kb(),
        )
        return

    if state == S_ADD_CUSTOM:
        # Свободный ввод числа для freq=interval
        data = get_data(message.from_id)
        if data.get("frequency") == "interval":
            try:
                interval = int(text)
                if not (1 <= interval <= 90):
                    raise ValueError
            except ValueError:
                await message.answer("❌ Введи число от 1 до 90")
                return
            update_data(message.from_id, interval_days=interval)
            set_state(message.from_id, S_ADD_CODE)
            await message.answer(
                f"✅ Частота: Раз в {interval} дней\n\n"
                "Шаг 5/6: 🔐 Придумай секретный код подтверждения!\n\n"
                "Пример: 'принял', '42', 'АСП'"
            )
        return

    if state == S_ADD_CODE:
        if len(text) < 2 or len(text) > 20:
            await message.answer("❌ Код должен быть от 2 до 20 символов")
            return
        update_data(message.from_id, confirm_code=text.lower())
        set_state(message.from_id, S_ADD_NOTES)
        await message.answer(
            f"✅ Код: {'*' * len(text)} (сохранён)\n\n"
            "Шаг 6/6: Хочешь добавить заметки к лекарству?\n"
            "Например: 'Принимать после еды', 'Запивать молоком'\n"
            "Или напиши 'нет' чтобы пропустить"
        )
        return

    if state == S_ADD_NOTES:
        notes = "" if text.lower() in ("нет", "no", "-", "skip", "пропустить") else text
        data = get_data(message.from_id)
        med_id = db.add_medicine(
            user_id=message.from_id,
            name=data["name"],
            dose=data["dose"],
            times=data["times"],
            frequency=data["frequency"],
            custom_days=data.get("custom_days", ""),
            interval_days=data.get("interval_days", 1),
            confirm_code=data["confirm_code"],
            notes=notes,
        )
        await scheduler.schedule_medicine(bot.api, message.from_id, med_id)

        freq_text = format_frequency(
            data["frequency"],
            data.get("custom_days"),
            data.get("interval_days"),
        )
        times_display = data["times"].replace(",", ", ")
        clear_state(message.from_id)
        await message.answer(
            f"🎉 Лекарство добавлено!\n\n"
            f"💊 Название: {data['name']}\n"
            f"💉 Доза: {data['dose']}\n"
            f"⏰ Время: {times_display}\n"
            f"📅 Частота: {freq_text}\n"
            f"🔐 Код: [скрыт]\n"
            + (f"📝 Заметки: {notes}\n" if notes else "")
            + f"\nЯ начну напоминать в назначенное время! 💪",
            keyboard=main_menu_kb(),
        )
        return

    # ── EditMed ──
    if state == S_EDIT_NAME:
        if not text:
            await message.answer("❌ Название не может быть пустым")
            return
        await _finish_edit(message, "name", text)
        return

    if state == S_EDIT_DOSE:
        if not text:
            await message.answer("❌ Доза не может быть пустой")
            return
        await _finish_edit(message, "dose", text)
        return

    if state == S_EDIT_TIMES:
        valid, errors = _parse_times(text)
        if errors:
            await message.answer(f"❌ Не могу распознать: {', '.join(errors)}\nФормат: ЧЧ:ММ")
            return
        await _finish_edit(message, "times", ",".join(valid))
        return

    if state == S_EDIT_CODE:
        if len(text) < 2 or len(text) > 20:
            await message.answer("❌ Код от 2 до 20 символов")
            return
        await _finish_edit(message, "confirm_code", text.lower())
        return

    if state == S_EDIT_NOTES:
        notes = "" if text.lower() in ("нет", "no", "-") else text
        await _finish_edit(message, "notes", notes)
        return

    # ── Settings ──
    if state == S_SET_DELAY:
        try:
            mins = int(text)
            if not (1 <= mins <= 180):
                raise ValueError
        except ValueError:
            await message.answer("❌ Введи число от 1 до 180, например: 25")
            return
        db.update_user_setting(message.from_id, "confirmation_delay", mins)
        clear_state(message.from_id)
        await message.answer(
            f"✅ Задержка установлена: {mins} мин\n"
            f"Код буду спрашивать через {mins} минут после напоминания.",
            keyboard=main_menu_kb(),
        )
        return

    if state == S_SET_REPEAT:
        try:
            mins = int(text)
            if not (1 <= mins <= 60):
                raise ValueError
        except ValueError:
            await message.answer("❌ Введи число от 1 до 60, например: 7")
            return
        db.update_user_setting(message.from_id, "repeat_interval", mins)
        clear_state(message.from_id)
        await message.answer(
            f"✅ Частота повторов: каждые {mins} мин",
            keyboard=main_menu_kb(),
        )
        return

    if state == S_SET_FOLLOWUPS:
        try:
            n = int(text)
            if not (1 <= n <= 20):
                raise ValueError
        except ValueError:
            await message.answer("❌ Введи число от 1 до 20, например: 4")
            return
        db.update_user_setting(message.from_id, "max_followups", n)
        clear_state(message.from_id)
        await message.answer(
            f"✅ Максимум повторов: {n} раз\n"
            f"Итого сообщений на один приём: {n + 2} (напоминание + {n} повторов + финальное)",
            keyboard=main_menu_kb(),
        )
        return

    if state == S_SET_QUIET:
        t = text.lower()
        if t in ("нет", "no", "убрать", "отключить", "-"):
            db.update_user_setting(message.from_id, "quiet_hours", "")
            clear_state(message.from_id)
            await message.answer("✅ Тихие часы отключены.", keyboard=main_menu_kb())
            return
        try:
            start_str, end_str = t.split("-")
            sh, sm = map(int, start_str.strip().split(":"))
            eh, em = map(int, end_str.strip().split(":"))
            if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
                raise ValueError
        except Exception:
            await message.answer(
                "❌ Неверный формат. Пример: 23:00-07:00\n"
                "Или напиши 'нет' чтобы убрать тихие часы."
            )
            return
        db.update_user_setting(message.from_id, "quiet_hours",
                               f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}")
        clear_state(message.from_id)
        await message.answer(
            f"✅ Тихие часы: {sh:02d}:{sm:02d} — {eh:02d}:{em:02d}\n"
            "В это время напоминания приходить не будут.",
            keyboard=main_menu_kb(),
        )
        return

    if state == S_SET_TZ:
        import pytz
        tz_val = text.strip()
        try:
            pytz.timezone(tz_val)
        except Exception:
            await message.answer(
                "❌ Неверный часовой пояс.\n"
                "Пример: Europe/Moscow, Asia/Almaty"
            )
            return
        db.update_user_setting(message.from_id, "timezone", tz_val)
        await scheduler.update_user_timezone(bot.api, message.from_id, tz_val)
        clear_state(message.from_id)
        await message.answer(
            f"✅ Часовой пояс: {tz_val}\n"
            "Все напоминания перепланированы.",
            keyboard=main_menu_kb(),
        )
        return

    # ── Vacation ──
    if state == S_VAC_DATE:
        await _vac_date_input(message, text)
        return

    if state == S_VAC_NOTE:
        data = get_data(message.from_id)
        date_str = data.get("vac_date")
        note = text
        db.add_vacation_day(message.from_id, date_str, note)
        clear_state(message.from_id)
        label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")
        await message.answer(
            f"✅ {label} добавлен как выходной день.\n"
            + (f"📝 Заметка: {note}\n" if note else "")
            + "В этот день напоминания не придут 🏖",
            keyboard=main_menu_kb(),
        )
        return


def _parse_times(text: str) -> tuple[list, list]:
    """Разбирает '08:00, 14:30' в (['08:00','14:30'], errors)"""
    times_list = [t.strip() for t in text.split(",")]
    valid, errors = [], []
    for t in times_list:
        try:
            h, m = t.split(":")
            h, m = int(h), int(m)
            if 0 <= h <= 23 and 0 <= m <= 59:
                valid.append(f"{h:02d}:{m:02d}")
            else:
                errors.append(t)
        except Exception:
            errors.append(t)
    return valid, errors


async def _finish_edit(message: Message, field: str, value):
    data = get_data(message.from_id)
    med_id = data.get("edit_med_id")
    if not med_id:
        clear_state(message.from_id)
        await message.answer("❌ Потерял контекст редактирования, попробуй заново.",
                             keyboard=main_menu_kb())
        return
    med = db.get_medicine(med_id)
    clear_state(message.from_id)
    db.update_medicine_field(med_id, field, value)
    if field == "times":
        scheduler.cancel_medicine(med_id)
        await scheduler.schedule_medicine(bot.api, message.from_id, med_id)
    field_names = {"name": "Название", "dose": "Доза", "times": "Время",
                   "confirm_code": "Код", "notes": "Заметки"}
    display = value if field != "confirm_code" else "[скрыт]"
    await message.answer(
        f"✅ {field_names.get(field, field)} обновлено!\n"
        f"{med['name']} → {display}",
        keyboard=main_menu_kb(),
    )


async def _maybe_auto_code(message: Message):
    """Если пользователь просто написал слово/число — может быть кодом подтверждения."""
    if not message.text:
        return
    text = message.text.strip()
    # Длина 2–20, только буквы/цифры (рус/лат)
    if not (2 <= len(text) <= 20):
        return
    import re
    if not re.fullmatch(r"[a-zA-Zа-яА-Я0-9]+", text):
        return
    pending = db.get_pending_confirmations(message.from_id)
    if not pending:
        return
    code = text.lower()
    for p in pending:
        if p["confirm_code"] == code:
            await process_confirmation_code(message, code)
            return


# ──────────────────────────────────────────────
# MY MEDICINES
# ──────────────────────────────────────────────

@bot.on.message(text="💊 Мои лекарства")
async def show_medicines(message: Message):
    # Прерываем возможный FSM
    clear_state(message.from_id)

    meds = db.get_user_medicines(message.from_id)
    if not meds:
        await message.answer(
            "📭 У тебя пока нет добавленных лекарств.\n"
            "Нажми '➕ Добавить лекарство' чтобы начать!",
            keyboard=main_menu_kb(),
        )
        return

    await message.answer(f"💊 Твои лекарства ({len(meds)}):")
    for med in meds:
        status = "✅ Активно" if med["is_active"] else "⏸ На паузе"
        freq_text = format_frequency(med["frequency"], med["custom_days"], med["interval_days"])
        times_display = med["times"].replace(",", ", ")

        text = (
            f"💊 {med['name']} — {status}\n"
            f"💉 Доза: {med['dose']}\n"
            f"⏰ Время: {times_display}\n"
            f"📅 {freq_text}\n"
        )
        if med["notes"]:
            text += f"📝 {med['notes']}\n"
        await message.answer(text, keyboard=med_action_kb(med["id"]))


# ──────────────────────────────────────────────
# CONFIRM INTAKE
# ──────────────────────────────────────────────

@bot.on.message(text=["/confirm", "✅ Подтвердить приём"])
async def confirm_start(message: Message):
    clear_state(message.from_id)
    pending = db.get_pending_confirmations(message.from_id)
    if not pending:
        await message.answer(
            "🤔 Нет ожидающих подтверждений!\n"
            "Я спрошу код после наступления времени приёма.",
            keyboard=main_menu_kb(),
        )
        return

    text = "🔐 Подтверждение приёма:\n\n"
    for p in pending:
        dt = datetime.fromisoformat(p["scheduled_time"]).strftime("%H:%M")
        text += f"• {p['med_name']} ({p['dose']}) — {dt}\n"
    text += "\nВведи код для первого лекарства в списке:"
    await message.answer(text)


@bot.on.message(text="/code <code>")
async def enter_code_cmd(message: Message, code: str):
    await process_confirmation_code(message, code.strip().lower())


async def process_confirmation_code(message: Message, code: str):
    pending = db.get_pending_confirmations(message.from_id)
    if not pending:
        await message.answer("✅ Нет ожидающих подтверждений!", keyboard=main_menu_kb())
        return

    matched = None
    for p in pending:
        if p["confirm_code"] == code:
            matched = p
            break

    if matched:
        db.confirm_intake(matched["log_id"])
        streak = db.get_streak(message.from_id)
        response = random.choice(CONFIRMATION_SUCCESS).format(med=matched["med_name"])
        if streak in STREAK_MESSAGES:
            response += f"\n\n{STREAK_MESSAGES[streak]}"
        elif streak > 0 and streak % 5 == 0:
            response += f"\n\n🔥 {streak} дней подряд! Продолжай!"
        await message.answer(response, keyboard=main_menu_kb())
        scheduler.cancel_followups(matched["log_id"])
    else:
        attempts = db.increment_wrong_attempts(message.from_id)
        if attempts >= 3:
            await message.answer(
                "❌ Неверный код! Это уже 3-я попытка.\n"
                "💡 Подсказка: код ты придумал при добавлении лекарства.\n"
                "Попробуй ещё раз."
            )
        else:
            await message.answer("❌ Неверный код! Попробуй ещё раз.")


# ──────────────────────────────────────────────
# STATS
# ──────────────────────────────────────────────

@bot.on.message(text=["📊 Статистика", "/stats"])
async def show_stats(message: Message):
    clear_state(message.from_id)
    stats = db.get_user_stats(message.from_id)
    if not stats:
        await message.answer("📭 Статистика пока пустая. Начни принимать лекарства!",
                             keyboard=main_menu_kb())
        return

    streak = db.get_streak(message.from_id)
    text = "📊 Твоя статистика:\n\n"
    text += f"🔥 Текущая серия: {streak} дней\n\n"

    for s in stats:
        total = s["total"] or 0
        confirmed = s["confirmed"] or 0
        rate = int(confirmed / total * 100) if total > 0 else 0
        bar = "█" * (rate // 10) + "░" * (10 - rate // 10)
        text += f"💊 {s['name']}\n"
        text += f"   {bar} {rate}%\n"
        text += f"   Принято: {confirmed}/{total}\n\n"

    await message.answer(text, keyboard=main_menu_kb())


# ──────────────────────────────────────────────
# SETTINGS
# ──────────────────────────────────────────────

@bot.on.message(text="⚙️ Настройки")
async def settings(message: Message):
    clear_state(message.from_id)
    user = db.get_user(message.from_id)

    quiet = user.get("quiet_hours", "")
    delay = user.get("confirmation_delay", 30)
    repeat = user.get("repeat_interval", 10)
    followups = user.get("max_followups", 6)
    tz = user.get("timezone", "Europe/Moscow")

    await message.answer(
        f"⚙️ Настройки\n\n"
        f"⏱ Задержка до запроса кода: {delay} мин\n"
        f"🔔 Повторять каждые: {repeat} мин\n"
        f"🔁 Максимум повторов: {followups} раз\n"
        f"🌙 Тихие часы: {quiet or 'не заданы'}\n"
        f"🌍 Часовой пояс: {tz}\n\n"
        f"💡 Пропущенные напоминания автоматически закрываются в 00:00",
        keyboard=settings_kb(),
    )


# ──────────────────────────────────────────────
# VACATION
# ──────────────────────────────────────────────

@bot.on.message(text="🏖 Выходные дни")
async def vacation_menu(message: Message):
    clear_state(message.from_id)
    db.cleanup_old_vacation_days(message.from_id)
    days = db.get_vacation_days(message.from_id)

    if not days:
        await message.answer(
            "🏖 Выходные дни\n\n"
            "Дни когда тебя совсем не беспокоить — никаких напоминаний.\n\n"
            "Пока выходных нет. Выбери или введи дату:",
            keyboard=vacation_quick_kb(),
        )
    else:
        lines = []
        for d in days:
            label = datetime.strptime(d["date"], "%Y-%m-%d").strftime("%d.%m.%Y")
            note = f" — {d['note']}" if d.get("note") else ""
            lines.append(f"🏖 {label}{note}")
        await message.answer(
            "🏖 Выходные дни\n\n" + "\n".join(lines) + "\n\nНажми на день чтобы удалить его:",
            keyboard=vacation_list_kb(days),
        )


async def _vac_date_input(message: Message, text: str):
    """Обработка свободного ввода даты для выходного."""
    data = get_data(message.from_id)
    is_range = data.get("vac_range_mode", False)

    def parse_date(s: str):
        for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d"):
            try:
                return datetime.strptime(s.strip(), fmt).date()
            except Exception:
                pass
        return None

    if is_range:
        parts = text.split("-", 1)
        if len(parts) != 2:
            await message.answer("❌ Укажи диапазон: 01.01.2026-07.01.2026")
            return
        d_start = parse_date(parts[0])
        d_end = parse_date(parts[1])
        if not d_start or not d_end or d_end < d_start:
            await message.answer("❌ Неверные даты. Начало должно быть раньше конца.")
            return
        delta = (d_end - d_start).days + 1
        if delta > 30:
            await message.answer("❌ Максимум 30 дней подряд.")
            return
        added = 0
        for i in range(delta):
            d = (d_start + timedelta(i)).isoformat()
            if db.add_vacation_day(message.from_id, d):
                added += 1
        clear_state(message.from_id)
        await message.answer(
            f"✅ Добавлено {added} выходных дней\n"
            f"{d_start.strftime('%d.%m.%Y')} — {d_end.strftime('%d.%m.%Y')}",
            keyboard=main_menu_kb(),
        )
    else:
        d = parse_date(text)
        if not d:
            await message.answer(
                "❌ Не могу распознать дату.\n"
                "Используй формат ДД.ММ.ГГГГ, например 25.12.2025"
            )
            return
        if d < date_cls.today():
            await message.answer("❌ Нельзя добавить прошедшую дату.")
            return
        update_data(message.from_id, vac_date=d.isoformat(), vac_range_mode=False)
        set_state(message.from_id, S_VAC_NOTE)
        await message.answer(
            f"🏖 Дата: {d.strftime('%d.%m.%Y')}\n\n"
            "Хочешь добавить заметку? (необязательно)\n"
            "Например: отпуск, болею",
            keyboard=skip_kb(),
        )


# ──────────────────────────────────────────────
# SNOOZE / PAUSE / RESUME
# ──────────────────────────────────────────────

@bot.on.message(text=["/snooze", "/snooze <mins:int>"])
async def snooze_cmd(message: Message, mins: int = 15):
    mins = max(5, min(120, mins))
    db.snooze_user(message.from_id, mins)
    await message.answer(
        f"😴 Ок, отдыхай! Не буду беспокоить {mins} минут.\n"
        f"Следующее напоминание через {mins} мин.",
        keyboard=main_menu_kb(),
    )


@bot.on.message(text="/pause")
async def pause_all(message: Message):
    db.pause_all_medicines(message.from_id)
    await message.answer(
        "⏸ Все напоминания приостановлены.\n"
        "Используй /resume чтобы возобновить.",
        keyboard=main_menu_kb(),
    )


@bot.on.message(text="/resume")
async def resume_all(message: Message):
    db.resume_all_medicines(message.from_id)
    meds = db.get_user_medicines(message.from_id, active_only=True)
    for med in meds:
        await scheduler.schedule_medicine(bot.api, message.from_id, med["id"])
    await message.answer("▶️ Напоминания возобновлены!", keyboard=main_menu_kb())


# ══════════════════════════════════════════════════════════════════
#                    CALLBACK-КНОПКИ
# ══════════════════════════════════════════════════════════════════

@bot.on.raw_event(GroupEventType.MESSAGE_EVENT, dataclass=MessageEvent)
async def callback_handler(event: MessageEvent):
    """
    Единый обработчик всех нажатий callback-кнопок.
    event.object.payload — строка JSON, которую мы задавали в _cb(...).
    """
    try:
        payload = event.object.payload
        if isinstance(payload, str):
            payload = json.loads(payload)
    except Exception:
        await answer_event(event)
        return

    action = payload.get("a")
    user_id = event.object.user_id
    peer_id = event.object.peer_id

    # Helper для отправки НОВОГО сообщения из callback (в VK редактирование чужих сообщений
    # через callback-кнопку ограничено — отправляем новые, это проще и надёжнее)
    async def reply(text: str, keyboard: str = None):
        await bot.api.messages.send(
            peer_id=peer_id,
            message=text,
            keyboard=keyboard,
            random_id=random.randint(-(2**31), 2**31 - 1),
        )

    # ── Общие ──
    if action == "cancel":
        clear_state(user_id)
        await answer_event(event, "Отменено")
        return

    if action == "settings_cancel":
        clear_state(user_id)
        await answer_event(event, "Отменено")
        return

    # ── AddMed: выбор частоты ──
    if action == "freq":
        if get_state(user_id) != S_ADD_FREQ:
            await answer_event(event, "Сессия истекла")
            return
        freq = payload["f"]
        update_data(user_id, frequency=freq, custom_days="", interval_days=1)

        if freq == "custom":
            update_data(user_id, selected_days=[])
            set_state(user_id, S_ADD_CUSTOM)
            await reply("📅 Выбери дни недели:", keyboard=days_kb())
        elif freq == "interval":
            set_state(user_id, S_ADD_CUSTOM)
            await reply("🔢 Раз в сколько дней принимать?\nВведи число, например: 3")
        else:
            set_state(user_id, S_ADD_CODE)
            freq_text = format_frequency(freq)
            await reply(
                f"✅ Частота: {freq_text}\n\n"
                "Шаг 5/6: 🔐 Придумай секретный код подтверждения!\n\n"
                "Это слово или число которое я буду спрашивать через 30 минут после приёма.\n\n"
                "Пример: 'принял', '42', 'АСП'"
            )
        await answer_event(event)
        return

    # ── AddMed: переключение дня недели ──
    if action == "day":
        if get_state(user_id) != S_ADD_CUSTOM:
            await answer_event(event, "Сессия истекла")
            return
        day = payload["d"]
        data = get_data(user_id)
        selected = data.get("selected_days", []).copy()
        if day in selected:
            selected.remove(day)
        else:
            selected.append(day)
        update_data(user_id, selected_days=selected)
        # К сожалению, в VK обновить клавиатуру у существующего сообщения через callback
        # нельзя так же легко, как в Telegram. Отправляем новое сообщение с обновлённой
        # клавиатурой и показываем короткий snackbar.
        await answer_event(event)
        # Показываем обновлённый набор: присылаем новое сообщение с клавиатурой
        await reply(f"Выбрано: {', '.join(selected) or '—'}", keyboard=days_kb(selected))
        return

    if action == "days_done":
        data = get_data(user_id)
        selected = sorted(data.get("selected_days", []))
        if not selected:
            await answer_event(event, "⚠️ Выбери хотя бы один день!", alert=True)
            return
        update_data(user_id, custom_days=",".join(selected))
        set_state(user_id, S_ADD_CODE)
        freq_text = format_frequency("custom", ",".join(selected))
        await reply(
            f"✅ Частота: {freq_text}\n\n"
            "Шаг 5/6: 🔐 Придумай секретный код подтверждения!\n\n"
            "Пример: 'принял', '42', 'АСП'"
        )
        await answer_event(event)
        return

    # ── Medicine actions ──
    if action == "med_toggle":
        med_id = payload["id"]
        med = db.get_medicine(med_id)
        if not med or med["user_id"] != user_id:
            await answer_event(event, "Лекарство не найдено", alert=True)
            return
        new_state = not med["is_active"]
        db.toggle_medicine(med_id, new_state)
        if new_state:
            await scheduler.schedule_medicine(bot.api, user_id, med_id)
            await answer_event(event, f"▶️ {med['name']} возобновлено")
        else:
            scheduler.cancel_medicine(med_id)
            await answer_event(event, f"⏸ {med['name']} приостановлено")
        return

    if action == "med_delete":
        med_id = payload["id"]
        med = db.get_medicine(med_id)
        if not med or med["user_id"] != user_id:
            await answer_event(event, "Лекарство не найдено", alert=True)
            return
        await reply(
            f"⚠️ Удалить {med['name']}?\n"
            "Вся история приёма тоже будет удалена.",
            keyboard=delete_confirm_kb(med_id),
        )
        await answer_event(event)
        return

    if action == "med_del_ok":
        med_id = payload["id"]
        med = db.get_medicine(med_id)
        if med and med["user_id"] == user_id:
            scheduler.cancel_medicine(med_id)
            db.delete_medicine(med_id)
            await reply(f"🗑 {med['name']} удалено.", keyboard=main_menu_kb())
        await answer_event(event)
        return

    if action == "med_history":
        med_id = payload["id"]
        med = db.get_medicine(med_id)
        if not med or med["user_id"] != user_id:
            await answer_event(event, "Не найдено", alert=True)
            return
        history = db.get_med_history(med_id, limit=14)
        if not history:
            await answer_event(event, "Нет истории приёма", alert=True)
            return
        text = f"📊 История: {med['name']}\n\n"
        for h in history:
            icon = "✅" if h["confirmed"] else "❌"
            dt = datetime.fromisoformat(h["scheduled_time"]).strftime("%d.%m %H:%M")
            text += f"{icon} {dt}\n"
        await reply(text)
        await answer_event(event)
        return

    if action == "med_edit":
        med_id = payload["id"]
        med = db.get_medicine(med_id)
        if not med or med["user_id"] != user_id:
            await answer_event(event, "Лекарство не найдено", alert=True)
            return
        freq_text = format_frequency(med["frequency"], med["custom_days"], med["interval_days"])
        times_display = med["times"].replace(",", ", ")
        await reply(
            f"✏️ Редактирование: {med['name']}\n\n"
            f"💊 Название: {med['name']}\n"
            f"💉 Доза: {med['dose']}\n"
            f"⏰ Время: {times_display}\n"
            f"📅 Частота: {freq_text}\n"
            f"🔐 Код: [скрыт]\n"
            f"📝 Заметки: {med['notes'] or '—'}\n\n"
            "Что хочешь изменить?",
            keyboard=edit_field_kb(med_id),
        )
        await answer_event(event)
        return

    if action == "ef":  # edit field
        med_id = payload["id"]
        field = payload["f"]
        med = db.get_medicine(med_id)
        if not med or med["user_id"] != user_id:
            await answer_event(event, "Не найдено", alert=True)
            return
        update_data(user_id, edit_med_id=med_id, edit_field=field)
        prompts = {
            "name": (S_EDIT_NAME, "✏️ Введи новое название лекарства:"),
            "dose": (S_EDIT_DOSE, "💉 Введи новую дозировку:\nПример: 1 таблетка, 500мг"),
            "times": (S_EDIT_TIMES,
                      "⏰ Введи новое время приёма через запятую:\nПример: 08:00, 20:00"),
            "code": (S_EDIT_CODE, "🔐 Введи новый секретный код:\nОт 2 до 20 символов"),
            "notes": (S_EDIT_NOTES, "📝 Введи новые заметки:\nИли напиши 'нет' чтобы очистить"),
        }
        new_state, prompt = prompts[field]
        set_state(user_id, new_state)
        await reply(prompt, keyboard=cancel_kb())
        await answer_event(event)
        return

    # ── Settings ──
    if action == "s":
        what = payload["v"]
        if what == "delay":
            set_state(user_id, S_SET_DELAY)
            await reply(
                "⏱ Задержка до запроса кода\n\n"
                "Через сколько минут после напоминания спрашивать код?\n"
                "Напиши любое число от 1 до 180, или выбери:",
                keyboard=quick_values_kb([10, 15, 20, 30, 45, 60], "qdelay"),
            )
        elif what == "repeat":
            set_state(user_id, S_SET_REPEAT)
            await reply(
                "🔔 Частота повторных напоминаний\n\n"
                "Как часто повторять если нет ответа?\n"
                "Напиши число от 1 до 60, или выбери:",
                keyboard=quick_values_kb([3, 5, 10, 15, 20, 30], "qrepeat"),
            )
        elif what == "followups":
            set_state(user_id, S_SET_FOLLOWUPS)
            await reply(
                "🔁 Максимум повторных напоминаний\n\n"
                "Сколько раз напоминать если нет ответа?\n"
                "После этого приём будет отмечен как ❌ пропущен.\n"
                "Напиши число от 1 до 20, или выбери:",
                keyboard=quick_values_kb([2, 3, 5, 6, 10], "qfollow", label="раз"),
            )
        elif what == "quiet":
            set_state(user_id, S_SET_QUIET)
            await reply(
                "🌙 Тихие часы\n\n"
                "В это время напоминания не будут отправляться.\n"
                "Введи в формате 23:00-07:00\n"
                "Или напиши 'нет' чтобы убрать тихие часы.",
                keyboard=cancel_kb(),
            )
        elif what == "timezone":
            set_state(user_id, S_SET_TZ)
            await reply(
                "🌍 Часовой пояс\n\n"
                "Выбери из списка или напиши вручную:\n"
                "Europe/Moscow, Asia/Almaty, Europe/London\n\n"
                "Это влияет на время всех напоминаний и тихих часов.",
                keyboard=tz_kb(),
            )
        elif what == "reset":
            await reply("⚠️ Сбросить всю статистику?", keyboard=reset_confirm_kb())
        await answer_event(event)
        return

    # Быстрые настройки
    if action == "qdelay":
        v = int(payload["v"])
        db.update_user_setting(user_id, "confirmation_delay", v)
        clear_state(user_id)
        await reply(f"✅ Задержка установлена: {v} мин", keyboard=main_menu_kb())
        await answer_event(event)
        return

    if action == "qrepeat":
        v = int(payload["v"])
        db.update_user_setting(user_id, "repeat_interval", v)
        clear_state(user_id)
        await reply(f"✅ Повтор каждые: {v} мин", keyboard=main_menu_kb())
        await answer_event(event)
        return

    if action == "qfollow":
        v = int(payload["v"])
        db.update_user_setting(user_id, "max_followups", v)
        clear_state(user_id)
        await reply(
            f"✅ Максимум повторов: {v} раз\n"
            f"Итого сообщений на один приём: {v + 2}",
            keyboard=main_menu_kb(),
        )
        await answer_event(event)
        return

    if action == "set_tz":
        import pytz
        tz_val = payload["tz"]
        try:
            pytz.timezone(tz_val)
        except Exception:
            await answer_event(event, "Неверный часовой пояс", alert=True)
            return
        db.update_user_setting(user_id, "timezone", tz_val)
        await scheduler.update_user_timezone(bot.api, user_id, tz_val)
        clear_state(user_id)
        await reply(
            f"✅ Часовой пояс: {tz_val}\n"
            "Все напоминания перепланированы по новому времени.",
            keyboard=main_menu_kb(),
        )
        await answer_event(event)
        return

    if action == "confirm_reset":
        db.reset_user_stats(user_id)
        await reply("✅ Статистика сброшена.", keyboard=main_menu_kb())
        await answer_event(event)
        return

    # ── Vacation ──
    if action == "vac_add":
        date_str = payload["d"]
        update_data(user_id, vac_date=date_str)
        set_state(user_id, S_VAC_NOTE)
        label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")
        await reply(
            f"🏖 Добавляю выходной: {label}\n\n"
            "Хочешь добавить заметку? (необязательно)\n"
            "Например: отпуск, командировка, плохо себя чувствую",
            keyboard=skip_kb(),
        )
        await answer_event(event)
        return

    if action == "vac_note_skip":
        data = get_data(user_id)
        date_str = data.get("vac_date")
        if date_str:
            db.add_vacation_day(user_id, date_str, "")
            clear_state(user_id)
            label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")
            await reply(
                f"✅ {label} добавлен как выходной день.\n"
                "В этот день напоминания не придут 🏖",
                keyboard=main_menu_kb(),
            )
        await answer_event(event)
        return

    if action == "vac_open":
        await reply("Выбери или введи дату выходного дня:", keyboard=vacation_quick_kb())
        await answer_event(event)
        return

    if action == "vac_manual":
        set_state(user_id, S_VAC_DATE)
        update_data(user_id, vac_range_mode=False)
        await reply(
            "✏️ Введи дату в формате ДД.ММ.ГГГГ\n"
            "Например: 25.12.2025",
            keyboard=cancel_kb(),
        )
        await answer_event(event)
        return

    if action == "vac_range":
        set_state(user_id, S_VAC_DATE)
        update_data(user_id, vac_range_mode=True)
        await reply(
            "🗓 Введи диапазон дат в формате ДД.ММ.ГГГГ-ДД.ММ.ГГГГ\n"
            "Например: 01.01.2026-07.01.2026\n\n"
            "Максимум 30 дней подряд.",
            keyboard=cancel_kb(),
        )
        await answer_event(event)
        return

    if action == "vac_del":
        date_str = payload["d"]
        removed = db.remove_vacation_day(user_id, date_str)
        label = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")
        if removed:
            await answer_event(event, f"✅ {label} удалён")
        else:
            await answer_event(event, "Уже удалён")
        # Обновляем список
        db.cleanup_old_vacation_days(user_id)
        days = db.get_vacation_days(user_id)
        if days:
            await reply("🏖 Обновлённый список:", keyboard=vacation_list_kb(days))
        else:
            await reply("🏖 Список выходных пуст.", keyboard=vacation_quick_kb())
        return

    # Неизвестное действие — просто подтверждаем
    await answer_event(event)


# ──────────────────────────────────────────────
# РЕГИСТРАЦИЯ FSM-ДИСПЕТЧЕРА
# ──────────────────────────────────────────────
# Важно: регистрируем после ВСЕХ конкретных @bot.on.message(text=...) хендлеров,
# чтобы они имели приоритет. Диспетчер сработает только если ни один
# конкретный text-фильтр не подошёл — и тогда проверит активное FSM-состояние.
bot.on.message()(fsm_dispatcher)


# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────

# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────

# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────

async def _on_startup():
    """Инициализация БД и scheduler после запуска event loop."""
    db.init_db()
    await scheduler.start(bot.api)
    logger.info("MedBot VK запущен")


if __name__ == "__main__":
    # vkbottle сам создаёт event loop через bot.run_forever().
    # НЕ оборачиваем в asyncio.run() — иначе "event loop already running".
    # loop_wrapper.on_startup — список корутин, которые vkbottle выполнит
    # после запуска event loop, но до начала polling.
    bot.loop_wrapper.on_startup.append(_on_startup())
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        logger.info("Бот остановлен пользователем")
