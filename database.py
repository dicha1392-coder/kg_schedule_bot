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
                day_of_week INTEGER NOT NULL,
                name        TEXT NOT NULL,
                start_time  TEXT NOT NULL,
                end_time    TEXT NOT NULL,
                description TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS chats (
                chat_id    INTEGER PRIMARY KEY,
                chat_title TEXT DEFAULT ''
            );

            -- Известные администраторы групп (user_id → может управлять из лички)
            CREATE TABLE IF NOT EXISTS group_admins (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        self.conn.commit()

    # ── Задания ───────────────────────────────────────────────────────────────

    def add_task(self, day_of_week: int, name: str,
                 start_time: str, end_time: str, description: str = '') -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (day_of_week, name, start_time, end_time, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (day_of_week, name, start_time, end_time, description)
        )
        self.conn.commit()
        return cur.lastrowid

    def clear_all_tasks(self):
        self.conn.execute("DELETE FROM tasks")
        self.conn.commit()

    def get_tasks_for_day(self, day_of_week: int) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE day_of_week = ? ORDER BY start_time",
            (day_of_week,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_tasks(self) -> list:
        rows = self.conn.execute(
            "SELECT * FROM tasks ORDER BY day_of_week, start_time"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_task_by_id(self, task_id: int) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return dict(row) if row else None

    def delete_task(self, task_id: int):
        self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        self.conn.commit()

    # ── Группы ────────────────────────────────────────────────────────────────

    def register_chat(self, chat_id: int, chat_title: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO chats (chat_id, chat_title) VALUES (?, ?)",
            (chat_id, chat_title)
        )
        self.conn.commit()

    def unregister_chat(self, chat_id: int):
        self.conn.execute("DELETE FROM chats WHERE chat_id = ?", (chat_id,))
        self.conn.commit()

    def get_all_chats(self) -> list:
        rows = self.conn.execute("SELECT chat_id FROM chats").fetchall()
        return [r['chat_id'] for r in rows]

    def get_all_chats_full(self) -> list:
        rows = self.conn.execute("SELECT * FROM chats").fetchall()
        return [dict(r) for r in rows]

    def chat_is_registered(self, chat_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM chats WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return row is not None

    # ── Администраторы групп ──────────────────────────────────────────────────

    def register_group_admin(self, user_id: int, username: str = '', full_name: str = ''):
        """Запомнить пользователя как администратора одной из групп"""
        self.conn.execute(
            "INSERT OR REPLACE INTO group_admins (user_id, username, full_name) VALUES (?, ?, ?)",
            (user_id, username or '', full_name or '')
        )
        self.conn.commit()

    def remove_group_admin(self, user_id: int):
        self.conn.execute("DELETE FROM group_admins WHERE user_id = ?", (user_id,))
        self.conn.commit()

    def is_known_group_admin(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM group_admins WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row is not None

    def get_all_group_admins(self) -> list:
        rows = self.conn.execute("SELECT * FROM group_admins").fetchall()
        return [dict(r) for r in rows]

    # ── Обратная совместимость ────────────────────────────────────────────────

    def set_notification_chat(self, chat_id: int, chat_title: str):
        self.register_chat(chat_id, chat_title)

    def get_notification_chat(self) -> Optional[int]:
        chats = self.get_all_chats()
        return chats[0] if chats else None
