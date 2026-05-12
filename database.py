import os
import json
from typing import Optional


DEFAULT_DB_PATH = os.path.join(os.path.dirname(__file__), "schedule.db")
DB_PATH = os.getenv("DB_PATH", DEFAULT_DB_PATH)
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()


class SqliteDatabase:
    def __init__(self, db_path: str):
        import sqlite3

        self.sqlite3 = sqlite3
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_tables()

    def _init_tables(self):
        sqlite3 = self.sqlite3

        # в”Ђв”Ђ РЎС‚Р°СЂС‹Рµ С‚Р°Р±Р»РёС†С‹ (Cyclic Tasks) в”Ђв”Ђ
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

        # в”Ђв”Ђ РќРѕРІС‹Рµ С‚Р°Р±Р»РёС†С‹ (Events, Todos, Confirmations) в”Ђв”Ђ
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

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                actor_user_id INTEGER,
                actor_name TEXT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER,
                action TEXT NOT NULL, -- create/update/delete
                before_json TEXT,
                after_json TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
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
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE chats ADD COLUMN event_thread_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE chats ADD COLUMN oe_paused INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        # РўСЂРµРєРёРЅРі Р°РґРјРёРЅР°, РІР·СЏРІС€РµРіРѕ / РїРѕСЃС‚Р°РІРёРІС€РµРіРѕ Р·Р°РґР°РЅРёРµ
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN taken_by_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN taken_by_name TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN done_by_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN done_by_name TEXT")
        except sqlite3.OperationalError:
            pass
        # РЈРІРµРґРѕРјР»РµРЅРёСЏ: admin_notify_minutes Рё player_notify_minutes РґР»СЏ tasks (cyclic)
        try:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN admin_notify_minutes TEXT DEFAULT '30,15,5'")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN player_notify_minutes TEXT DEFAULT '0'")
        except sqlite3.OperationalError:
            pass
        # РЈРІРµРґРѕРјР»РµРЅРёСЏ РґР»СЏ oe_tasks
        try:
            self.conn.execute("ALTER TABLE oe_tasks ADD COLUMN admin_notify_minutes TEXT DEFAULT '30,15,5'")
        except sqlite3.OperationalError:
            pass
        try:
            self.conn.execute("ALTER TABLE oe_tasks ADD COLUMN player_notify_minutes TEXT DEFAULT '0'")
        except sqlite3.OperationalError:
            pass
        # Шаблон ОЭ — сохраняем параметры чтобы сбрасывать день к оригиналу
        for col, ddl in [
            ("oe_week1_start", "ALTER TABLE chats ADD COLUMN oe_week1_start TEXT"),
            ("oe_week1_seq",   "ALTER TABLE chats ADD COLUMN oe_week1_seq TEXT"),
            ("oe_week2_start", "ALTER TABLE chats ADD COLUMN oe_week2_start TEXT"),
            ("oe_week2_seq",   "ALTER TABLE chats ADD COLUMN oe_week2_seq TEXT"),
        ]:
            try:
                self.conn.execute(ddl)
            except sqlite3.OperationalError:
                pass
        # Для отката «Я поставил» — храним id публичного сообщения в группе
        try:
            self.conn.execute("ALTER TABLE pending_confirmations ADD COLUMN group_msg_id INTEGER")
        except sqlite3.OperationalError:
            pass
        # Opt-in уведомления в ЛС: 0 = не присылать, 1 = присылать
        try:
            self.conn.execute("ALTER TABLE group_admins ADD COLUMN notify_enabled INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        # Флаг: мы уже уведомили супер-админа о том что этот юзер заблокировал бота
        try:
            self.conn.execute("ALTER TABLE group_admins ADD COLUMN block_notified INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        self.conn.commit()

    # в”Ђв”Ђ Audit log в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def log_audit(
        self,
        chat_id: Optional[int],
        actor_user_id: Optional[int],
        actor_name: Optional[str],
        entity_type: str,
        entity_id: Optional[int],
        action: str,
        before: Optional[dict],
        after: Optional[dict],
    ):
        try:
            self.conn.execute(
                "INSERT INTO audit_log (chat_id, actor_user_id, actor_name, entity_type, entity_id, action, before_json, after_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    chat_id,
                    actor_user_id,
                    actor_name,
                    entity_type,
                    entity_id,
                    action,
                    json.dumps(before, ensure_ascii=False) if before is not None else None,
                    json.dumps(after, ensure_ascii=False) if after is not None else None,
                ),
            )
            self.conn.commit()
        except Exception:
            pass

    # в”Ђв”Ђ Р—Р°РґР°РЅРёСЏ Р¦РёРєР»РёС‡РЅС‹Рµ (tasks) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def add_cyclic_task(self, chat_id: int, day_of_week: int, name: str,
                        start_time: str, end_time: str, description: str = '',
                        admin_notify: str = '30,15,5', player_notify: str = '0',
                        actor_user_id: int = None, actor_name: str = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (chat_id, day_of_week, name, start_time, end_time, description, admin_notify_minutes, player_notify_minutes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, day_of_week, name, start_time, end_time, description, admin_notify, player_notify)
        )
        self.conn.commit()
        new_id = cur.lastrowid
        after = self.get_cyclic_task_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "cyclic", new_id, "create", None, after)
        return new_id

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

    def delete_cyclic_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None):
        before = self.get_cyclic_task_by_id(task_id)
        self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.conn.commit()
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "cyclic", task_id, "delete", before, None)

    def update_cyclic_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None, **fields):
        before = self.get_cyclic_task_by_id(task_id)
        if not before:
            raise ValueError("cyclic task not found")
        allowed = {"day_of_week", "name", "start_time", "end_time", "description", "admin_notify_minutes", "player_notify_minutes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=?" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self.conn.execute(f"UPDATE tasks SET {set_sql} WHERE id=?", params)
        self.conn.commit()
        after = self.get_cyclic_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "cyclic", task_id, "update", before, after)

    # РћР±СЂР°С‚РЅР°СЏ СЃРѕРІРјРµСЃС‚РёРјРѕСЃС‚СЊ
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

    # в”Ђв”Ђ Р—Р°РґР°РЅРёСЏ Р Р°Р·РѕРІС‹Рµ (event_tasks) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def add_event_task(self, chat_id: int, name: str, event_date: str, event_time: str,
                       admin_notify: str, player_notify: str, description: str = '',
                       actor_user_id: int = None, actor_name: str = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO event_tasks (chat_id, name, event_date, event_time, admin_notify_minutes, player_notify_minutes, description) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, name, event_date, event_time, admin_notify, player_notify, description)
        )
        self.conn.commit()
        new_id = cur.lastrowid
        after = self.get_event_task_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "event", new_id, "create", None, after)
        return new_id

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

    def delete_event_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None):
        before = self.get_event_task_by_id(task_id)
        self.conn.execute("DELETE FROM event_tasks WHERE id=?", (task_id,))
        self.conn.commit()
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "event", task_id, "delete", before, None)

    def update_event_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None, **fields):
        before = self.get_event_task_by_id(task_id)
        if not before:
            raise ValueError("event task not found")
        allowed = {"name", "event_date", "event_time", "admin_notify_minutes", "player_notify_minutes", "description"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=?" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self.conn.execute(f"UPDATE event_tasks SET {set_sql} WHERE id=?", params)
        self.conn.commit()
        after = self.get_event_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "event", task_id, "update", before, after)

    def clear_event_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM event_tasks WHERE chat_id=?", (chat_id,))
        self.conn.commit()

    # в”Ђв”Ђ РЎРїРёСЃРєРё РґРµР» (daily_todos) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def add_todo(self, chat_id: int, date: str, publish_time: str, content: str, actor_user_id: int = None, actor_name: str = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO daily_todos (chat_id, date, publish_time, content, published) "
            "VALUES (?, ?, ?, ?, 0)",
            (chat_id, date, publish_time, content)
        )
        self.conn.commit()
        new_id = cur.lastrowid
        after = self.get_todo_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "todo", new_id, "create", None, after)
        return new_id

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

    def delete_todo(self, todo_id: int, actor_user_id: int = None, actor_name: str = None):
        before = self.get_todo_by_id(todo_id)
        self.conn.execute("DELETE FROM daily_todos WHERE id = ?", (todo_id,))
        self.conn.commit()
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "todo", todo_id, "delete", before, None)

    def get_todo_by_id(self, todo_id: int) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM daily_todos WHERE id = ?", (todo_id,)
        ).fetchone()
        return dict(row) if row else None

    def update_todo(self, todo_id: int, actor_user_id: int = None, actor_name: str = None, **fields):
        before = self.get_todo_by_id(todo_id)
        if not before:
            raise ValueError("todo not found")
        allowed = {"date", "publish_time", "content", "published"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=?" for k in updates.keys()])
        params = list(updates.values()) + [todo_id]
        self.conn.execute(f"UPDATE daily_todos SET {set_sql} WHERE id=?", params)
        self.conn.commit()
        after = self.get_todo_by_id(todo_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "todo", todo_id, "update", before, after)

    # в”Ђв”Ђ РџРѕРґС‚РІРµСЂР¶РґРµРЅРёСЏ Р°РґРјРёРЅРѕРІ (pending_confirmations) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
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

    # в”Ђв”Ђ Р“СЂСѓРїРїС‹ / Р°Р»СЊСЏРЅСЃС‹ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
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

    def save_oe_template(self, chat_id: int, week1_start: str, week1_seq: list,
                         week2_start: str, week2_seq: list):
        """Сохраняет шаблон ОЭ (время старта + последовательность) на чат."""
        import json as _json
        self.conn.execute(
            "UPDATE chats SET oe_week1_start=?, oe_week1_seq=?, oe_week2_start=?, oe_week2_seq=? WHERE chat_id=?",
            (week1_start, _json.dumps(week1_seq, ensure_ascii=False),
             week2_start, _json.dumps(week2_seq, ensure_ascii=False), chat_id)
        )
        self.conn.commit()

    def get_oe_template(self, chat_id: int):
        """Возвращает dict с week1_start/seq и week2_start/seq или None если не сохранён."""
        import json as _json
        row = self.conn.execute(
            "SELECT oe_week1_start, oe_week1_seq, oe_week2_start, oe_week2_seq FROM chats WHERE chat_id=?",
            (chat_id,)
        ).fetchone()
        if not row or not row['oe_week1_start']:
            return None
        try:
            return {
                'week1_start': row['oe_week1_start'],
                'week1_seq': _json.loads(row['oe_week1_seq'] or '[]'),
                'week2_start': row['oe_week2_start'],
                'week2_seq': _json.loads(row['oe_week2_seq'] or '[]'),
            }
        except Exception:
            return None

    def update_confirmation_group_msg(self, conf_id: int, group_msg_id: int):
        self.conn.execute(
            "UPDATE pending_confirmations SET group_msg_id=? WHERE id=?",
            (group_msg_id, conf_id)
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

    # в”Ђв”Ђ РђРґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂС‹ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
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

    def get_notify_admins(self) -> list:
        """Только те, кто подписан на уведомления (opt-in)."""
        rows = self.conn.execute(
            "SELECT * FROM group_admins WHERE COALESCE(notify_enabled, 0) = 1"
        ).fetchall()
        return [dict(r) for r in rows]

    def set_admin_notify(self, user_id: int, enabled: bool):
        self.conn.execute(
            "UPDATE group_admins SET notify_enabled=? WHERE user_id=?",
            (1 if enabled else 0, user_id),
        )
        self.conn.commit()

    def get_admin_notify(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT notify_enabled FROM group_admins WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row:
            return False
        val = row[0] if not isinstance(row, dict) else row.get('notify_enabled')
        return bool(val)

    def is_admin_block_notified(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT block_notified FROM group_admins WHERE user_id=?", (user_id,)
        ).fetchone()
        if not row:
            return False
        val = row[0] if not isinstance(row, dict) else row.get('block_notified')
        return bool(val)

    def set_admin_block_notified(self, user_id: int, flag: bool):
        self.conn.execute(
            "UPDATE group_admins SET block_notified=? WHERE user_id=?",
            (1 if flag else 0, user_id),
        )
        self.conn.commit()

    def purge_forbidden_logs(self):
        """Чистим system_logs от записей про блокировку бота — чтобы AI-супервизор
        не бубнил про них снова и снова."""
        try:
            self.conn.execute(
                "DELETE FROM system_logs "
                "WHERE error_msg LIKE '%Forbidden%' OR error_msg LIKE '%was blocked%' OR error_msg LIKE '%blocked by the user%'"
            )
            self.conn.commit()
        except sqlite3.OperationalError:
            pass

    def purge_timeout_logs(self):
        """Чистим транзиентные сетевые ошибки — AI-супервизор не должен их эскалировать."""
        try:
            self.conn.execute(
                "DELETE FROM system_logs "
                "WHERE error_msg LIKE '%Timed out%' OR error_msg LIKE '%TimedOut%'"
            )
            self.conn.commit()
        except sqlite3.OperationalError:
            pass

    # в”Ђв”Ђ РђРєС‚РёРІРЅР°СЏ РіСЂСѓРїРїР° Р°РґРјРёРЅР° (РґР»СЏ Р»РёС‡РЅРѕРіРѕ С‡Р°С‚Р°) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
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

    # в”Ђв”Ђ РћР±СЂР°С‚РЅР°СЏ СЃРѕРІРјРµСЃС‚РёРјРѕСЃС‚СЊ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def set_notification_chat(self, chat_id: int, chat_title: str):
        self.register_chat(chat_id, chat_title)

    def get_notification_chat(self) -> Optional[int]:
        chats = self.get_all_chats()
        return chats[0]['chat_id'] if chats else None

    # в”Ђв”Ђ РўРѕРїРёРєРё (РўРµРјС‹) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def set_chat_topic(self, chat_id: int, topic_type: str, thread_id: int):
        if topic_type == 'cyclic':
            self.conn.execute("UPDATE chats SET cyclic_thread_id = ? WHERE chat_id = ?", (thread_id, chat_id))
        elif topic_type == 'event':
            self.conn.execute("UPDATE chats SET event_thread_id = ? WHERE chat_id = ?", (thread_id, chat_id))
        self.conn.commit()

    # в”Ђв”Ђ РћРіРЅРµРЅРЅР°СЏ Р­РєСЃРїРµРґРёС†РёСЏ (OE) в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def add_oe_task(self, chat_id: int, name: str, task_date: str, start_time: str, end_time: str, week_num: int, day_num: int,
                    admin_notify: str = '30,15,5', player_notify: str = '0'):
        cur = self.conn.execute(
            "INSERT INTO oe_tasks (chat_id, name, task_date, start_time, end_time, week_num, day_num, admin_notify_minutes, player_notify_minutes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, name, task_date, start_time, end_time, week_num, day_num, admin_notify, player_notify)
        )
        self.conn.commit()
        try:
            new_id = cur.lastrowid
            after = self.get_oe_task_by_id(int(new_id))
            self.log_audit(chat_id, None, None, "oe", int(new_id), "create", None, after)
        except Exception:
            pass

    def clear_oe_tasks(self, chat_id: int):
        self.conn.execute("DELETE FROM oe_tasks WHERE chat_id = ?", (chat_id,))
        self.conn.commit()

    def delete_oe_tasks_by_day_range(self, chat_id: int, day_from: int, day_to: int):
        self.conn.execute(
            "DELETE FROM oe_tasks WHERE chat_id = ? AND day_num BETWEEN ? AND ?",
            (chat_id, day_from, day_to)
        )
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

    def delete_oe_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None):
        before = self.get_oe_task_by_id(task_id)
        self.conn.execute("DELETE FROM oe_tasks WHERE id = ?", (task_id,))
        self.conn.commit()
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "oe", task_id, "delete", before, None)

    def update_oe_task_times(self, task_id: int, start_time: str, end_time: str, task_date: str):
        self.conn.execute(
            "UPDATE oe_tasks SET start_time = ?, end_time = ?, task_date = ? WHERE id = ?",
            (start_time, end_time, task_date, task_id)
        )
        self.conn.commit()

    def update_oe_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None, **fields):
        before = self.get_oe_task_by_id(task_id)
        if not before:
            raise ValueError("oe task not found")
        allowed = {"name", "task_date", "start_time", "end_time", "status", "week_num", "day_num", "admin_notify_minutes", "player_notify_minutes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=?" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self.conn.execute(f"UPDATE oe_tasks SET {set_sql} WHERE id=?", params)
        self.conn.commit()
        after = self.get_oe_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "oe", task_id, "update", before, after)

    def get_remaining_oe_tasks_for_day(self, chat_id: int, task_date: str, from_time: str):
        cur = self.conn.execute(
            "SELECT * FROM oe_tasks WHERE chat_id = ? AND task_date = ? AND status != 'completed' AND status != 'skipped' AND start_time >= ? ORDER BY start_time ASC",
            (chat_id, task_date, from_time)
        )
        return [dict(row) for row in cur.fetchall()]

    # в”Ђв”Ђ Р›РѕРіРё / СЃСѓРїРµСЂРІРёР·РѕСЂ в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ
    def log_system_event(self, chat_id, user_id, event_type, error_msg):
        self.conn.execute(
            "INSERT INTO system_logs (chat_id, user_id, event_type, error_msg) VALUES (?, ?, ?, ?)",
            (chat_id, user_id, event_type, str(error_msg))
        )
        self.conn.commit()

    def get_recent_logs(self, limit=10):
        # Исключаем Forbidden/blocked (разовые уведомления уже отправлены) и TimedOut (транзиентные сетевые ошибки).
        rows = self.conn.execute(
            "SELECT * FROM system_logs "
            "WHERE COALESCE(error_msg,'') NOT LIKE '%Forbidden%' "
            "AND COALESCE(error_msg,'') NOT LIKE '%was blocked%' "
            "AND COALESCE(error_msg,'') NOT LIKE '%blocked by the user%' "
            "AND COALESCE(error_msg,'') NOT LIKE '%Timed out%' "
            "AND COALESCE(error_msg,'') NOT LIKE '%TimedOut%' "
            "ORDER BY timestamp DESC LIMIT ?",
            (int(limit),)
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_old_logs(self, days=7):
        self.conn.execute(
            "DELETE FROM system_logs WHERE timestamp < datetime('now', '-' || ? || ' days')",
            (int(days),)
        )
        self.conn.commit()

    def get_supervisor_last_notified(self) -> str:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key='supervisor_last_notified'"
        ).fetchone()
        return row['value'] if row else ''

    def set_supervisor_last_notified(self, ts: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('supervisor_last_notified', ?)",
            (ts,)
        )
        self.conn.commit()


class PostgresDatabase:
    """
    РњРёРЅРёРјР°Р»СЊРЅР°СЏ СЂРµР°Р»РёР·Р°С†РёСЏ РїРѕРґ PostgreSQL (Railway).
    РћР¶РёРґР°РµС‚ env DATABASE_URL.
    """
    def __init__(self, database_url: str):
        try:
            import psycopg2
            import psycopg2.extras
        except Exception as e:
            raise RuntimeError("PostgreSQL РІС‹Р±СЂР°РЅ, РЅРѕ psycopg2 РЅРµ СѓСЃС‚Р°РЅРѕРІР»РµРЅ. Р”РѕР±Р°РІСЊС‚Рµ Р·Р°РІРёСЃРёРјРѕСЃС‚СЊ psycopg2-binary.") from e

        self.psycopg2 = psycopg2
        self.extras = psycopg2.extras
        self.conn = psycopg2.connect(database_url)
        self.conn.autocommit = True
        self._init_tables()

    def _execute(self, sql: str, params: tuple = ()):
        with self.conn.cursor(cursor_factory=self.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return cur

    def _fetchone(self, sql: str, params: tuple = ()):
        with self.conn.cursor(cursor_factory=self.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    def _fetchall(self, sql: str, params: tuple = ()):
        with self.conn.cursor(cursor_factory=self.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _init_tables(self):
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                day_of_week INTEGER NOT NULL,
                name TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                description TEXT DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id BIGINT PRIMARY KEY,
                chat_title TEXT DEFAULT '',
                timezone TEXT DEFAULT 'Europe/Moscow',
                oe_start_date TEXT DEFAULT NULL,
                cyclic_thread_id BIGINT,
                event_thread_id BIGINT,
                oe_paused INTEGER DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS group_admins (
                user_id BIGINT PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS event_tasks (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                name TEXT NOT NULL,
                event_date TEXT NOT NULL,
                event_time TEXT NOT NULL,
                admin_notify_minutes TEXT NOT NULL,
                player_notify_minutes TEXT NOT NULL,
                description TEXT DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS daily_todos (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                date TEXT NOT NULL,
                publish_time TEXT NOT NULL,
                content TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 0
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS system_logs (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT,
                user_id BIGINT,
                event_type TEXT,
                error_msg TEXT,
                timestamp TIMESTAMPTZ DEFAULT NOW()
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT,
                actor_user_id BIGINT,
                actor_name TEXT,
                entity_type TEXT NOT NULL,
                entity_id BIGINT,
                action TEXT NOT NULL,
                before_json TEXT,
                after_json TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS pending_confirmations (
                id SERIAL PRIMARY KEY,
                task_type TEXT NOT NULL,
                task_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                trigger_time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending_take',
                taken_by_id BIGINT,
                taken_by_name TEXT,
                done_by_id BIGINT,
                done_by_name TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS oe_tasks (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                name TEXT NOT NULL,
                task_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                week_num INTEGER NOT NULL,
                day_num INTEGER NOT NULL
            )
            """,
        ]
        for s in stmts:
            self._execute(s)

        # Р‘РµР·РѕРїР°СЃРЅС‹Рµ РјРёРіСЂР°С†РёРё вЂ” РґРѕР±Р°РІР»СЏРµРј РєРѕР»РѕРЅРєРё РµСЃР»Рё РёС… РЅРµС‚
        safe_migrations = [
            "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS admin_notify_minutes TEXT DEFAULT '30,15,5'",
            "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS player_notify_minutes TEXT DEFAULT '0'",
            "ALTER TABLE oe_tasks ADD COLUMN IF NOT EXISTS admin_notify_minutes TEXT DEFAULT '30,15,5'",
            "ALTER TABLE oe_tasks ADD COLUMN IF NOT EXISTS player_notify_minutes TEXT DEFAULT '0'",
            "ALTER TABLE chats ADD COLUMN IF NOT EXISTS oe_week1_start TEXT",
            "ALTER TABLE chats ADD COLUMN IF NOT EXISTS oe_week1_seq TEXT",
            "ALTER TABLE chats ADD COLUMN IF NOT EXISTS oe_week2_start TEXT",
            "ALTER TABLE chats ADD COLUMN IF NOT EXISTS oe_week2_seq TEXT",
            "ALTER TABLE pending_confirmations ADD COLUMN IF NOT EXISTS group_msg_id BIGINT",
            "ALTER TABLE group_admins ADD COLUMN IF NOT EXISTS notify_enabled BOOLEAN DEFAULT FALSE",
            "ALTER TABLE group_admins ADD COLUMN IF NOT EXISTS block_notified BOOLEAN DEFAULT FALSE",
        ]
        for m in safe_migrations:
            try:
                self._execute(m)
            except Exception:
                pass

    # Audit
    def log_audit(self, chat_id, actor_user_id, actor_name, entity_type, entity_id, action, before, after):
        try:
            self._execute(
                "INSERT INTO audit_log (chat_id, actor_user_id, actor_name, entity_type, entity_id, action, before_json, after_json) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    chat_id,
                    actor_user_id,
                    actor_name,
                    entity_type,
                    entity_id,
                    action,
                    json.dumps(before, ensure_ascii=False) if before is not None else None,
                    json.dumps(after, ensure_ascii=False) if after is not None else None,
                ),
            )
        except Exception:
            pass

    # Cyclic tasks
    def add_cyclic_task(self, chat_id, day_of_week, name, start_time, end_time, description='',
                        admin_notify='30,15,5', player_notify='0', actor_user_id=None, actor_name=None):
        row = self._fetchone(
            "INSERT INTO tasks (chat_id, day_of_week, name, start_time, end_time, description, admin_notify_minutes, player_notify_minutes) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (chat_id, day_of_week, name, start_time, end_time, description, admin_notify, player_notify),
        )
        new_id = int(row["id"])
        after = self.get_cyclic_task_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "cyclic", new_id, "create", None, after)
        return new_id

    def clear_cyclic_tasks(self, chat_id):
        self._execute("DELETE FROM tasks WHERE chat_id=%s", (chat_id,))

    def get_cyclic_tasks_for_day(self, chat_id, day_of_week):
        return self._fetchall("SELECT * FROM tasks WHERE chat_id=%s AND day_of_week=%s ORDER BY start_time", (chat_id, day_of_week))

    def get_all_cyclic_tasks(self, chat_id):
        return self._fetchall("SELECT * FROM tasks WHERE chat_id=%s ORDER BY day_of_week, start_time", (chat_id,))

    def get_cyclic_task_by_id(self, task_id):
        return self._fetchone("SELECT * FROM tasks WHERE id=%s", (task_id,))

    def delete_cyclic_task(self, task_id, actor_user_id=None, actor_name=None):
        before = self.get_cyclic_task_by_id(task_id)
        self._execute("DELETE FROM tasks WHERE id=%s", (task_id,))
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "cyclic", task_id, "delete", before, None)

    def update_cyclic_task(self, task_id, actor_user_id=None, actor_name=None, **fields):
        before = self.get_cyclic_task_by_id(task_id)
        if not before:
            raise ValueError("cyclic task not found")
        allowed = {"day_of_week", "name", "start_time", "end_time", "description", "admin_notify_minutes", "player_notify_minutes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=%s" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self._execute(f"UPDATE tasks SET {set_sql} WHERE id=%s", tuple(params))
        after = self.get_cyclic_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "cyclic", task_id, "update", before, after)

    # Back-compat
    def get_task_by_id(self, task_id):
        return self.get_cyclic_task_by_id(task_id)
    def delete_task(self, task_id):
        return self.delete_cyclic_task(task_id)
    def add_task(self, chat_id, day_of_week, name, start_time, end_time, description=''):
        return self.add_cyclic_task(chat_id, day_of_week, name, start_time, end_time, description)
    def clear_tasks(self, chat_id):
        return self.clear_cyclic_tasks(chat_id)
    def get_all_tasks(self, chat_id):
        return self.get_all_cyclic_tasks(chat_id)

    # Events
    def add_event_task(self, chat_id, name, event_date, event_time, admin_notify, player_notify, description='', actor_user_id=None, actor_name=None):
        row = self._fetchone(
            "INSERT INTO event_tasks (chat_id,name,event_date,event_time,admin_notify_minutes,player_notify_minutes,description) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (chat_id, name, event_date, event_time, admin_notify, player_notify, description),
        )
        new_id = int(row["id"])
        after = self.get_event_task_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "event", new_id, "create", None, after)
        return new_id

    def get_event_tasks_for_date(self, chat_id, event_date):
        return self._fetchall("SELECT * FROM event_tasks WHERE chat_id=%s AND event_date=%s ORDER BY event_time", (chat_id, event_date))

    def get_all_event_tasks(self, chat_id):
        return self._fetchall("SELECT * FROM event_tasks WHERE chat_id=%s ORDER BY event_date, event_time", (chat_id,))

    def get_event_task_by_id(self, task_id):
        return self._fetchone("SELECT * FROM event_tasks WHERE id=%s", (task_id,))

    def delete_event_task(self, task_id, actor_user_id=None, actor_name=None):
        before = self.get_event_task_by_id(task_id)
        self._execute("DELETE FROM event_tasks WHERE id=%s", (task_id,))
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "event", task_id, "delete", before, None)

    def update_event_task(self, task_id, actor_user_id=None, actor_name=None, **fields):
        before = self.get_event_task_by_id(task_id)
        if not before:
            raise ValueError("event task not found")
        allowed = {"name", "event_date", "event_time", "admin_notify_minutes", "player_notify_minutes", "description"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=%s" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self._execute(f"UPDATE event_tasks SET {set_sql} WHERE id=%s", tuple(params))
        after = self.get_event_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "event", task_id, "update", before, after)

    def clear_event_tasks(self, chat_id):
        self._execute("DELETE FROM event_tasks WHERE chat_id=%s", (chat_id,))

    # Todos
    def add_todo(self, chat_id, date, publish_time, content, actor_user_id=None, actor_name=None):
        row = self._fetchone(
            "INSERT INTO daily_todos (chat_id,date,publish_time,content,published) VALUES (%s,%s,%s,%s,0) RETURNING id",
            (chat_id, date, publish_time, content),
        )
        new_id = int(row["id"])
        after = self.get_todo_by_id(new_id)
        self.log_audit(chat_id, actor_user_id, actor_name, "todo", new_id, "create", None, after)
        return new_id

    def get_todos_for_date(self, chat_id, date):
        return self._fetchall("SELECT * FROM daily_todos WHERE chat_id=%s AND date=%s", (chat_id, date))

    def get_pending_todos(self):
        return self._fetchall("SELECT * FROM daily_todos WHERE published=0", ())

    def mark_todo_published(self, todo_id):
        self._execute("UPDATE daily_todos SET published=1 WHERE id=%s", (todo_id,))

    def get_upcoming_todos(self, chat_id):
        return self._fetchall("SELECT * FROM daily_todos WHERE chat_id=%s AND published=0 ORDER BY date,publish_time", (chat_id,))

    def delete_todo(self, todo_id, actor_user_id=None, actor_name=None):
        before = self.get_todo_by_id(todo_id)
        self._execute("DELETE FROM daily_todos WHERE id=%s", (todo_id,))
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "todo", todo_id, "delete", before, None)

    def get_todo_by_id(self, todo_id):
        return self._fetchone("SELECT * FROM daily_todos WHERE id=%s", (todo_id,))

    def update_todo(self, todo_id, actor_user_id=None, actor_name=None, **fields):
        before = self.get_todo_by_id(todo_id)
        if not before:
            raise ValueError("todo not found")
        allowed = {"date", "publish_time", "content", "published"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=%s" for k in updates.keys()])
        params = list(updates.values()) + [todo_id]
        self._execute(f"UPDATE daily_todos SET {set_sql} WHERE id=%s", tuple(params))
        after = self.get_todo_by_id(todo_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "todo", todo_id, "update", before, after)

    # Confirmations
    def add_confirmation(self, task_type, task_id, chat_id, trigger_time):
        row = self._fetchone(
            "INSERT INTO pending_confirmations (task_type,task_id,chat_id,trigger_time,status) VALUES (%s,%s,%s,%s,'pending_take') RETURNING id",
            (task_type, task_id, chat_id, trigger_time),
        )
        return int(row["id"])

    def get_confirmation(self, conf_id):
        return self._fetchone("SELECT * FROM pending_confirmations WHERE id=%s", (conf_id,))

    def update_confirmation_status(self, conf_id, status: str, admin_id: int = None, admin_name: str = None):
        if status == "taken" and admin_id:
            self._execute(
                "UPDATE pending_confirmations SET status=%s, taken_by_id=%s, taken_by_name=%s WHERE id=%s",
                (status, admin_id, admin_name, conf_id),
            )
        elif status == "completed" and admin_id:
            self._execute(
                "UPDATE pending_confirmations SET status=%s, done_by_id=%s, done_by_name=%s WHERE id=%s",
                (status, admin_id, admin_name, conf_id),
            )
        else:
            self._execute("UPDATE pending_confirmations SET status=%s WHERE id=%s", (status, conf_id))

    def get_pending_confirmations_for_task(self, task_type, task_id, trigger_time):
        return self._fetchone(
            "SELECT * FROM pending_confirmations WHERE task_type=%s AND task_id=%s AND trigger_time=%s ORDER BY id DESC LIMIT 1",
            (task_type, task_id, trigger_time),
        )

    # Chats/admins/settings
    def register_chat(self, chat_id: int, chat_title: str, timezone: str = "Europe/Moscow"):
        self._execute(
            "INSERT INTO chats (chat_id, chat_title, timezone) VALUES (%s,%s,%s) "
            "ON CONFLICT (chat_id) DO UPDATE SET chat_title=EXCLUDED.chat_title, timezone=EXCLUDED.timezone",
            (chat_id, chat_title, timezone),
        )

    def update_chat_timezone(self, chat_id: int, timezone: str):
        self._execute("UPDATE chats SET timezone=%s WHERE chat_id=%s", (timezone, chat_id))

    def update_oe_start(self, chat_id: int, date_str: str):
        self._execute("UPDATE chats SET oe_start_date=%s WHERE chat_id=%s", (date_str, chat_id))

    def save_oe_template(self, chat_id: int, week1_start: str, week1_seq: list,
                         week2_start: str, week2_seq: list):
        import json as _json
        self._execute(
            "UPDATE chats SET oe_week1_start=%s, oe_week1_seq=%s, oe_week2_start=%s, oe_week2_seq=%s WHERE chat_id=%s",
            (week1_start, _json.dumps(week1_seq, ensure_ascii=False),
             week2_start, _json.dumps(week2_seq, ensure_ascii=False), chat_id),
        )

    def get_oe_template(self, chat_id: int):
        import json as _json
        row = self._fetchone(
            "SELECT oe_week1_start, oe_week1_seq, oe_week2_start, oe_week2_seq FROM chats WHERE chat_id=%s",
            (chat_id,),
        )
        if not row or not row.get('oe_week1_start'):
            return None
        try:
            return {
                'week1_start': row['oe_week1_start'],
                'week1_seq': _json.loads(row.get('oe_week1_seq') or '[]'),
                'week2_start': row['oe_week2_start'],
                'week2_seq': _json.loads(row.get('oe_week2_seq') or '[]'),
            }
        except Exception:
            return None

    def update_confirmation_group_msg(self, conf_id: int, group_msg_id: int):
        self._execute(
            "UPDATE pending_confirmations SET group_msg_id=%s WHERE id=%s",
            (group_msg_id, conf_id),
        )

    def get_chat(self, chat_id: int):
        return self._fetchone("SELECT * FROM chats WHERE chat_id=%s", (chat_id,))

    def unregister_chat(self, chat_id: int):
        self._execute("DELETE FROM chats WHERE chat_id=%s", (chat_id,))
        self._execute("DELETE FROM tasks WHERE chat_id=%s", (chat_id,))
        self._execute("DELETE FROM event_tasks WHERE chat_id=%s", (chat_id,))
        self._execute("DELETE FROM daily_todos WHERE chat_id=%s", (chat_id,))

    def get_all_chats(self):
        return self._fetchall("SELECT * FROM chats", ())

    def chat_is_registered(self, chat_id: int) -> bool:
        row = self._fetchone("SELECT 1 AS one FROM chats WHERE chat_id=%s", (chat_id,))
        return bool(row)

    def register_group_admin(self, user_id: int, username: str = "", full_name: str = ""):
        self._execute(
            "INSERT INTO group_admins (user_id, username, full_name) VALUES (%s,%s,%s) "
            "ON CONFLICT (user_id) DO UPDATE SET username=EXCLUDED.username, full_name=EXCLUDED.full_name",
            (user_id, username or "", full_name or ""),
        )

    def remove_group_admin(self, user_id: int):
        self._execute("DELETE FROM group_admins WHERE user_id=%s", (user_id,))

    def is_known_group_admin(self, user_id: int) -> bool:
        row = self._fetchone("SELECT 1 AS one FROM group_admins WHERE user_id=%s", (user_id,))
        return bool(row)

    def get_all_group_admins(self) -> list:
        return self._fetchall("SELECT * FROM group_admins", ())

    def get_notify_admins(self) -> list:
        return self._fetchall(
            "SELECT * FROM group_admins WHERE COALESCE(notify_enabled, FALSE) = TRUE", ()
        )

    def set_admin_notify(self, user_id: int, enabled: bool):
        self._execute(
            "UPDATE group_admins SET notify_enabled=%s WHERE user_id=%s",
            (bool(enabled), user_id),
        )

    def get_admin_notify(self, user_id: int) -> bool:
        row = self._fetchone(
            "SELECT notify_enabled FROM group_admins WHERE user_id=%s", (user_id,)
        )
        if not row:
            return False
        val = row.get('notify_enabled') if isinstance(row, dict) else row[0]
        return bool(val)

    def is_admin_block_notified(self, user_id: int) -> bool:
        row = self._fetchone(
            "SELECT block_notified FROM group_admins WHERE user_id=%s", (user_id,)
        )
        if not row:
            return False
        val = row.get('block_notified') if isinstance(row, dict) else row[0]
        return bool(val)

    def set_admin_block_notified(self, user_id: int, flag: bool):
        self._execute(
            "UPDATE group_admins SET block_notified=%s WHERE user_id=%s",
            (bool(flag), user_id),
        )

    def purge_forbidden_logs(self):
        try:
            self._execute(
                "DELETE FROM system_logs "
                "WHERE error_msg ILIKE %s OR error_msg ILIKE %s OR error_msg ILIKE %s",
                ('%Forbidden%', '%was blocked%', '%blocked by the user%'),
            )
        except Exception:
            pass

    def purge_timeout_logs(self):
        """Чистим транзиентные сетевые ошибки — AI-супервизор не должен их эскалировать."""
        try:
            self._execute(
                "DELETE FROM system_logs WHERE error_msg ILIKE %s OR error_msg ILIKE %s",
                ('%Timed out%', '%TimedOut%'),
            )
        except Exception:
            pass

    def set_admin_active_chat(self, user_id: int, chat_id: int):
        self._execute(
            "INSERT INTO settings (key, value) VALUES (%s,%s) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            (f"admin_active_chat_{user_id}", str(chat_id)),
        )

    def get_admin_active_chat(self, user_id: int) -> Optional[int]:
        row = self._fetchone("SELECT value FROM settings WHERE key=%s", (f"admin_active_chat_{user_id}",))
        if not row:
            return None
        try:
            return int(row["value"])
        except Exception:
            return None

    def clear_admin_active_chat(self, user_id: int):
        self._execute("DELETE FROM settings WHERE key=%s", (f"admin_active_chat_{user_id}",))

    # Back-compat
    def set_notification_chat(self, chat_id: int, chat_title: str):
        self.register_chat(chat_id, chat_title)
    def get_notification_chat(self) -> Optional[int]:
        chats = self.get_all_chats()
        return chats[0]["chat_id"] if chats else None

    # Topics
    def set_chat_topic(self, chat_id: int, topic_type: str, thread_id: int):
        if topic_type == "cyclic":
            self._execute("UPDATE chats SET cyclic_thread_id=%s WHERE chat_id=%s", (thread_id, chat_id))
        elif topic_type == "event":
            self._execute("UPDATE chats SET event_thread_id=%s WHERE chat_id=%s", (thread_id, chat_id))

    # OE
    def add_oe_task(self, chat_id: int, name: str, task_date: str, start_time: str, end_time: str, week_num: int, day_num: int,
                    admin_notify: str = '30,15,5', player_notify: str = '0'):
        row = self._fetchone(
            "INSERT INTO oe_tasks (chat_id,name,task_date,start_time,end_time,week_num,day_num,admin_notify_minutes,player_notify_minutes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (chat_id, name, task_date, start_time, end_time, week_num, day_num, admin_notify, player_notify),
        )
        new_id = int(row["id"])
        after = self.get_oe_task_by_id(new_id)
        self.log_audit(chat_id, None, None, "oe", new_id, "create", None, after)
        return new_id

    def clear_oe_tasks(self, chat_id: int):
        self._execute("DELETE FROM oe_tasks WHERE chat_id=%s", (chat_id,))

    def delete_oe_tasks_by_day_range(self, chat_id: int, day_from: int, day_to: int):
        self._execute(
            "DELETE FROM oe_tasks WHERE chat_id=%s AND day_num BETWEEN %s AND %s",
            (chat_id, day_from, day_to),
        )

    def get_oe_tasks_for_date(self, chat_id: int, task_date: str):
        return self._fetchall(
            "SELECT * FROM oe_tasks WHERE chat_id=%s AND task_date=%s AND status != 'skipped' ORDER BY start_time ASC",
            (chat_id, task_date),
        )

    def get_oe_tasks_for_week(self, chat_id: int, week_num: int):
        return self._fetchall(
            "SELECT * FROM oe_tasks WHERE chat_id=%s AND week_num=%s ORDER BY task_date ASC, start_time ASC",
            (chat_id, week_num),
        )

    def get_all_oe_tasks(self, chat_id: int):
        return self._fetchall("SELECT * FROM oe_tasks WHERE chat_id=%s ORDER BY task_date ASC, start_time ASC", (chat_id,))

    def get_oe_task_by_id(self, task_id: int):
        return self._fetchone("SELECT * FROM oe_tasks WHERE id=%s", (task_id,))

    def update_oe_task_status(self, task_id: int, status: str):
        self._execute("UPDATE oe_tasks SET status=%s WHERE id=%s", (status, task_id))

    def set_oe_tasks_pending_for_week(self, chat_id: int, week_num: int):
        self._execute(
            "UPDATE oe_tasks SET status='pending' WHERE chat_id=%s AND week_num=%s AND status != 'completed'",
            (chat_id, week_num),
        )

    def set_oe_paused(self, chat_id: int, paused: bool):
        val = 1 if paused else 0
        self._execute("UPDATE chats SET oe_paused=%s WHERE chat_id=%s", (val, chat_id))

    def is_oe_paused(self, chat_id: int) -> bool:
        row = self._fetchone("SELECT oe_paused FROM chats WHERE chat_id=%s", (chat_id,))
        return bool(row["oe_paused"]) if row and row.get("oe_paused") else False

    def delete_oe_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None):
        before = self.get_oe_task_by_id(task_id)
        self._execute("DELETE FROM oe_tasks WHERE id=%s", (task_id,))
        if before:
            self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "oe", task_id, "delete", before, None)

    def update_oe_task_times(self, task_id: int, start_time: str, end_time: str, task_date: str):
        self._execute(
            "UPDATE oe_tasks SET start_time=%s, end_time=%s, task_date=%s WHERE id=%s",
            (start_time, end_time, task_date, task_id),
        )

    def update_oe_task(self, task_id: int, actor_user_id: int = None, actor_name: str = None, **fields):
        before = self.get_oe_task_by_id(task_id)
        if not before:
            raise ValueError("oe task not found")
        allowed = {"name", "task_date", "start_time", "end_time", "status", "week_num", "day_num", "admin_notify_minutes", "player_notify_minutes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_sql = ", ".join([f"{k}=%s" for k in updates.keys()])
        params = list(updates.values()) + [task_id]
        self._execute(f"UPDATE oe_tasks SET {set_sql} WHERE id=%s", tuple(params))
        after = self.get_oe_task_by_id(task_id)
        self.log_audit(before.get("chat_id"), actor_user_id, actor_name, "oe", task_id, "update", before, after)

    def get_remaining_oe_tasks_for_day(self, chat_id: int, task_date: str, from_time: str):
        return self._fetchall(
            "SELECT * FROM oe_tasks WHERE chat_id=%s AND task_date=%s AND status != 'completed' AND status != 'skipped' AND start_time >= %s ORDER BY start_time ASC",
            (chat_id, task_date, from_time),
        )

    # Logs / supervisor
    def log_system_event(self, chat_id, user_id, event_type, error_msg):
        self._execute(
            "INSERT INTO system_logs (chat_id,user_id,event_type,error_msg) VALUES (%s,%s,%s,%s)",
            (chat_id, user_id, event_type, str(error_msg)),
        )

    def get_recent_logs(self, limit=10):
        # Исключаем Forbidden/blocked и TimedOut (транзиентные сетевые ошибки).
        return self._fetchall(
            "SELECT * FROM system_logs "
            "WHERE COALESCE(error_msg,'') NOT ILIKE %s "
            "AND COALESCE(error_msg,'') NOT ILIKE %s "
            "AND COALESCE(error_msg,'') NOT ILIKE %s "
            "AND COALESCE(error_msg,'') NOT ILIKE %s "
            "AND COALESCE(error_msg,'') NOT ILIKE %s "
            "ORDER BY timestamp DESC LIMIT %s",
            ('%Forbidden%', '%was blocked%', '%blocked by the user%', '%Timed out%', '%TimedOut%', int(limit)),
        )

    def clear_old_logs(self, days=7):
        # simplest: clear all when days=0, else clear older
        if int(days) <= 0:
            self._execute("DELETE FROM system_logs", ())
        else:
            self._execute("DELETE FROM system_logs WHERE timestamp < NOW() - (%s || ' days')::interval", (int(days),))

    def get_supervisor_last_notified(self) -> str:
        row = self._fetchone("SELECT value FROM settings WHERE key='supervisor_last_notified'")
        return row['value'] if row else ''

    def set_supervisor_last_notified(self, ts: str):
        self._execute(
            "INSERT INTO settings (key, value) VALUES ('supervisor_last_notified', %s) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            (ts,),
        )


class Database:
    """
    Facade: выбирает backend по окружению.
    - PostgreSQL если задан DATABASE_URL
    - иначе SQLite по DB_PATH
    Все методы делегируются в выбранный backend через __getattr__.
    """
    def __init__(self):
        if DATABASE_URL:
            self._impl = PostgresDatabase(DATABASE_URL)
        else:
            self._impl = SqliteDatabase(DB_PATH)

    def __getattr__(self, item):
        return getattr(self._impl, item)

