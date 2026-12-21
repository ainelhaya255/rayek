"""Async long-polling Telegram bot for Rayek.

Long-polling needs NO public IP, webhook, or domain — ideal for running on a
phone (Termux), home PC, or private VPS.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any

from .agent import RayekAgent
from .config import PROVIDER_PRESETS, SettingsManager
from .db import Database


def _tg_call_sync(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


class TelegramBotService:
    """Background polling loop connecting Telegram chats to RayekAgent."""

    def __init__(self, agent: RayekAgent, db: Database, settings: SettingsManager) -> None:
        self.agent = agent
        self.db = db
        self.settings = settings
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._offset = 0
        self.status = "stopped"
        self.bot_username = ""
        self.last_error = ""

    def _allowed_ids(self) -> set[str]:
        raw = self.settings.get_all().get("telegram_allowed_ids", "")
        return {part.strip() for part in str(raw).split(",") if part.strip()}

    async def start(self) -> None:
        token = self.settings.get_all().get("telegram_bot_token", "").strip()
        if not token:
            self.status = "unconfigured"
            self.last_error = ""
            return
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self.status = "starting"
        self.last_error = ""
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.status = "stopped"

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    def get_status(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "bot_username": self.bot_username,
            "last_error": self.last_error,
            "configured": bool(self.settings.get_all().get("telegram_bot_token", "").strip()),
        }

    async def send_text(self, chat_id: str, text: str) -> None:
        token = self.settings.get_all().get("telegram_bot_token", "").strip()
        if not token or not chat_id:
            return
        for chunk in _split_chunks(text, 3900):
            await asyncio.to_thread(_tg_call_sync, token, "sendMessage", {"chat_id": chat_id, "text": chunk}, 15)

    async def _handle_command(self, chat_id: str, text: str) -> str | None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/start":
            return (
                "أهلاً بيك في رايق (Rayek)!\n"
                "ابعتلي أي سؤال أو مهمة أو طلب برمجة.\n\n"
                "الأوامر السريعة:\n"
                "/model — عرض أو تغيير المزوّد والموديل\n"
                "/tasks — عرض المهام المفتوحة\n"
                "/mem — عرض أو حفظ ذكرى\n"
                "/new — بدء محادثة جديدة\n"
                f"/id — رقم حسابك ({chat_id})"
            )
        if cmd == "/id":
            return f"معرّف المحادثة الخاص بك (Chat ID): {chat_id}"
        if cmd == "/new":
            self.db.delete_conversation(f"tg_{chat_id}")
            return "تم بدء محادثة جديدة."
        if cmd == "/tasks":
            tasks = self.db.list_tasks(status="open", limit=15)
            if not tasks:
                return "مافيش مهام مفتوحة حالياً."
            return "المهام المفتوحة:\n" + "\n".join(
                f"• #{t['id']} {t['title']}" + (f" ({t['due_at']})" if t.get("due_at") else "") for t in tasks
            )
        if cmd == "/mem":
            if arg:
                self.db.add_memory(arg, category="telegram")
                return "تم الحفظ في الذاكرة."
            mems = self.db.list_memories(limit=12)
            if not mems:
                return "الذاكرة فاضية حالياً."
            return "آخر الذكريات:\n" + "\n".join(f"• {m['content']}" for m in mems)
        if cmd == "/model":
            cfg = self.settings.get_all()
            if not arg:
                keys = ", ".join(PROVIDER_PRESETS.keys())
                return (
                    f"المزوّد الحالي: {cfg['provider']}\n"
                    f"الموديل: {cfg['model']}\n\n"
                    f"للتبديل: /model <provider> [model_name]\n"
                    f"المتاح: {keys}"
                )
            sub = arg.split(maxsplit=1)
            new_prov = sub[0].lower()
            patch: dict[str, Any] = {}
            if new_prov in PROVIDER_PRESETS:
                patch["provider"] = new_prov
                if len(sub) > 1:
                    patch["model"] = sub[1].strip()
            else:
                patch["model"] = arg
            updated = self.settings.update(patch)
            return f"تم التبديل إلى: {updated['provider']} / {updated['model']}"
        return None

    async def _run_loop(self) -> None:
        token = self.settings.get_all().get("telegram_bot_token", "").strip()
        try:
            me = await asyncio.to_thread(_tg_call_sync, token, "getMe", {}, 15)
            if me.get("ok"):
                self.bot_username = me["result"].get("username", "")
                self.status = "running"
            else:
                self.status = "error"
                self.last_error = str(me)
                return
        except Exception as exc:
            self.status = "error"
            self.last_error = f"فشل التحقق من توكن البوت: {exc}"
            return

        while not self._stop_event.is_set():
            try:
                res = await asyncio.to_thread(
                    _tg_call_sync,
                    token,
                    "getUpdates",
                    {"offset": self._offset, "timeout": 25, "allowed_updates": ["message"]},
                    35,
                )
                self.status = "running"
                self.last_error = ""
                for update in res.get("result", []):
                    self._offset = max(self._offset, int(update["update_id"]) + 1)
                    msg = update.get("message") or {}
                    text = (msg.get("text") or "").strip()
                    chat = msg.get("chat") or {}
                    user = msg.get("from") or {}
                    chat_id = str(chat.get("id", ""))
                    user_id = str(user.get("id", chat_id))
                    if not text or not chat_id:
                        continue

                    allowed = self._allowed_ids()
                    if allowed and user_id not in allowed and chat_id not in allowed:
                        await self.send_text(chat_id, f"عذراً، هذا الوكيل خاص. رقمك هو {user_id}.")
                        continue

                    if text.startswith("/"):
                        reply = await self._handle_command(chat_id, text)
                        if reply is not None:
                            await self.send_text(chat_id, reply)
                            continue

                    await asyncio.to_thread(_tg_call_sync, token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, 10)
                    result = await self.agent.run(f"tg_{chat_id}", text, source="telegram")
                    await self.send_text(chat_id, result["message"]["content"])
            except asyncio.CancelledError:
                break
            except (urllib.error.URLError, Exception) as exc:
                self.last_error = str(exc)
                await asyncio.sleep(5)


def _split_chunks(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]
