import sqlite3
from typing import Optional


def init_tasks_table(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
    conn.commit()


def create_and_fetch_task(conn: sqlite3.Connection, task_id: str, title: str) -> Optional[str]:
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Task title must not be empty")
    conn.execute("INSERT INTO tasks (id, title) VALUES (?, ?)", (task_id, clean_title))
    conn.commit()
    row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return str(row[0]) if row else None
