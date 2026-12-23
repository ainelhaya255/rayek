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
from .attachments import (
    AUDIO_EXTS,
    IMAGE_EXTS,
    MAX_ATTACHMENT_BYTES,
    TEXT_EXTS,
    AttachmentError,
    extract_text,
    file_ext,
    sanitize_filename,
    save_attachment,
    transcribe_audio_sync,
)
from .config import PROVIDER_PRESETS, SettingsManager
from .db import Database


def _tg_call_sync(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 35) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _download_file_sync(token: str, file_id: str) -> bytes:
    """Download a Telegram file via Bot API getFile (20MB ceiling)."""
    info = _tg_call_sync(token, "getFile", {"file_id": file_id}, 20)
    if not info.get("ok"):
        raise AttachmentError("ما قدرتش أنزّل الملف من تليجرام. جرّب تبعته تاني.")
    result = info.get("result") or {}
    file_path = result.get("file_path") or ""
    size = int(result.get("file_size") or 0)
    if size > MAX_ATTACHMENT_BYTES:
        raise AttachmentError("الملف أكبر من 20 ميجا، وتليجرام ما بيسمحش للبوت ينزّل أكبر من كده. ابعت نسخة أصغر.")
    if not file_path:
        raise AttachmentError("ما قدرتش أنزّل الملف من تليجرام. جرّب تبعته تاني.")
    url = f"https://api.telegram.org/file/bot{token}/{file_path}"
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            raw = resp.read(MAX_ATTACHMENT_BYTES + 1)
    except Exception as exc:
        raise AttachmentError(f"تنزيل الملف من تليجرام فشل ({exc}). جرّب تبعته تاني.") from exc
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise AttachmentError("الملف أكبر من 20 ميجا، وتليجرام ما بيسمحش للبوت ينزّل أكبر من كده. ابعت نسخة أصغر.")
    return raw


def _parse_attachment(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Return {kind, file_id, filename, mime_type, file_size} for voice/audio/document/photo."""
    voice = msg.get("voice")
    if isinstance(voice, dict) and voice.get("file_id"):
        return {"kind": "voice", "file_id": voice["file_id"], "filename": "voice.ogg",
                "mime_type": voice.get("mime_type") or "audio/ogg", "file_size": voice.get("file_size") or 0}
    audio = msg.get("audio")
    if isinstance(audio, dict) and audio.get("file_id"):
        name = audio.get("file_name") or ((audio.get("title") or "audio") + ".mp3")
        return {"kind": "audio", "file_id": audio["file_id"], "filename": sanitize_filename(name, "audio.mp3"),
                "mime_type": audio.get("mime_type") or "", "file_size": audio.get("file_size") or 0}
    doc = msg.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        return {"kind": "document", "file_id": doc["file_id"],
                "filename": sanitize_filename(doc.get("file_name") or "document"),
                "mime_type": doc.get("mime_type") or "", "file_size": doc.get("file_size") or 0}
    photos = msg.get("photo")
    if isinstance(photos, list) and photos:
        largest = max((p for p in photos if isinstance(p, dict) and p.get("file_id")),
                      key=lambda p: int(p.get("file_size") or 0), default=None)
        if largest:
            return {"kind": "photo", "file_id": largest["file_id"], "filename": "photo.jpg",
                    "mime_type": "image/jpeg", "file_size": largest.get("file_size") or 0}
    return None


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
                "ابعتلي أي سؤال أو مهمة أو طلب برمجة.\n"
                "وتقدر تبعت فويس نوت أو ملف PDF/Word/Excel أو صورة، وأنا أقراه وأرد عليك.\n\n"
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

    def _groq_key(self) -> str:
        cfg = self.settings.get_all()
        keys = cfg.get("provider_keys") or {}
        return str(keys.get("groq") or "").strip()

    async def _attachment_prompt(self, token: str, att: dict[str, Any], caption: str) -> str:
        """Download + save an attachment, return the prompt text for the agent.

        Raises AttachmentError with an honest Arabic message on failure.
        """
        if int(att.get("file_size") or 0) > MAX_ATTACHMENT_BYTES:
            raise AttachmentError("الملف أكبر من 20 ميجا، وتليجرام ما بيسمحش للبوت ينزّل أكبر من كده. ابعت نسخة أصغر.")
        raw = await asyncio.to_thread(_download_file_sync, token, att["file_id"])
        name = att["filename"]
        ext = file_ext(name)
        mime = str(att.get("mime_type") or "")
        is_audio = att["kind"] in {"voice", "audio"} or ext in AUDIO_EXTS or mime.startswith("audio/")
        if is_audio:
            # Save first so the recording is kept even if transcription fails.
            stored = save_attachment(name, raw)
            transcript = await asyncio.to_thread(transcribe_audio_sync, name, raw, self._groq_key(), mime)
            stored.with_name(stored.name + ".txt").write_text(transcript[:60000], encoding="utf-8")
            ask = caption or "لخّصلي التسجيل الصوتي ده وقولي أهم ما فيه"
            return (
                f"{ask}\n\n[تفريغ التسجيل الصوتي المرفق: {name} | محفوظ: uploads/{stored.name}]\n"
                f"{transcript[:12000]}"
            )
        if att["kind"] == "photo" or ext in IMAGE_EXTS or mime.startswith("image/"):
            stored = save_attachment(name, raw)
            ask = caption or "وصفلي الصورة المرفقة دي"
            return (
                f"{ask}\n\n[صورة مرفقة محفوظة في uploads/{stored.name} — "
                "لو الموديل ما يقدرش يشوف الصور قول كده بصراحة واطلب وصفها]"
            )
        text = extract_text(name, raw)
        stored = save_attachment(name, raw, text)
        ask = caption or "لخّص الملف المرفق وقولي أهم ما فيه"
        if text.strip():
            return (
                f"{ask}\n\n[ملف مرفق: {name} | محفوظ: uploads/{stored.name} | "
                f"نصه المستخرج: uploads/{stored.name}.txt]\n{text[:12000]}"
            )
        if ext in TEXT_EXTS:
            return (
                f"{ask}\n\n[ملف مرفق: {name} محفوظ في uploads/{stored.name} — "
                "ما قدرناش نستخرج نصه، يمكن يكون ممسوح ضوئيًا أو فاضي. قول كده بصراحة]"
            )
        return (
            f"{ask}\n\n[ملف مرفق: {name} محفوظ في uploads/{stored.name} — "
            "نوعه مش مدعوم للقراءة. المدعوم: PDF وWord وExcel ونص وصوت وصور. قول كده بصراحة]"
        )

    async def _handle_message(self, token: str, msg: dict[str, Any]) -> None:
        text = (msg.get("text") or "").strip()
        caption = (msg.get("caption") or "").strip()
        chat = msg.get("chat") or {}
        user = msg.get("from") or {}
        chat_id = str(chat.get("id", ""))
        user_id = str(user.get("id", chat_id))
        att = _parse_attachment(msg)
        if not chat_id or (not text and not att):
            if chat_id and any(k in msg for k in ("sticker", "video", "video_note", "animation")):
                allowed = self._allowed_ids()
                if not allowed or user_id in allowed or chat_id in allowed:
                    await self.send_text(
                        chat_id,
                        "النوع ده مش مدعوم لسه. ابعتلي نص أو فويس نوت أو ملف PDF/Word/Excel أو صورة.",
                    )
            return

        allowed = self._allowed_ids()
        if allowed and user_id not in allowed and chat_id not in allowed:
            await self.send_text(chat_id, f"عذراً، هذا الوكيل خاص. رقمك هو {user_id}.")
            return

        if text.startswith("/") and not att:
            reply = await self._handle_command(chat_id, text)
            if reply is not None:
                await self.send_text(chat_id, reply)
                return

        prompt = text or caption
        if att:
            try:
                prompt = await self._attachment_prompt(token, att, caption or text)
            except AttachmentError as exc:
                await self.send_text(chat_id, str(exc))
                return
            except Exception as exc:  # never drop an attachment silently
                await self.send_text(chat_id, f"وصلني المرفق بس حصلت مشكلة وأنا بعالجه ({exc}). جرّب تبعته تاني.")
                return

        try:
            await asyncio.to_thread(_tg_call_sync, token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, 10)
        except Exception:
            pass
        result = await self.agent.run(f"tg_{chat_id}", prompt, source="telegram")
        await self.send_text(chat_id, result["message"]["content"])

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
                    await self._handle_message(token, update.get("message") or {})
            except asyncio.CancelledError:
                break
            except (urllib.error.URLError, Exception) as exc:
                self.last_error = str(exc)
                await asyncio.sleep(5)


def _split_chunks(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    return [text[i : i + size] for i in range(0, len(text), size)]
