import sqlite3

import pytest
from clean_worker import create_and_fetch_task, init_tasks_table


def test_clean_worker_roundtrip():
    conn = sqlite3.connect(":memory:")
    try:
        init_tasks_table(conn)
        result = create_and_fetch_task(conn, "task-1", "  Build Pre-CI Gate  ")
        assert result == "Build Pre-CI Gate"
    finally:
        conn.close()


def test_clean_worker_rejects_empty_title():
    conn = sqlite3.connect(":memory:")
    try:
        init_tasks_table(conn)
        with pytest.raises(ValueError):
            create_and_fetch_task(conn, "task-2", "   ")
    finally:
        conn.close()
