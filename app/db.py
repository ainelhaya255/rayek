"""SQLite persistence layer for Rayek (conversations, memory, tasks, automations, logs)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, ensure_dirs

DB_PATH = DATA_DIR / "rayek.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thread-safe lightweight SQLite wrapper."""

    def __init__(self, path: Path = DB_PATH) -> None:
        ensure_dirs()
        self.path = path
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'web',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_events TEXT,
                    provider TEXT,
                    model TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'general',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    notes TEXT DEFAULT '',
                    due_at TEXT,
                    status TEXT NOT NULL DEFAULT 'open',
                    notified INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS webhooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    method TEXT NOT NULL DEFAULT 'POST',
                    description TEXT DEFAULT '',
                    headers_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'system',
                    read INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )

    # --- Conversations & Messages ---

    def create_conversation(self, title: str = "محادثة جديدة", source: str = "web", conv_id: str | None = None) -> dict[str, Any]:
        cid = conv_id or uuid.uuid4().hex[:12]
        now = utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO conversations (id, title, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (cid, title.strip() or "محادثة جديدة", source, now, now),
            )
        return {"id": cid, "title": title, "source": source, "created_at": now, "updated_at": now}

    def ensure_conversation(self, conv_id: str, title: str = "محادثة جديدة", source: str = "web") -> dict[str, Any]:
        existing = self.get_conversation(conv_id)
        if existing:
            return existing
        return self.create_conversation(title=title, source=source, conv_id=conv_id)

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            return dict(row) if row else None

    def list_conversations(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*, COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_conversation_title(self, conv_id: str, title: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title[:80].strip() or "محادثة", utc_now(), conv_id),
            )

    def delete_conversation(self, conv_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            return cur.rowcount > 0

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        tool_events: list[dict[str, Any]] | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        events_json = json.dumps(tool_events, ensure_ascii=False) if tool_events else None
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, tool_events, provider, model, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (conversation_id, role, content, events_json, provider, model, now),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
            return {
                "id": cur.lastrowid,
                "conversation_id": conversation_id,
                "role": role,
                "content": content,
                "tool_events": tool_events or [],
                "provider": provider,
                "model": model,
                "created_at": now,
            }

    def get_messages(self, conversation_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (conversation_id, limit),
            ).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                item["tool_events"] = json.loads(item["tool_events"]) if item.get("tool_events") else []
                out.append(item)
            return out

    # --- Memories ---

    def add_memory(self, content: str, category: str = "general") -> dict[str, Any]:
        now = utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO memories (category, content, created_at) VALUES (?, ?, ?)",
                (category.strip() or "general", content.strip(), now),
            )
            return {"id": cur.lastrowid, "category": category, "content": content.strip(), "created_at": now}

    def list_memories(self, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if query.strip():
                like = f"%{query.strip()}%"
                rows = conn.execute(
                    "SELECT * FROM memories WHERE content LIKE ? OR category LIKE ? ORDER BY id DESC LIMIT ?",
                    (like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    # --- Tasks / Reminders ---

    def add_task(self, title: str, notes: str = "", due_at: str | None = None) -> dict[str, Any]:
        now = utc_now()
        due_clean = due_at.strip() if due_at and due_at.strip() else None
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (title, notes, due_at, status, notified, created_at) VALUES (?, ?, ?, 'open', 0, ?)",
                (title.strip(), notes.strip(), due_clean, now),
            )
            return {
                "id": cur.lastrowid,
                "title": title.strip(),
                "notes": notes.strip(),
                "due_at": due_clean,
                "status": "open",
                "notified": 0,
                "created_at": now,
            }

    def list_tasks(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if status in {"open", "done"}:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY CASE WHEN due_at IS NULL THEN 1 ELSE 0 END, due_at ASC, id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY status DESC, CASE WHEN due_at IS NULL THEN 1 ELSE 0 END, due_at ASC, id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def set_task_status(self, task_id: int, status: str) -> bool:
        new_status = "done" if status == "done" else "open"
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (new_status, task_id))
            return cur.rowcount > 0

    def delete_task(self, task_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    def get_due_unnotified_tasks(self, now_iso: str) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'open' AND notified = 0 AND due_at IS NOT NULL AND due_at <= ?
                ORDER BY due_at ASC
                """,
                (now_iso,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_task_notified(self, task_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE tasks SET notified = 1 WHERE id = ?", (task_id,))

    # --- Webhooks (Automations) ---

    def add_webhook(
        self,
        name: str,
        url: str,
        method: str = "POST",
        description: str = "",
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        m = method.upper() if method.upper() in {"GET", "POST", "PUT"} else "POST"
        hj = json.dumps(headers or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO webhooks (name, url, method, description, headers_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name.strip(), url.strip(), m, description.strip(), hj, now),
            )
            return {
                "id": cur.lastrowid,
                "name": name.strip(),
                "url": url.strip(),
                "method": m,
                "description": description.strip(),
                "headers": headers or {},
                "created_at": now,
            }

    def list_webhooks(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM webhooks ORDER BY id DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["headers"] = json.loads(d.pop("headers_json") or "{}")
                out.append(d)
            return out

    def get_webhook_by_name_or_id(self, identifier: str | int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            if isinstance(identifier, int) or str(identifier).isdigit():
                row = conn.execute("SELECT * FROM webhooks WHERE id = ?", (int(identifier),)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM webhooks WHERE LOWER(name) = LOWER(?) LIMIT 1",
                    (str(identifier).strip(),),
                ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["headers"] = json.loads(d.pop("headers_json") or "{}")
            return d

    def delete_webhook(self, webhook_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM webhooks WHERE id = ?", (webhook_id,))
            return cur.rowcount > 0

    # --- Notifications ---

    def add_notification(self, title: str, body: str, source: str = "system") -> dict[str, Any]:
        now = utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notifications (title, body, source, read, created_at) VALUES (?, ?, ?, 0, ?)",
                (title, body, source, now),
            )
            return {"id": cur.lastrowid, "title": title, "body": body, "source": source, "read": 0, "created_at": now}

    def list_notifications(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def mark_notifications_read(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE notifications SET read = 1 WHERE read = 0")
