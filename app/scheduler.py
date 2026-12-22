"""Lightweight background scheduler: due reminders + scheduled agent tasks.

A task whose notes start with «نفذ:» (created via the schedule_agent_task
tool or typed manually in the tasks tab) is *executed* by the agent when
due: the prompt runs through the normal agent/provider, and the result is
saved as a notification and sent to Telegram when configured. Plain tasks
stay simple reminders. Executed tasks are marked notified+done *before*
running so a failure or restart can never loop them.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from .config import SettingsManager
from .db import Database
from .telegram_bot import TelegramBotService

EXECUTE_PREFIX = "نفذ:"


def execution_prompt(task: dict[str, Any]) -> str | None:
    notes = str(task.get("notes") or "").strip()
    if notes.startswith(EXECUTE_PREFIX):
        return notes[len(EXECUTE_PREFIX):].strip() or str(task.get("title") or "").strip()
    return None


class ReminderScheduler:
    """Checks due tasks every 30 seconds; reminds or executes them."""

    def __init__(
        self,
        db: Database,
        settings: SettingsManager,
        telegram: TelegramBotService,
        agent: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.telegram = telegram
        self.agent = agent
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

    def _telegram_chat_id(self) -> str:
        cfg = self.settings.get_all()
        chat_id = str(cfg.get("telegram_default_chat_id", "")).strip()
        if not chat_id and cfg.get("telegram_allowed_ids"):
            chat_id = str(cfg["telegram_allowed_ids"]).split(",")[0].strip()
        return chat_id if cfg.get("telegram_bot_token") else ""

    async def _notify(self, title: str, body: str, source: str = "reminder") -> None:
        self.db.add_notification(title, body, source=source)
        chat_id = self._telegram_chat_id()
        if chat_id:
            try:
                await self.telegram.send_text(chat_id, f"{title}\n{body}"[:4000])
            except Exception:
                pass

    async def handle_task(self, task: dict[str, Any]) -> str:
        """Handle one due task. Returns 'reminded' or 'executed'/'failed'."""
        task_id = int(task["id"])
        prompt = execution_prompt(task)
        # Mark first: never re-run the same task, even on crash/failure.
        self.db.mark_task_notified(task_id)
        if prompt is None or self.agent is None:
            body = str(task["title"]) + (f"\n{task['notes']}" if task.get("notes") else "")
            await self._notify("⏰ تذكير بمهمة", body)
            return "reminded"

        self.db.set_task_status(task_id, "done")
        full_prompt = (
            f"{prompt}\n\n"
            "(دي مهمة مجدولة بتتنفذ دلوقتي لوحدها. نفّذها واكتب النتيجة جاهزة للإرسال. "
            "ممنوع تجدول مهام جديدة أو تعمل تذكيرات أثناء التنفيذ ده.)"
        )
        try:
            result = await self.agent.run(
                f"scheduled-{task_id}", full_prompt, source="scheduled",
                use_tools=True, allow_scheduling=False,
            )
            reply = str((result.get("message") or {}).get("content") or "").strip()
            if not result.get("ok") or not reply:
                raise RuntimeError(str(result.get("error") or "الموديل ما رجّعش نتيجة."))
        except Exception as exc:
            await self._notify(
                f"⚠️ مهمة مجدولة ما كملتش: {task['title']}",
                f"حاولت أنفذها في موعدها بس حصلت مشكلة: {exc}",
                source="scheduled",
            )
            return "failed"
        await self._notify(f"✅ خلصت مهمة مجدولة: {task['title']}", reply[:3000], source="scheduled")
        return "executed"

    async def run_due_once(self, now_iso: str | None = None) -> list[str]:
        now_local = now_iso or datetime.now().isoformat(timespec="minutes")
        outcomes = []
        for task in self.db.get_due_unnotified_tasks(now_local):
            outcomes.append(await self.handle_task(task))
        return outcomes

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_due_once()
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(30)
