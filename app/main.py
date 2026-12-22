"""FastAPI application server for Rayek (رايق)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import secrets
import zipfile
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import RayekAgent
from .config import STATIC_DIR, WORKSPACE_DIR, SettingsManager, ensure_dirs
from .db import Database
from .providers import LLMClient
from .scheduler import ReminderScheduler
from .telegram_bot import TelegramBotService
from .tools import ToolRegistry, _http_webhook_sync, _run_shell_sync, resolve_workspace_path

ensure_dirs()
settings = SettingsManager()
db = Database()
llm = LLMClient(settings)
tools = ToolRegistry(db, settings)
agent = RayekAgent(db, settings, llm, tools)
telegram_bot = TelegramBotService(agent, db, settings)
scheduler = ReminderScheduler(db, settings, telegram_bot, agent=agent)


def _seed_workspace() -> None:
    sample = WORKSPACE_DIR / "welcome.py"
    if not sample.exists():
        sample.write_text(
            '"""مجلد workspace/ هو مساحة عمل وكيل البرمجة."""\n\n'
            'def greet(name: str) -> str:\n'
            '    return f"أهلاً يا {name}! أنا Rayek وكيلك الخاص."\n\n'
            'if __name__ == "__main__":\n'
            '    print(greet("صديقي"))\n',
            encoding="utf-8",
        )


_seed_workspace()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await telegram_bot.start()
    await scheduler.start()
    yield
    await scheduler.stop()
    await telegram_bot.stop()


app = FastAPI(title="Rayek (رايق)", version="1.0.0", lifespan=lifespan)

NO_CACHE_PATHS = {"/", "/sw.js", "/manifest.json", "/static/app.js", "/static/styles.css", "/static/index.html"}

@app.middleware("http")
async def no_cache_shell(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in NO_CACHE_PATHS:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response



def verify_pin(x_agent_pin: str | None = Header(default=None)) -> None:
    configured = str(settings.get_all().get("agent_pin", "")).strip()
    if configured and x_agent_pin != configured:
        raise HTTPException(status_code=401, detail="رمز الدخول (PIN) غير صحيح أو مطلوب.")


# --- Request Models ---

class ChatRequest(BaseModel):
    conversation_id: str | None = None
    message: str = Field(default="", max_length=16000)
    use_tools: bool = True
    attachments: list[str] = Field(default_factory=list, max_length=5)


class UploadRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=200)
    content_base64: str = Field(..., min_length=1, max_length=22_000_000)


class MemoryRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    category: str = "general"


class TaskRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    notes: str = ""
    due_at: str | None = None


class TaskStatusRequest(BaseModel):
    status: str = Field(..., pattern="^(open|done)$")


class FileWriteRequest(BaseModel):
    path: str = Field(..., min_length=1)
    content: str = ""


class ShellRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=2000)


class WebhookRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=4, max_length=1000)
    method: str = "POST"
    description: str = ""
    headers: dict[str, str] = Field(default_factory=dict)


class WebhookTestRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


@app.get("/api/images/{name}")
async def generated_image(name: str) -> FileResponse:
    """Serve a generated image from workspace/images/. Filenames carry a
    random token; only plain image files in that folder are reachable."""
    if "/" in name or "\\" in name or ".." in name or not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        raise HTTPException(status_code=404, detail="الصورة غير موجودة.")
    target = WORKSPACE_DIR / "images" / name
    if not target.is_file():
        raise HTTPException(status_code=404, detail="الصورة غير موجودة.")
    media = "image/png" if name.lower().endswith(".png") else "image/jpeg"
    return FileResponse(target, media_type=media)


DOWNLOAD_MEDIA = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


@app.get("/api/files/download")
async def download_file(
    path: str = Query(...),
    pin: str | None = Query(default=None),
    x_agent_pin: str | None = Header(default=None),
) -> FileResponse:
    """PIN-protected download of a generated workspace file (documents/,
    images/, uploads/). PIN via X-Agent-Pin header (the chat UI fetches it
    as a blob) or ?pin= for a direct link."""
    configured = str(settings.get_all().get("agent_pin", "")).strip()
    if configured and x_agent_pin != configured and pin != configured:
        raise HTTPException(status_code=401, detail="رمز الدخول (PIN) غير صحيح أو مطلوب.")
    try:
        target = resolve_workspace_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rel_parts = target.relative_to(WORKSPACE_DIR.resolve()).parts
    if not rel_parts or rel_parts[0] not in {"documents", "images", "uploads"} or not target.is_file():
        raise HTTPException(status_code=404, detail="الملف غير موجود.")
    media = DOWNLOAD_MEDIA.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media, filename=target.name)


# --- Public Health & Auth Check ---

@app.get("/api/health")
async def health() -> dict[str, Any]:
    pub = settings.get_public()
    return {
        "ok": True,
        "agent_name": pub["agent_name"],
        "provider": pub["provider"],
        "model": pub["model"],
        "pin_required": pub["agent_pin_set"],
        "telegram": telegram_bot.get_status(),
    }


@app.post("/api/auth/verify")
async def auth_verify(x_agent_pin: str | None = Header(default=None)) -> dict[str, Any]:
    verify_pin(x_agent_pin)
    return {"ok": True}


# --- Settings & Providers ---

@app.get("/api/settings", dependencies=[Depends(verify_pin)])
async def get_settings() -> dict[str, Any]:
    data = settings.get_public()
    data["telegram_runtime"] = telegram_bot.get_status()
    return data


@app.put("/api/settings", dependencies=[Depends(verify_pin)])
async def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    tg_changed = any(k in patch for k in ("telegram_bot_token", "clear_telegram_token", "telegram_allowed_ids"))
    updated = settings.update(patch)
    if tg_changed:
        await telegram_bot.restart()
    updated["telegram_runtime"] = telegram_bot.get_status()
    return updated


class ProviderTestRequest(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


@app.post("/api/providers/test", dependencies=[Depends(verify_pin)])
async def test_provider(req: ProviderTestRequest | None = None) -> dict[str, Any]:
    # Test current form values (before saving); blank key falls back to saved key
    override = req.model_dump(exclude_none=True) if req else None
    return await llm.test_connection(override=override)


@app.get("/api/providers/models", dependencies=[Depends(verify_pin)])
async def list_provider_models(
    provider: str | None = Query(default=None),
    base_url: str | None = Query(default=None),
) -> dict[str, Any]:
    models = await llm.list_models(provider=provider, base_url=base_url)
    return {"models": models}



# --- File Uploads (chat attachments) ---
ALLOWED_UPLOAD_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".docx", ".xlsx", ".txt", ".md", ".csv", ".json"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _extract_text(name: str, raw: bytes) -> str:
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    try:
        if ext in {".txt", ".md", ".csv", ".json"}:
            return raw.decode("utf-8", errors="replace")
        if ext == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                return ""
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(raw)).pages)
        if ext in {".docx", ".xlsx"}:
            zf = zipfile.ZipFile(io.BytesIO(raw))
            parts = []
            names = ["word/document.xml"] if ext == ".docx" else [n for n in zf.namelist() if n in ("xl/sharedStrings.xml",) or n.startswith("xl/worksheets/")]
            for n in names:
                if n not in zf.namelist():
                    continue
                root = ET.fromstring(zf.read(n))
                texts = [t.text for t in root.iter() if t.tag.endswith("}t") or t.tag.endswith("}v")]
                parts.append(" ".join(x for x in texts if x))
            return "\n".join(parts)
    except Exception:
        return ""
    return ""


@app.post("/api/upload", dependencies=[Depends(verify_pin)])
async def upload_file(req: UploadRequest) -> dict[str, Any]:
    safe = re.sub(r"[^\w.\- ]+", "_", req.filename, flags=re.UNICODE).strip() or "file"
    ext = "." + safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
    if ext not in ALLOWED_UPLOAD_EXTS:
        raise HTTPException(status_code=400, detail="نوع الملف ده مش مدعوم. المدعوم: صور، PDF، Word، Excel، نص.")
    try:
        raw = base64.b64decode(req.content_base64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="الملف ما وصلش سليم، حاول تاني.") from exc
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="الملف أكبر من 15 ميجا.")
    folder = WORKSPACE_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    stored = f"{secrets.token_hex(4)}-{safe}"
    (folder / stored).write_bytes(raw)
    text = _extract_text(safe, raw)[:60000]
    if text.strip():
        (folder / (stored + ".txt")).write_text(text, encoding="utf-8")
    return {"path": f"uploads/{stored}", "name": safe, "size": len(raw), "text_extracted": bool(text.strip())}

# --- Conversations & Chat ---

@app.get("/api/conversations", dependencies=[Depends(verify_pin)])
async def list_conversations() -> dict[str, Any]:
    return {"conversations": db.list_conversations(limit=40)}


@app.post("/api/conversations", dependencies=[Depends(verify_pin)])
async def create_conversation() -> dict[str, Any]:
    return db.create_conversation()


@app.get("/api/conversations/{conv_id}/messages", dependencies=[Depends(verify_pin)])
async def get_conversation_messages(conv_id: str) -> dict[str, Any]:
    return {"conversation_id": conv_id, "messages": db.get_messages(conv_id, limit=120)}


@app.delete("/api/conversations/{conv_id}", dependencies=[Depends(verify_pin)])
async def delete_conversation(conv_id: str) -> dict[str, Any]:
    return {"deleted": db.delete_conversation(conv_id)}


@app.post("/api/chat", dependencies=[Depends(verify_pin)])
async def chat(req: ChatRequest) -> dict[str, Any]:
    message = req.message.strip()
    notes = []
    for rel in req.attachments:
        try:
            target = resolve_workspace_path(rel)
        except ValueError:
            continue
        if not target.is_file() or "uploads" not in target.parts:
            continue
        sidecar = target.with_name(target.name + ".txt")
        if sidecar.is_file():
            notes.append(f"[ملف مرفق: {target.name}]\n{sidecar.read_text(encoding='utf-8', errors='replace')[:12000]}")
        elif target.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            notes.append(f"[صورة مرفقة محفوظة في {rel} — لو الموديل ما يقدرش يشوف الصور قول كده بصراحة واطلب وصفها]")
        else:
            notes.append(f"[ملف مرفق: {target.name} محفوظ في {rel} — ما قدرناش نستخرج نصه]")
    if notes:
        message = (message or "لخّص الملف المرفق وقولي أهم ما فيه") + "\n\n" + "\n\n".join(notes)
    if not message:
        raise HTTPException(status_code=400, detail="اكتب رسالة أو ارفع ملف.")
    cid = req.conversation_id or db.create_conversation(title=message[:48])["id"]
    return await agent.run(cid, message, source="web", use_tools=req.use_tools)


# --- Memories ---

@app.get("/api/memories", dependencies=[Depends(verify_pin)])
async def list_memories(q: str = Query(default="")) -> dict[str, Any]:
    return {"memories": db.list_memories(query=q, limit=100)}


@app.post("/api/memories", dependencies=[Depends(verify_pin)])
async def add_memory(req: MemoryRequest) -> dict[str, Any]:
    return db.add_memory(req.content, req.category)


@app.delete("/api/memories/{memory_id}", dependencies=[Depends(verify_pin)])
async def delete_memory(memory_id: int) -> dict[str, Any]:
    return {"deleted": db.delete_memory(memory_id)}


# --- Tasks ---

@app.get("/api/tasks", dependencies=[Depends(verify_pin)])
async def list_tasks(status: str | None = Query(default=None)) -> dict[str, Any]:
    return {"tasks": db.list_tasks(status=status if status in {"open", "done"} else None)}


@app.post("/api/tasks", dependencies=[Depends(verify_pin)])
async def add_task(req: TaskRequest) -> dict[str, Any]:
    return db.add_task(req.title, req.notes, req.due_at)


@app.patch("/api/tasks/{task_id}", dependencies=[Depends(verify_pin)])
async def update_task(task_id: int, req: TaskStatusRequest) -> dict[str, Any]:
    return {"updated": db.set_task_status(task_id, req.status)}


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(verify_pin)])
async def delete_task(task_id: int) -> dict[str, Any]:
    return {"deleted": db.delete_task(task_id)}


# --- Workspace Files & Shell (Coding Agent) ---

@app.get("/api/files", dependencies=[Depends(verify_pin)])
async def list_files(path: str = Query(default=".")) -> dict[str, Any]:
    try:
        target = resolve_workspace_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.exists():
        return {"path": path, "files": []}
    entries = []
    for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:200]:
        rel = str(p.relative_to(WORKSPACE_DIR.resolve()))
        entries.append(
            {
                "name": p.name,
                "path": rel,
                "type": "dir" if p.is_dir() else "file",
                "size": p.stat().st_size if p.is_file() else 0,
            }
        )
    return {"path": str(target.relative_to(WORKSPACE_DIR.resolve())), "files": entries}


@app.get("/api/files/read", dependencies=[Depends(verify_pin)])
async def read_file(path: str = Query(...)) -> dict[str, Any]:
    try:
        target = resolve_workspace_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="الملف غير موجود.")
    return {
        "path": str(target.relative_to(WORKSPACE_DIR.resolve())),
        "content": target.read_text(encoding="utf-8", errors="replace"),
    }


@app.post("/api/files/write", dependencies=[Depends(verify_pin)])
async def write_file(req: FileWriteRequest) -> dict[str, Any]:
    try:
        target = resolve_workspace_path(req.path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if target == WORKSPACE_DIR.resolve():
        raise HTTPException(status_code=400, detail="اكتب اسم ملف صالح.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(req.content, encoding="utf-8")
    return {
        "saved": True,
        "path": str(target.relative_to(WORKSPACE_DIR.resolve())),
        "bytes": len(req.content.encode("utf-8")),
    }


@app.delete("/api/files", dependencies=[Depends(verify_pin)])
async def delete_file(path: str = Query(...)) -> dict[str, Any]:
    try:
        target = resolve_workspace_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if target == WORKSPACE_DIR.resolve() or not target.exists():
        raise HTTPException(status_code=404, detail="الملف غير موجود.")
    if target.is_dir():
        raise HTTPException(status_code=400, detail="حذف المجلدات غير متاح من الواجهة السريعة.")
    target.unlink()
    return {"deleted": True}


@app.post("/api/shell", dependencies=[Depends(verify_pin)])
async def run_shell(req: ShellRequest) -> dict[str, Any]:
    if not settings.get_all().get("allow_shell", True):
        raise HTTPException(status_code=403, detail="تشغيل الأوامر معطّل من الإعدادات.")
    try:
        return await asyncio.to_thread(_run_shell_sync, req.command, 25)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# --- Automations (Webhooks + Telegram + Notifications) ---

@app.get("/api/webhooks", dependencies=[Depends(verify_pin)])
async def list_webhooks() -> dict[str, Any]:
    return {"webhooks": db.list_webhooks()}


@app.post("/api/webhooks", dependencies=[Depends(verify_pin)])
async def add_webhook(req: WebhookRequest) -> dict[str, Any]:
    return db.add_webhook(req.name, req.url, req.method, req.description, req.headers)


@app.delete("/api/webhooks/{webhook_id}", dependencies=[Depends(verify_pin)])
async def delete_webhook(webhook_id: int) -> dict[str, Any]:
    return {"deleted": db.delete_webhook(webhook_id)}


@app.post("/api/webhooks/{webhook_id}/test", dependencies=[Depends(verify_pin)])
async def test_webhook(webhook_id: int, req: WebhookTestRequest) -> dict[str, Any]:
    wh = db.get_webhook_by_name_or_id(webhook_id)
    if not wh:
        raise HTTPException(status_code=404, detail="الويبهوك غير موجود.")
    try:
        res = await asyncio.to_thread(_http_webhook_sync, wh["url"], wh["method"], req.payload, wh.get("headers"))
        db.add_notification("اختبار أتمتة", f"{wh['name']} → HTTP {res['status']}", source="webhook")
        return {"ok": True, "response": res}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/notifications", dependencies=[Depends(verify_pin)])
async def list_notifications() -> dict[str, Any]:
    return {"notifications": db.list_notifications(limit=40)}


@app.post("/api/notifications/read", dependencies=[Depends(verify_pin)])
async def read_notifications() -> dict[str, Any]:
    db.mark_notifications_read()
    return {"ok": True}


@app.post("/api/telegram/restart", dependencies=[Depends(verify_pin)])
async def restart_telegram() -> dict[str, Any]:
    await telegram_bot.restart()
    return telegram_bot.get_status()


@app.get("/api/tools", dependencies=[Depends(verify_pin)])
async def list_tools() -> dict[str, Any]:
    return {"tools": [{"name": s["function"]["name"], "description": s["function"]["description"]} for s in tools.get_schemas()]}


# --- Static PWA ---

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")
