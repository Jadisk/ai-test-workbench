# -*- coding: utf-8 -*-
"""工作台本地聊天历史：完整消息、会话恢复与删除。"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterable

from . import config

_lock = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _db_path():
    return config.FILE_CHAT_HISTORY


@contextmanager
def _connection():
    with _lock:
        path = _db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            _ensure_schema(conn)
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            agent_session_id TEXT,
            title TEXT NOT NULL,
            model TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(conversation_id, turn_id, seq),
            FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_messages_conversation
        ON messages(conversation_id, seq, id);
        """
    )


def _title(text: str) -> str:
    normalized = " ".join((text or "").split())
    if not normalized:
        return "新对话"
    return normalized[:48] + ("…" if len(normalized) > 48 else "")


def _ensure_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
    provider: str,
    agent_session_id: str | None,
    title: str,
    model: str | None,
) -> None:
    now = _now()
    conn.execute(
        """
        INSERT INTO conversations(
            id, provider, agent_session_id, title, model, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            provider = excluded.provider,
            agent_session_id = COALESCE(excluded.agent_session_id, conversations.agent_session_id),
            title = CASE WHEN conversations.title = '新对话' THEN excluded.title ELSE conversations.title END,
            model = COALESCE(excluded.model, conversations.model),
            updated_at = excluded.updated_at
        """,
        (conversation_id, provider, agent_session_id, title, model, now, now),
    )


def append_user_turn(
    conversation_id: str,
    provider: str,
    agent_session_id: str | None,
    content: str,
    *,
    turn_id: str,
    model: str | None = None,
) -> None:
    with _connection() as conn:
        _ensure_conversation(
            conn, conversation_id, provider, agent_session_id, _title(content), model
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO messages(
                conversation_id, turn_id, seq, role, content, created_at
            ) VALUES (?, ?, 0, 'user', ?, ?)
            """,
            (conversation_id, turn_id, content, _now()),
        )


def append_messages(
    conversation_id: str,
    provider: str,
    agent_session_id: str | None,
    messages: Iterable[dict],
    *,
    turn_id: str,
    model: str | None = None,
) -> None:
    rows = [
        (message.get("role") or "assistant", str(message.get("content") or ""))
        for message in messages
    ]
    if not rows:
        return
    with _connection() as conn:
        _ensure_conversation(
            conn, conversation_id, provider, agent_session_id, "新对话", model
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO messages(
                conversation_id, turn_id, seq, role, content, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (conversation_id, turn_id, index, role, content, _now())
                for index, (role, content) in enumerate(rows, 1)
            ],
        )


def append_assistant_turn(
    conversation_id: str,
    provider: str,
    agent_session_id: str | None,
    content: str,
    *,
    turn_id: str,
    model: str | None = None,
) -> None:
    if content:
        append_messages(
            conversation_id,
            provider,
            agent_session_id,
            [{"role": "assistant", "content": content}],
            turn_id=turn_id,
            model=model,
        )


def list_conversations(limit: int = 100) -> list[dict]:
    with _connection() as conn:
        rows = conn.execute(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count
            FROM conversations c
            ORDER BY c.updated_at DESC, c.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_conversation(conversation_id: str) -> dict | None:
    with _connection() as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            return None
        messages = conn.execute(
            """
            SELECT role, content, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY seq, id
            """,
            (conversation_id,),
        ).fetchall()
    result = dict(row)
    result["messages"] = [dict(message) for message in messages]
    return result


def delete_conversation(conversation_id: str) -> bool:
    with _connection() as conn:
        cursor = conn.execute(
            "DELETE FROM conversations WHERE id = ?", (conversation_id,)
        )
    return cursor.rowcount > 0
