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
        self.conn.commit()

    # ── Задания (per-chat) ────────────────────────────────────────────────────

    def add_task(self, chat_id: int, day_of_week: int, name: str,
                 start_time: str, end_time: str, description: str = '') -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (chat_id, day_of_week, name, start_time, end_time, description) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, day_of_week, name, start_time, end_time, description)
        )
        self.conn.commit()
        return cur.lastrowid

    def clear_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM tasks WHERE chat_id = ?", (chat_id,))
        self.conn.commit()

    def get_tasks_for_day(self, chat_id: int, day_of_week: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE chat_id=? AND day_of_week=? ORDER BY start_time",
            (chat_id, day_of_week)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_tasks(self, chat_id: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE chat_id=? ORDER BY day_of_week, start_time",
            (chat_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_task_by_id(self, task_id: int) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def delete_task(self, task_id: int):
        self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.conn.commit()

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
