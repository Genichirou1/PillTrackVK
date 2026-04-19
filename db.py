"""
Database layer — SQLite
"""

import logging
import sqlite3
from datetime import datetime, timedelta
from contextlib import contextmanager
import config

DB_PATH = config.DB_PATH
logger = logging.getLogger(__name__)

@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()

def init_db():
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            full_name TEXT,
            username TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            confirmation_delay INTEGER DEFAULT 30,
            repeat_interval INTEGER DEFAULT 10,
            max_followups INTEGER DEFAULT 6,
            timezone TEXT DEFAULT 'Europe/Moscow',
            quiet_hours TEXT DEFAULT '',
            snooze_until TEXT DEFAULT NULL,
            wrong_attempts INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS medicines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            dose TEXT NOT NULL,
            times TEXT NOT NULL,
            frequency TEXT NOT NULL,
            custom_days TEXT DEFAULT '',
            interval_days INTEGER DEFAULT 1,
            confirm_code TEXT NOT NULL,
            notes TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY(user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS intake_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            medicine_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            scheduled_time TEXT NOT NULL,
            confirmed INTEGER DEFAULT 0,
            confirmed_at TEXT DEFAULT NULL,
            reminder_count INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            FOREIGN KEY(medicine_id) REFERENCES medicines(id)
        );

        CREATE TABLE IF NOT EXISTS streaks (
            user_id INTEGER PRIMARY KEY,
            current_streak INTEGER DEFAULT 0,
            best_streak INTEGER DEFAULT 0,
            last_confirmed_date TEXT DEFAULT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS vacation_days (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            note TEXT DEFAULT '',
            UNIQUE(user_id, date),
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        """)
        _migrate(c)
    logger.info("DB initialized")
    
def _migrate(c):
    """Добавляет новые колонки в существующую БД."""
    migrations = [
        ("users", "timezone",     "TEXT DEFAULT 'Europe/Moscow'"),
        ("users", "max_followups","INTEGER DEFAULT 6"),
    ]
    for table, column, definition in migrations:
        try:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            logger.info(f"Migration: added column {column} to {table}")
        except Exception:
            pass  # Колонка уже существует — игнорируем
# ── USERS ──

def ensure_user(user_id: int, full_name: str, username: str = None):
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO users (id, full_name, username) VALUES (?, ?, ?)",
            (user_id, full_name, username)
        )
        c.execute(
            "UPDATE users SET full_name=?, username=? WHERE id=?",
            (full_name, username, user_id)
        )
        c.execute("INSERT OR IGNORE INTO streaks (user_id) VALUES (?)", (user_id,))

def get_user(user_id: int) -> dict:
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(row) if row else {}

def update_user_setting(user_id: int, key: str, value):
    allowed = {"confirmation_delay", "repeat_interval", "quiet_hours", "max_followups", "timezone"}
    if key not in allowed:
        return
    with conn() as c:
        c.execute(f"UPDATE users SET {key}=? WHERE id=?", (value, user_id))

def snooze_user(user_id: int, minutes: int):
    snooze_until = (datetime.now() + timedelta(minutes=minutes)).isoformat()
    with conn() as c:
        c.execute("UPDATE users SET snooze_until=? WHERE id=?", (snooze_until, user_id))

def is_snoozed(user_id: int) -> bool:
    user = get_user(user_id)
    if not user.get("snooze_until"):
        return False
    snooze_until = datetime.fromisoformat(user["snooze_until"])
    return datetime.now() < snooze_until

def is_quiet_hours(user_id: int) -> bool:
    user = get_user(user_id)
    quiet = user.get("quiet_hours", "")
    if not quiet or "-" not in quiet:
        return False
    try:
        start_str, end_str = quiet.split("-")
        sh, sm = map(int, start_str.split(":"))
        eh, em = map(int, end_str.split(":"))
        now = datetime.now()
        current = now.hour * 60 + now.minute
        start = sh * 60 + sm
        end = eh * 60 + em
        if start > end:  # overnight
            return current >= start or current < end
        return start <= current < end
    except:
        return False

def increment_wrong_attempts(user_id: int) -> int:
    with conn() as c:
        c.execute("UPDATE users SET wrong_attempts = wrong_attempts + 1 WHERE id=?", (user_id,))
        row = c.execute("SELECT wrong_attempts FROM users WHERE id=?", (user_id,)).fetchone()
        return row["wrong_attempts"] if row else 0

def reset_wrong_attempts(user_id: int):
    with conn() as c:
        c.execute("UPDATE users SET wrong_attempts=0 WHERE id=?", (user_id,))

def reset_user_stats(user_id: int):
    with conn() as c:
        c.execute("DELETE FROM intake_logs WHERE user_id=?", (user_id,))
        c.execute("UPDATE streaks SET current_streak=0, best_streak=0, last_confirmed_date=NULL WHERE user_id=?", (user_id,))

def pause_all_medicines(user_id: int):
    with conn() as c:
        c.execute("UPDATE medicines SET is_active=0 WHERE user_id=?", (user_id,))

def resume_all_medicines(user_id: int):
    with conn() as c:
        c.execute("UPDATE medicines SET is_active=1 WHERE user_id=?", (user_id,))

# ── MEDICINES ──

def add_medicine(user_id, name, dose, times, frequency, custom_days, interval_days, confirm_code, notes) -> int:
    with conn() as c:
        cur = c.execute(
            """INSERT INTO medicines (user_id, name, dose, times, frequency, custom_days, interval_days, confirm_code, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, name, dose, times, frequency, custom_days, interval_days, confirm_code, notes)
        )
        return cur.lastrowid

def get_medicine(med_id: int) -> dict:
    with conn() as c:
        row = c.execute("SELECT * FROM medicines WHERE id=?", (med_id,)).fetchone()
        return dict(row) if row else None

def get_user_medicines(user_id: int, active_only: bool = False) -> list:
    with conn() as c:
        query = "SELECT * FROM medicines WHERE user_id=?"
        if active_only:
            query += " AND is_active=1"
        query += " ORDER BY created_at"
        rows = c.execute(query, (user_id,)).fetchall()
        return [dict(r) for r in rows]

def get_all_active_medicines() -> list:
    with conn() as c:
        rows = c.execute(
            "SELECT m.*, u.confirmation_delay, u.repeat_interval FROM medicines m "
            "JOIN users u ON m.user_id = u.id WHERE m.is_active=1"
        ).fetchall()
        return [dict(r) for r in rows]

def update_medicine_field(med_id: int, field: str, value):
    allowed = {"name", "dose", "times", "confirm_code", "notes"}
    if field not in allowed:
        return
    with conn() as c:
        c.execute(f"UPDATE medicines SET {field}=? WHERE id=?", (value, med_id))

def toggle_medicine(med_id: int, is_active: bool):
    with conn() as c:
        c.execute("UPDATE medicines SET is_active=? WHERE id=?", (int(is_active), med_id))

def delete_medicine(med_id: int):
    with conn() as c:
        c.execute("DELETE FROM intake_logs WHERE medicine_id=?", (med_id,))
        c.execute("DELETE FROM medicines WHERE id=?", (med_id,))

# ── INTAKE LOGS ──

def create_intake_log(medicine_id: int, user_id: int, scheduled_time: str) -> int:
    # Check if log already exists for this time
    with conn() as c:
        existing = c.execute(
            "SELECT id FROM intake_logs WHERE medicine_id=? AND scheduled_time=?",
            (medicine_id, scheduled_time)
        ).fetchone()
        if existing:
            return existing["id"]
        
        cur = c.execute(
            "INSERT INTO intake_logs (medicine_id, user_id, scheduled_time) VALUES (?, ?, ?)",
            (medicine_id, user_id, scheduled_time)
        )
        return cur.lastrowid

def confirm_intake(log_id: int):
    with conn() as c:
        c.execute(
            "UPDATE intake_logs SET confirmed=1, confirmed_at=? WHERE id=?",
            (datetime.now().isoformat(), log_id)
        )
        row = c.execute("SELECT user_id FROM intake_logs WHERE id=?", (log_id,)).fetchone()
        if row:
            _update_streak(row["user_id"], c)

def _update_streak(user_id: int, c):
    today = datetime.now().date().isoformat()
    streak_row = c.execute("SELECT * FROM streaks WHERE user_id=?", (user_id,)).fetchone()
    
    if not streak_row:
        c.execute("INSERT INTO streaks (user_id, current_streak, best_streak, last_confirmed_date) VALUES (?, 1, 1, ?)", 
                  (user_id, today))
        return
    
    last = streak_row["last_confirmed_date"]
    current = streak_row["current_streak"]
    best = streak_row["best_streak"]
    
    if last == today:
        return  # Already counted today
    
    yesterday = (datetime.now().date() - timedelta(days=1)).isoformat()
    if last == yesterday:
        current += 1
    else:
        current = 1
    
    best = max(best, current)
    c.execute(
        "UPDATE streaks SET current_streak=?, best_streak=?, last_confirmed_date=? WHERE user_id=?",
        (current, best, today, user_id)
    )

def increment_reminder_count(log_id: int):
    with conn() as c:
        c.execute("UPDATE intake_logs SET reminder_count = reminder_count + 1 WHERE id=?", (log_id,))

def get_pending_confirmations(user_id: int) -> list:
    """Get unconfirmed logs from last 24 hours (excluding midnight-closed ones)."""
    cutoff = (datetime.now() - timedelta(hours=24)).isoformat()
    with conn() as c:
        rows = c.execute(
            """SELECT l.id as log_id, l.scheduled_time, l.reminder_count,
                      m.name as med_name, m.dose, m.confirm_code, m.id as med_id
               FROM intake_logs l
               JOIN medicines m ON l.medicine_id = m.id
               WHERE l.user_id=? AND l.confirmed=0
                 AND l.reminder_count != -1
                 AND l.scheduled_time > ?
               ORDER BY l.scheduled_time""",
            (user_id, cutoff)
        ).fetchall()
        return [dict(r) for r in rows]

def get_med_history(med_id: int, limit: int = 14) -> list:
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM intake_logs WHERE medicine_id=? ORDER BY scheduled_time DESC LIMIT ?",
            (med_id, limit)
        ).fetchall()
        return [dict(r) for r in rows]

def get_log(log_id: int) -> dict:
    with conn() as c:
        row = c.execute("SELECT * FROM intake_logs WHERE id=?", (log_id,)).fetchone()
        return dict(row) if row else None

def get_expired_logs(date_start: str, date_end: str) -> list:
    """Незакрытые логи за указанный диапазон дат (для midnight reset)."""
    with conn() as c:
        rows = c.execute(
            """SELECT l.id, l.user_id, l.medicine_id, l.scheduled_time,
                      m.name as med_name
               FROM intake_logs l
               JOIN medicines m ON l.medicine_id = m.id
               WHERE l.confirmed = 0
                 AND l.scheduled_time BETWEEN ? AND ?""",
            (date_start, date_end)
        ).fetchall()
        return [dict(r) for r in rows]

def close_expired_logs(date_start: str, date_end: str):
    """Отмечаем незакрытые логи как пропущенные (confirmed остаётся 0, просто они уже не pending)."""
    # Мы используем отдельное поле expired чтобы не путать с confirmed
    with conn() as c:
        c.execute(
            """UPDATE intake_logs SET reminder_count = -1
               WHERE confirmed = 0
                 AND scheduled_time BETWEEN ? AND ?""",
            (date_start, date_end)
        )

# ── VACATION DAYS ──

def add_vacation_day(user_id: int, date: str, note: str = "") -> bool:
    """Добавить выходной день. date — строка YYYY-MM-DD. Возвращает False если уже есть."""
    try:
        with conn() as c:
            c.execute(
                "INSERT INTO vacation_days (user_id, date, note) VALUES (?, ?, ?)",
                (user_id, date, note)
            )
        return True
    except sqlite3.IntegrityError:
        return False

def remove_vacation_day(user_id: int, date: str) -> bool:
    with conn() as c:
        cur = c.execute(
            "DELETE FROM vacation_days WHERE user_id=? AND date=?",
            (user_id, date)
        )
        return cur.rowcount > 0

def get_vacation_days(user_id: int, from_date: str = None) -> list:
    """Список предстоящих (и сегодняшних) выходных дней."""
    from_date = from_date or datetime.now().date().isoformat()
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM vacation_days WHERE user_id=? AND date >= ? ORDER BY date",
            (user_id, from_date)
        ).fetchall()
        return [dict(r) for r in rows]

def is_vacation_day(user_id: int, date: str = None) -> bool:
    date = date or datetime.now().date().isoformat()
    with conn() as c:
        row = c.execute(
            "SELECT id FROM vacation_days WHERE user_id=? AND date=?",
            (user_id, date)
        ).fetchone()
        return row is not None

def cleanup_old_vacation_days(user_id: int):
    """Удалить прошедшие выходные дни."""
    today = datetime.now().date().isoformat()
    with conn() as c:
        c.execute(
            "DELETE FROM vacation_days WHERE user_id=? AND date < ?",
            (user_id, today)
        )

# ── STATS & STREAKS ──

def get_user_stats(user_id: int) -> list:
    with conn() as c:
        rows = c.execute(
            """SELECT m.name, COUNT(l.id) as total, SUM(l.confirmed) as confirmed
               FROM medicines m
               LEFT JOIN intake_logs l ON m.id = l.medicine_id
               WHERE m.user_id=?
               GROUP BY m.id, m.name
               HAVING total > 0""",
            (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]

def get_streak(user_id: int) -> int:
    with conn() as c:
        row = c.execute("SELECT current_streak FROM streaks WHERE user_id=?", (user_id,)).fetchone()
        return row["current_streak"] if row else 0
