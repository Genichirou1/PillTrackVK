"""
Планировщик напоминаний — APScheduler (VK версия)
"""

import asyncio
import logging
import random
from datetime import datetime, timedelta, date
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

import db

logger = logging.getLogger(__name__)

_scheduler = AsyncIOScheduler(timezone="Europe/Moscow")  # default; задачи используют tz пользователя
_followup_tasks: dict = {}  # log_id -> asyncio.Task

NAGGING_REMINDERS = [
    "💊 {med} — время принять {dose}!\n📝 {notes}",
    "🔔 Эй, не забудь! {med} {dose} ждёт тебя!",
    "⏰ Пора принять {med} ({dose})!\n\nПодтверди приём кодом через 30 минут.",
    "🚨 НАПОМИНАНИЕ: {med} {dose}!\n💡 Сразу после приёма запомни свой код.",
    "💉 {med} {dose} — здоровье важнее всего!",
]

FOLLOWUP_MSGS = [
    "😤 Ты подтвердил приём {med}? Нет? Тогда введи код!\n/confirm или просто напиши код.",
    "🔔🔔 ВТОРОЙ ЗВОНОК! {med} — код не введён! Попытка #{attempt}",
    "😡 Я ОЧЕНЬ настойчивый! {med} всё ещё без подтверждения!\n/confirm",
    "🆘 Попытка #{attempt}: {med} требует кода! Ты принял таблетку? /confirm",
    "🤖 БИПБИПБИП! {med} ждёт код уже {minutes} минут! /confirm",
    "😱 ЭЙ! Я не дам тебе покоя пока не получу код от {med}! Попытка #{attempt}",
]

MAX_FOLLOWUPS = 6


async def _send(api, user_id: int, text: str):
    """
    Универсальная отправка сообщения через VK API.
    `api` — объект API vkbottle (bot.api). У каждого messages.send обязателен random_id.
    """
    await api.messages.send(
        user_id=user_id,
        message=text,
        random_id=random.randint(-(2**31), 2**31 - 1),
    )


async def start(api):
    """Запуск планировщика и загрузка существующих лекарств.
    `api` — bot.api (vkbottle)."""
    _scheduler.start()
    logger.info("Scheduler started")

    # Глобальный чекер каждую минуту (для every_other / interval)
    _scheduler.add_job(
        check_all_medicines,
        "interval",
        minutes=1,
        args=[api],
        id="global_checker",
        replace_existing=True,
    )

    # Midnight reset — закрывает все незакрытые напоминания прошедшего дня
    _scheduler.add_job(
        midnight_reset,
        CronTrigger(hour=0, minute=0),
        args=[api],
        id="midnight_reset",
        replace_existing=True,
    )

    # Загружаем существующие лекарства
    meds = db.get_all_active_medicines()
    for med in meds:
        await _schedule_single(api, med["user_id"], med["id"])

    logger.info(f"Loaded {len(meds)} medicines")


async def midnight_reset(api):
    """В 00:00 — закрываем все незакрытые напоминания вчерашнего дня и уведомляем пользователей."""
    yesterday_start = f"{date.today() - timedelta(days=1)} 00:00:00"
    yesterday_end = f"{date.today() - timedelta(days=1)} 23:59:59"

    expired = db.get_expired_logs(yesterday_start, yesterday_end)

    by_user: dict[int, list] = {}
    for log in expired:
        by_user.setdefault(log["user_id"], []).append(log)

    for user_id, logs in by_user.items():
        for log in logs:
            cancel_followups(log["id"])

        db.close_expired_logs(yesterday_start, yesterday_end)

        names = ", ".join(l["med_name"] for l in logs)
        try:
            await _send(
                api,
                user_id,
                f"🌅 Новый день!\n\n"
                f"Вчера не были подтверждены: {names}.\n"
                f"Они отмечены как ❌ пропущены.\n\n"
                f"Сегодня — новый шанс! 💪",
            )
        except Exception as e:
            logger.warning(f"midnight_reset notify failed for {user_id}: {e}")

    logger.info(f"midnight_reset: закрыто {len(expired)} логов")


async def schedule_medicine(api, user_id: int, med_id: int):
    await _schedule_single(api, user_id, med_id)


async def _schedule_single(api, user_id: int, med_id: int):
    med = db.get_medicine(med_id)
    if not med or not med["is_active"]:
        return

    user = db.get_user(user_id)
    tz_str = user.get("timezone", "Europe/Moscow")
    try:
        user_tz = pytz.timezone(tz_str)
    except Exception:
        user_tz = pytz.timezone("Europe/Moscow")

    times = med["times"].split(",")
    freq = med["frequency"]

    for t in times:
        try:
            h, m = map(int, t.split(":"))
        except Exception:
            continue

        job_id = f"med_{med_id}_{t.replace(':', '')}"

        if freq == "daily":
            trigger = CronTrigger(hour=h, minute=m, timezone=user_tz)
        elif freq == "weekdays":
            trigger = CronTrigger(day_of_week="mon-fri", hour=h, minute=m, timezone=user_tz)
        elif freq == "weekends":
            trigger = CronTrigger(day_of_week="sat,sun", hour=h, minute=m, timezone=user_tz)
        elif freq == "custom" and med["custom_days"]:
            days = med["custom_days"].split(",")
            day_map = {"1": "mon", "2": "tue", "3": "wed", "4": "thu",
                       "5": "fri", "6": "sat", "7": "sun"}
            cron_days = ",".join(day_map.get(d, d) for d in days)
            trigger = CronTrigger(day_of_week=cron_days, hour=h, minute=m, timezone=user_tz)
        else:
            trigger = CronTrigger(hour=h, minute=m, timezone=user_tz)

        _scheduler.add_job(
            send_reminder,
            trigger=trigger,
            args=[api, user_id, med_id, t],
            id=job_id,
            replace_existing=True,
        )

    logger.info(f"Scheduled medicine {med['name']} (id={med_id})")


async def check_all_medicines(api):
    """Every-other-day / interval checker"""
    meds = db.get_all_active_medicines()
    now = datetime.now()

    for med in meds:
        if med["frequency"] not in ("every_other", "interval"):
            continue

        times = med["times"].split(",")
        for t in times:
            try:
                h, m = map(int, t.split(":"))
            except Exception:
                continue

            if now.hour != h or now.minute != m:
                continue

            should_send = False

            if med["frequency"] == "every_other":
                log = db.get_med_history(med["id"], limit=1)
                if not log:
                    should_send = True
                else:
                    last = datetime.fromisoformat(log[0]["scheduled_time"])
                    delta = (now.date() - last.date()).days
                    should_send = delta >= 2

            elif med["frequency"] == "interval":
                interval = med["interval_days"] or 1
                log = db.get_med_history(med["id"], limit=1)
                if not log:
                    should_send = True
                else:
                    last = datetime.fromisoformat(log[0]["scheduled_time"])
                    delta = (now.date() - last.date()).days
                    should_send = delta >= interval

            if should_send:
                await send_reminder(api, med["user_id"], med["id"], t)


async def send_reminder(api, user_id: int, med_id: int, time_str: str):
    """Send the initial reminder"""
    if db.is_snoozed(user_id) or db.is_quiet_hours(user_id) or db.is_vacation_day(user_id):
        logger.info(f"Skipping reminder for user {user_id} (snoozed/quiet/vacation)")
        return

    med = db.get_medicine(med_id)
    if not med or not med["is_active"]:
        return

    scheduled_time = datetime.now().replace(
        hour=int(time_str.split(":")[0]),
        minute=int(time_str.split(":")[1]),
        second=0,
        microsecond=0,
    ).isoformat()

    log_id = db.create_intake_log(med_id, user_id, scheduled_time)

    user = db.get_user(user_id)
    delay_mins = user.get("confirmation_delay", 30)

    notes_line = f"\n📝 {med['notes']}" if med.get("notes") else ""

    msg = random.choice(NAGGING_REMINDERS).format(
        med=med["name"],
        dose=med["dose"],
        notes=med["notes"] or "",
    )

    # Если шаблон содержал {notes} но заметок нет — удалим пустую строку
    msg = msg.replace("\n📝 \n", "\n").rstrip("\n📝 ")

    try:
        await _send(
            api,
            user_id,
            f"{msg}{notes_line}\n\n"
            f"⏱ Через {delay_mins} минут я попрошу твой код подтверждения.",
        )
    except Exception as e:
        logger.error(f"Failed to send reminder: {e}")
        return

    # Запускаем цикл follow-up
    task = asyncio.create_task(
        _followup_loop(api, user_id, med_id, log_id, med["name"], delay_mins)
    )
    _followup_tasks[log_id] = task


async def _followup_loop(api, user_id: int, med_id: int, log_id: int,
                         med_name: str, initial_delay: int):
    """Nagging follow-up loop"""
    await asyncio.sleep(initial_delay * 60)

    user = db.get_user(user_id)
    repeat_interval = user.get("repeat_interval", 10)
    max_followups = user.get("max_followups", 6)

    for attempt in range(1, max_followups + 1):
        log = db.get_log(log_id)
        if not log or log["confirmed"]:
            return

        if db.is_snoozed(user_id) or db.is_quiet_hours(user_id) or db.is_vacation_day(user_id):
            await asyncio.sleep(repeat_interval * 60)
            continue

        db.increment_reminder_count(log_id)

        med = db.get_medicine(med_id)
        if not med:
            return

        minutes_elapsed = initial_delay + (attempt - 1) * repeat_interval

        msg = random.choice(FOLLOWUP_MSGS).format(
            med=med_name,
            attempt=attempt,
            minutes=minutes_elapsed,
        )

        try:
            await _send(api, user_id, msg)
        except Exception as e:
            logger.error(f"Follow-up send error: {e}")
            return

        await asyncio.sleep(repeat_interval * 60)

    # Финальное сообщение после всех попыток
    log = db.get_log(log_id)
    if log and not log["confirmed"]:
        med = db.get_medicine(med_id)
        if med:
            try:
                await _send(
                    api,
                    user_id,
                    f"😞 Я перестаю напоминать о {med_name} на сегодня.\n"
                    f"Отмечено как ❌ пропущено.\n\n"
                    f"Пожалуйста, не пропускай лекарства — это важно для твоего здоровья! 💙",
                )
            except Exception:
                pass


def cancel_followups(log_id: int):
    """Cancel follow-up reminders for a confirmed intake"""
    task = _followup_tasks.pop(log_id, None)
    if task:
        task.cancel()
        logger.info(f"Cancelled followups for log {log_id}")


async def update_user_timezone(api, user_id: int, tz_str: str):
    """Reschedule all jobs for a user when they change timezone."""
    meds = db.get_user_medicines(user_id, active_only=True)
    for med in meds:
        cancel_medicine(med["id"])
        await _schedule_single(api, user_id, med["id"])
    logger.info(f"Rescheduled {len(meds)} medicines for user {user_id} with tz={tz_str}")


def cancel_medicine(med_id: int):
    """Cancel all scheduled jobs for a medicine"""
    jobs = _scheduler.get_jobs()
    for job in jobs:
        if job.id.startswith(f"med_{med_id}_"):
            job.remove()
    logger.info(f"Cancelled all jobs for medicine {med_id}")
