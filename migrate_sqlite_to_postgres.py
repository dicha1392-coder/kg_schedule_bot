import os
import sqlite3


def _require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing env {name}")
    return val


def main():
    """
    One-time migration script.

    Usage (PowerShell):
      $env:DATABASE_URL="postgres://..."
      python migrate_sqlite_to_postgres.py
    """
    database_url = _require_env("DATABASE_URL")
    sqlite_path = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "schedule.db"))

    from database import PostgresDatabase

    pg = PostgresDatabase(database_url)

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row

    def rows(table: str):
        return [dict(r) for r in src.execute(f"SELECT * FROM {table}").fetchall()]

    # Order matters for FK-like references
    data = {
        "chats": rows("chats"),
        "group_admins": rows("group_admins"),
        "settings": rows("settings"),
        "tasks": rows("tasks"),
        "event_tasks": rows("event_tasks"),
        "daily_todos": rows("daily_todos"),
        "pending_confirmations": rows("pending_confirmations"),
        "oe_tasks": rows("oe_tasks"),
        "system_logs": rows("system_logs"),
        "audit_log": rows("audit_log") if _table_exists(src, "audit_log") else [],
    }

    # chats
    for r in data["chats"]:
        pg._execute(
            "INSERT INTO chats (chat_id,chat_title,timezone,oe_start_date,cyclic_thread_id,event_thread_id,oe_paused) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (chat_id) DO UPDATE SET "
            "chat_title=EXCLUDED.chat_title, timezone=EXCLUDED.timezone, oe_start_date=EXCLUDED.oe_start_date, "
            "cyclic_thread_id=EXCLUDED.cyclic_thread_id, event_thread_id=EXCLUDED.event_thread_id, oe_paused=EXCLUDED.oe_paused",
            (
                r.get("chat_id"),
                r.get("chat_title", ""),
                r.get("timezone", "Europe/Moscow"),
                r.get("oe_start_date"),
                r.get("cyclic_thread_id"),
                r.get("event_thread_id"),
                r.get("oe_paused", 0),
            ),
        )

    # group_admins
    for r in data["group_admins"]:
        pg._execute(
            "INSERT INTO group_admins (user_id,username,full_name) VALUES (%s,%s,%s) "
            "ON CONFLICT (user_id) DO UPDATE SET username=EXCLUDED.username, full_name=EXCLUDED.full_name",
            (r.get("user_id"), r.get("username", ""), r.get("full_name", "")),
        )

    # settings
    for r in data["settings"]:
        pg._execute(
            "INSERT INTO settings (key,value) VALUES (%s,%s) "
            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
            (r.get("key"), r.get("value")),
        )

    # tasks (cyclic)
    for r in data["tasks"]:
        pg._execute(
            "INSERT INTO tasks (id,chat_id,day_of_week,name,start_time,end_time,description) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("day_of_week"),
                r.get("name"),
                r.get("start_time"),
                r.get("end_time"),
                r.get("description", ""),
            ),
        )

    # event_tasks
    for r in data["event_tasks"]:
        pg._execute(
            "INSERT INTO event_tasks (id,chat_id,name,event_date,event_time,admin_notify_minutes,player_notify_minutes,description) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("name"),
                r.get("event_date"),
                r.get("event_time"),
                r.get("admin_notify_minutes"),
                r.get("player_notify_minutes"),
                r.get("description", ""),
            ),
        )

    # daily_todos
    for r in data["daily_todos"]:
        pg._execute(
            "INSERT INTO daily_todos (id,chat_id,date,publish_time,content,published) "
            "VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("date"),
                r.get("publish_time"),
                r.get("content"),
                r.get("published", 0),
            ),
        )

    # pending_confirmations
    for r in data["pending_confirmations"]:
        pg._execute(
            "INSERT INTO pending_confirmations (id,task_type,task_id,chat_id,trigger_time,status,taken_by_id,taken_by_name,done_by_id,done_by_name) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("task_type"),
                r.get("task_id"),
                r.get("chat_id"),
                r.get("trigger_time"),
                r.get("status"),
                r.get("taken_by_id"),
                r.get("taken_by_name"),
                r.get("done_by_id"),
                r.get("done_by_name"),
            ),
        )

    # oe_tasks
    for r in data["oe_tasks"]:
        pg._execute(
            "INSERT INTO oe_tasks (id,chat_id,name,task_date,start_time,end_time,status,week_num,day_num) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("name"),
                r.get("task_date"),
                r.get("start_time"),
                r.get("end_time"),
                r.get("status", "pending"),
                r.get("week_num"),
                r.get("day_num"),
            ),
        )

    # system_logs (optional)
    for r in data["system_logs"]:
        pg._execute(
            "INSERT INTO system_logs (id,chat_id,user_id,event_type,error_msg,timestamp) "
            "VALUES (%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("user_id"),
                r.get("event_type"),
                r.get("error_msg"),
                r.get("timestamp"),
            ),
        )

    # audit_log (optional)
    for r in data["audit_log"]:
        pg._execute(
            "INSERT INTO audit_log (id,chat_id,actor_user_id,actor_name,entity_type,entity_id,action,before_json,after_json,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                r.get("id"),
                r.get("chat_id"),
                r.get("actor_user_id"),
                r.get("actor_name"),
                r.get("entity_type"),
                r.get("entity_id"),
                r.get("action"),
                r.get("before_json"),
                r.get("after_json"),
                r.get("created_at"),
            ),
        )

    # Fix sequences
    _set_seq(pg, "tasks", "id")
    _set_seq(pg, "event_tasks", "id")
    _set_seq(pg, "daily_todos", "id")
    _set_seq(pg, "pending_confirmations", "id")
    _set_seq(pg, "oe_tasks", "id")
    _set_seq(pg, "system_logs", "id")
    _set_seq(pg, "audit_log", "id")

    print("OK: migration completed.")


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _set_seq(pg, table: str, col: str):
    # Ensure SERIAL sequence is at least max(id)
    pg._execute(
        f"SELECT setval(pg_get_serial_sequence(%s,%s), COALESCE((SELECT MAX({col}) FROM {table}), 1), true)",
        (table, col),
    )


if __name__ == "__main__":
    main()

