"""Lightweight background scheduler for due task reminders."""

from __future__ import annotations

import asyncio
from datetime import datetime

from .config import SettingsManager
from .db import Database
from .telegram_bot import TelegramBotService


class ReminderScheduler:
    """Checks due tasks every 30 seconds and dispatches in-app + Telegram reminders."""

    def __init__(self, db: Database, settings: SettingsManager, telegram: TelegramBotService) -> None:
        self.db = db
        self.settings = settings
        self.telegram = telegram
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                now_local = datetime.now().isoformat(timespec="minutes")
                due = self.db.get_due_unnotified_tasks(now_local)
                for task in due:
                    title = "تذكير بمهمة"
                    body = task["title"] + (f"\n{task['notes']}" if task.get("notes") else "")
                    self.db.add_notification(title, body, source="reminder")
                    cfg = self.settings.get_all()
                    chat_id = cfg.get("telegram_default_chat_id", "").strip()
                    if not chat_id and cfg.get("telegram_allowed_ids"):
                        chat_id = cfg["telegram_allowed_ids"].split(",")[0].strip()
                    if cfg.get("telegram_bot_token") and chat_id:
                        try:
                            await self.telegram.send_text(chat_id, f"⏰ {title}: {body}")
                        except Exception:
                            pass
                    self.db.mark_task_notified(int(task["id"]))
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(30)
