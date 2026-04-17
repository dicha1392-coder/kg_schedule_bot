import sqlite3
import os
from typing import Optional

DB_PATH = os.path.join(os.path.dirname(__file__), 'schedule.db')


class Database:
    def __init__(self):
        self.conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_tables()

    def _init_tables(self):
        # ── Старые таблицы (Cyclic Tasks) ──
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id     INTEGER NOT NULL,
                day_of_week INTEGER NOT NULL,
                name        TEXT NOT NULL,
                start_time  TEXT NOT NULL,
                end_time    TEXT NOT NULL,
                description TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS chats (
                chat_id     INTEGER PRIMARY KEY,
                chat_title  TEXT DEFAULT '',
                timezone    TEXT DEFAULT 'Europe/Moscow',
                oe_start_date TEXT DEFAULT NULL
            );

            CREATE TABLE IF NOT EXISTS group_admins (
                user_id   INTEGER PRIMARY KEY,
                username  TEXT DEFAULT '',
                full_name TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        
        # ── Новые таблицы (Events, Todos, Confirmations) ──
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS event_tasks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id     INTEGER NOT NULL,
                name        TEXT NOT NULL,
                event_date  TEXT NOT NULL,
                event_time  TEXT NOT NULL,
                admin_notify_minutes  TEXT NOT NULL,
                player_notify_minutes TEXT NOT NULL,
                description TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS daily_todos (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id      INTEGER NOT NULL,
                date         TEXT    NOT NULL,
                publish_time TEXT    NOT NULL,
                content      TEXT    NOT NULL,
                published    INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS system_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                user_id INTEGER,
                event_type TEXT,
                error_msg TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS pending_confirmations (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                task_type    TEXT NOT NULL,   -- 'cyclic', 'event', 'oe'
                task_id      INTEGER NOT NULL,
                chat_id      INTEGER NOT NULL,
                trigger_time TEXT NOT NULL,   -- ISO format or timestamp
                status       TEXT NOT NULL DEFAULT 'pending_take' -- 'pending_take', 'taken', 'completed'
            );
            
            CREATE TABLE IF NOT EXISTS oe_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                task_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                status TEXT DEFAULT 'pending', -- pending, active, paused, skipped, completed
                week_num INTEGER NOT NULL,
                day_num INTEGER NOT NULL
            );
        """)
        try:
            self.conn.execute("ALTER TABLE chats ADD COLUMN cyclic_thread_id INTEGER")
        except sqlite3.OperationalError: pass
        try:
            self.conn.execute("ALTER TABLE chats ADD COLUMN event_thread_id INTEGER")
        except sqlite3.OperationalError: pass
        try:
            self.conn.execute("ALTER TABLE chats ADD COLUMN oe_paused INTEGER DEFAULT 0")
        except sqlite3.OperationalError: pass
        # Трекинг админа, взявшего / поставившего задание
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN taken_by_id INTEGER")
        except sqlite3.OperationalError: pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN taken_by_name TEXT")
        except sqlite3.OperationalError: pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN done_by_id INTEGER")
        except sqlite3.OperationalError: pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN done_by_name TEXT")
        except sqlite3.OperationalError: pass
        self.conn.commit()

    # ── Задания Цикличные (tasks) ─────────────────────────────────────────────

    def add_cyclic_task(self, chat_id: int, day_of_week: int, name: str,
                        start_time: str, end_time: str, description: str = '') -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (chat_id, day_of_week, name, start_time, end_time, description) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, day_of_week, name, start_time, end_time, description)
        )
        self.conn.commit()
        return cur.lastrowid

    def clear_cyclic_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM tasks WHERE chat_id = ?", (chat_id,))
        self.conn.commit()

    def get_cyclic_tasks_for_day(self, chat_id: int, day_of_week: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE chat_id=? AND day_of_week=? ORDER BY start_time",
            (chat_id, day_of_week)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_cyclic_tasks(self, chat_id: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE chat_id=? ORDER BY day_of_week, start_time",
            (chat_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_cyclic_task_by_id(self, task_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def delete_cyclic_task(self, task_id: int):
        self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.conn.commit()
        
    # Обратная совместимость
    def get_task_by_id(self, task_id: int) -> Optional[dict]:
        return self.get_cyclic_task_by_id(task_id)
    def delete_task(self, task_id: int):
        self.delete_cyclic_task(task_id)
    def add_task(self, chat_id: int, day_of_week: int, name: str, start_time: str, end_time: str, description: str = '') -> int:
        return self.add_cyclic_task(chat_id, day_of_week, name, start_time, end_time, description)
    def clear_tasks(self, chat_id: int):
        self.clear_cyclic_tasks(chat_id)
    def get_all_tasks(self, chat_id: int):
        return self.get_all_cyclic_tasks(chat_id)

    # ── Задания Разовые (event_tasks) ─────────────────────────────────────────

    def add_event_task(self, chat_id: int, name: str, event_date: str, event_time: str,
                       admin_notify: str, player_notify: str, description: str = '') -> int:
        cur = self.conn.execute(
            "INSERT INTO event_tasks (chat_id, name, event_date, event_time, admin_notify_minutes, player_notify_minutes, description) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, name, event_date, event_time, admin_notify, player_notify, description)
        )
        self.conn.commit()
        return cur.lastrowid

    def get_event_tasks_for_date(self, chat_id: int, event_date: str) -> list:
        rows = self.conn.execute(
            "SELECT * FROM event_tasks WHERE chat_id=? AND event_date=? ORDER BY event_time",
            (chat_id, event_date)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_event_tasks(self, chat_id: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM event_tasks WHERE chat_id=? ORDER BY event_date, event_time",
            (chat_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_event_task_by_id(self, task_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM event_tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def delete_event_task(self, task_id: int):
        self.conn.execute("DELETE FROM event_tasks WHERE id=?", (task_id,))
        self.conn.commit()

    def clear_event_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM event_tasks WHERE chat_id=?", (chat_id,))
        self.conn.commit()

    # ── Списки дел (daily_todos) ──────────────────────────────────────────────

    def add_todo(self, chat_id: int, date: str, publish_time: str, content: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO daily_todos (chat_id, date, publish_time, content, published) "
            "VALUES (?, ?, ?, ?, 0)",
            (chat_id, date, publish_time, content)
        )
        self.conn.commit()
        return cur.lastrowid

    def get_todos_for_date(self, chat_id: int, date: str) -> list:
        rows = self.conn.execute(
            "SELECT * FROM daily_todos WHERE chat_id = ? AND date = ?",
            (chat_id, date)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_pending_todos(self) -> list:
        rows = self.conn.execute(
            "SELECT * FROM daily_todos WHERE published = 0"
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_todo_published(self, todo_id: int):
        self.conn.execute(
            "UPDATE daily_todos SET published = 1 WHERE id = ?", (todo_id,)
        )
        self.conn.commit()

    def get_upcoming_todos(self, chat_id: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM daily_todos WHERE chat_id = ? AND published = 0 ORDER BY date, publish_time",
            (chat_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def delete_todo(self, todo_id: int):
        self.conn.execute("DELETE FROM daily_todos WHERE id = ?", (todo_id,))
        self.conn.commit()

    def get_todo_by_id(self, todo_id: int) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM daily_todos WHERE id = ?", (todo_id,)
        ).fetchone()
        return dict(row) if row else None

    # ── Подтверждения админов (pending_confirmations) ─────────────────────────

    def add_confirmation(self, task_type: str, task_id: int, chat_id: int, trigger_time: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO pending_confirmations (task_type, task_id, chat_id, trigger_time, status) "
            "VALUES (?, ?, ?, ?, 'pending_take')",
            (task_type, task_id, chat_id, trigger_time)
        )
        self.conn.commit()
        return cur.lastrowid

    def get_confirmation(self, conf_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM pending_confirmations WHERE id=?", (conf_id,)).fetchone()
        return dict(row) if row else None

    def update_confirmation_status(
        self, conf_id: int, status: str,
        admin_id: int = None, admin_name: str = None
    ):
        if status == 'taken' and admin_id:
            self.conn.execute(
                "UPDATE pending_confirmations SET status=?, taken_by_id=?, taken_by_name=? WHERE id=?",
                (status, admin_id, admin_name, conf_id)
            )
        elif status == 'completed' and admin_id:
            self.conn.execute(
                "UPDATE pending_confirmations SET status=?, done_by_id=?, done_by_name=? WHERE id=?",
                (status, admin_id, admin_name, conf_id)
            )
        else:
            self.conn.execute(
                "UPDATE pending_confirmations SET status=? WHERE id=?",
                (status, conf_id)
            )
        self.conn.commit()

    def get_pending_confirmations_for_task(self, task_type: str, task_id: int, trigger_time: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM pending_confirmations WHERE task_type=? AND task_id=? AND trigger_time=? ORDER BY id DESC LIMIT 1",
            (task_type, task_id, trigger_time)
        ).fetchone()
        return dict(row) if row else None

    # ── Группы / альянсы ──────────────────────────────────────────────────────

    def register_chat(self, chat_id: int, chat_title: str, timezone: str = 'Europe/Moscow'):
        self.conn.execute(
            "INSERT OR REPLACE INTO chats (chat_id, chat_title, timezone) VALUES (?, ?, ?)",
            (chat_id, chat_title, timezone)
        )
        self.conn.commit()

    def update_chat_timezone(self, chat_id: int, timezone: str):
        self.conn.execute(
            "UPDATE chats SET timezone=? WHERE chat_id=?", (timezone, chat_id)
        )
        self.conn.commit()

    def update_oe_start(self, chat_id: int, date_str: str):
        self.conn.execute(
            "UPDATE chats SET oe_start_date=? WHERE chat_id=?", (date_str, chat_id)
        )
        self.conn.commit()

    def get_chat(self, chat_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return dict(row) if row else None

    def unregister_chat(self, chat_id: int):
        self.conn.execute("DELETE FROM chats WHERE chat_id=?", (chat_id,))
        self.conn.execute("DELETE FROM tasks WHERE chat_id=?", (chat_id,))
        self.conn.execute("DELETE FROM event_tasks WHERE chat_id=?", (chat_id,))
        self.conn.execute("DELETE FROM daily_todos WHERE chat_id=?", (chat_id,))
        self.conn.commit()

    def get_all_chats(self) -> list:
        rows = self.conn.execute("SELECT * FROM chats").fetchall()
        return [dict(r) for r in rows]

    def chat_is_registered(self, chat_id: int) -> bool:
        row = self.conn.execute("SELECT 1 FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
        return row is not None

    # ── Администраторы ────────────────────────────────────────────────────────

    def register_group_admin(self, user_id: int, username: str = '', full_name: str = ''):
        self.conn.execute(
            "INSERT OR REPLACE INTO group_admins (user_id, username, full_name) VALUES (?, ?, ?)",
            (user_id, username, full_name)
        )
        self.conn.commit()

    def remove_group_admin(self, user_id: int):
        self.conn.execute("DELETE FROM group_admins WHERE user_id=?", (user_id,))
        self.conn.commit()

    def is_known_group_admin(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM group_admins WHERE user_id=?", (user_id,)
        ).fetchone()
        return row is not None

    def get_all_group_admins(self) -> list:
        rows = self.conn.execute("SELECT * FROM group_admins").fetchall()
        return [dict(r) for r in rows]

    # ── Активная группа админа (для личного чата) ─────────────────────────────

    def set_admin_active_chat(self, user_id: int, chat_id: int):
        self.conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (f'admin_active_chat_{user_id}', str(chat_id))
        )
        self.conn.commit()

    def get_admin_active_chat(self, user_id: int) -> Optional[int]:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?",
            (f'admin_active_chat_{user_id}',)
        ).fetchone()
        if not row:
            return None
        try:
            return int(row['value'])
        except (TypeError, ValueError):
            return None

    def clear_admin_active_chat(self, user_id: int):
        self.conn.execute(
            "DELETE FROM settings WHERE key=?",
            (f'admin_active_chat_{user_id}',)
        )
        self.conn.commit()

    # ── Обратная совместимость ────────────────────────────────────────────────
    def set_notification_chat(self, chat_id: int, chat_title: str):
        self.register_chat(chat_id, chat_title)

    def get_notification_chat(self) -> Optional[int]:
        chats = self.get_all_chats()
        return chats[0]['chat_id'] if chats else None

    # ── Топики (Темы) ─────────────────────────────────────────────────────────

    def set_chat_topic(self, chat_id: int, topic_type: str, thread_id: int):
        if topic_type == 'cyclic':
            self.conn.execute("UPDATE chats SET cyclic_thread_id = ? WHERE chat_id = ?", (thread_id, chat_id))
        elif topic_type == 'event':
            self.conn.execute("UPDATE chats SET event_thread_id = ? WHERE chat_id = ?", (thread_id, chat_id))
        self.conn.commit()

    # ── Огненная Экспедиция (OE) ──────────────────────────────────────────────

    def add_oe_task(self, chat_id: int, name: str, task_date: str, start_time: str, end_time: str, week_num: int, day_num: int):
        self.conn.execute(
            "INSERT INTO oe_tasks (chat_id, name, task_date, start_time, end_time, week_num, day_num) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, name, task_date, start_time, end_time, week_num, day_num)
        )
        self.conn.commit()
        
    def clear_oe_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM oe_tasks WHERE chat_id = ?", (chat_id,))
        self.conn.commit()
        
    def get_oe_tasks_for_date(self, chat_id: int, task_date: str):
        cur = self.conn.execute(
            "SELECT * FROM oe_tasks WHERE chat_id = ? AND task_date = ? AND status != 'skipped' ORDER BY start_time ASC",
            (chat_id, task_date)
        )
        return [dict(row) for row in cur.fetchall()]
        
    def get_oe_tasks_for_week(self, chat_id: int, week_num: int):
        cur = self.conn.execute(
            "SELECT * FROM oe_tasks WHERE chat_id = ? AND week_num = ? ORDER BY task_date ASC, start_time ASC",
            (chat_id, week_num)
        )
        return [dict(row) for row in cur.fetchall()]
        
    def get_all_oe_tasks(self, chat_id: int):
        cur = self.conn.execute(
            "SELECT * FROM oe_tasks WHERE chat_id = ? ORDER BY task_date ASC, start_time ASC",
            (chat_id,)
        )
        return [dict(row) for row in cur.fetchall()]
        
    def get_oe_task_by_id(self, task_id: int):
        cur = self.conn.execute("SELECT * FROM oe_tasks WHERE id = ?", (task_id,))
        row = cur.fetchone()
        return dict(row) if row else None
        
    def update_oe_task_status(self, task_id: int, status: str):
        self.conn.execute("UPDATE oe_tasks SET status = ? WHERE id = ?", (status, task_id))
        self.conn.commit()

    def set_oe_tasks_pending_for_week(self, chat_id: int, week_num: int):
        self.conn.execute("UPDATE oe_tasks SET status = 'pending' WHERE chat_id = ? AND week_num = ? AND status != 'completed'", (chat_id, week_num))
        self.conn.commit()

    def set_oe_paused(self, chat_id: int, paused: bool):
        val = 1 if paused else 0
        self.conn.execute("UPDATE chats SET oe_paused = ? WHERE chat_id = ?", (val, chat_id))
        self.conn.commit()

    def is_oe_paused(self, chat_id: int) -> bool:
        row = self.conn.execute("SELECT oe_paused FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return bool(row['oe_paused']) if row and row['oe_paused'] else False

    def delete_oe_task(self, task_id: int):
        self.conn.execute("DELETE FROM oe_tasks WHERE id = ?", (task_id,))
        self.conn.commit()

    def update_oe_task_times(self, task_id: int, start_time: str, end_time: str, task_date: str):
        self.conn.execute(
            "UPDATE oe_tasks SET start_time = ?, end_time = ?, task_date = ? WHERE id = ?",
            (start_time, end_time, task_date, task_id)
        )
        self.conn.commit()
        
    def get_remaining_oe_tasks_for_day(self, chat_id: int, task_date: str, from_time: str):
        """Возвращает все незаконченные задачи на эту дату, которые начинаются позже указанного времени, отсортированные по времени"""
        # Сравниваем как строки, так как формат HH:MM позволяет строковое сравнение
        cur = self.conn.execute(
            "SELECT * FROM oe_tasks WHERE chat_id = ? AND task_date = ? AND status != 'completed' AND status != 'skipped' AND start_time >= ? ORDER BY start_time ASC",
            (chat_id, task_date, from_time)
        )
        return [dict(row) for row in cur.fetchall()]
    def log_system_event(self, chat_id, user_id, event_type, error_msg):
        self.conn.execute(
            "INSERT INTO system_logs (chat_id, user_id, event_type, error_msg) VALUES (?, ?, ?, ?)",
            (chat_id, user_id, event_type, str(error_msg))
        )
        self.conn.commit()

    def get_recent_logs(self, limit=10):
        rows = self.conn.execute(
            "SELECT * FROM system_logs ORDER BY timestamp DESC LIMIT ?",
            (int(limit),)
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_old_logs(self, days=7):
        self.conn.execute(
            "DELETE FROM system_logs WHERE timestamp < datetime('now', '-' || ? || ' days')",
            (int(days),)
        )
        self.conn.commit()
