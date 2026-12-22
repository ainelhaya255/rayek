"""Shared attachment handling for Rayek (web uploads + Telegram files).

Extracts text from PDF/DOCX/XLSX/TXT-like files and transcribes voice/audio
through Groq Whisper. Used by both the web upload endpoint (app.main) and the
Telegram bot (app.telegram_bot) so both routes behave identically.
"""

from __future__ import annotations

import io
import json
import re
import secrets
import urllib.error
import urllib.request
import uuid
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .config import WORKSPACE_DIR

MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # Telegram Bot API download ceiling
AUDIO_EXTS = {".ogg", ".oga", ".mp3", ".m4a", ".wav", ".flac", ".webm", ".mp4", ".mpeg", ".mpga"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
TEXT_EXTS = {".pdf", ".docx", ".xlsx", ".txt", ".md", ".csv", ".json"}

GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"


class AttachmentError(Exception):
    """User-facing (Arabic) attachment failure."""


def sanitize_filename(name: str, fallback: str = "file") -> str:
    safe = re.sub(r"[^\w.\- ]+", "_", str(name or ""), flags=re.UNICODE).strip(" .")
    return safe or fallback


def file_ext(name: str) -> str:
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def extract_text(name: str, raw: bytes) -> str:
    """Best-effort text extraction; returns '' when nothing readable."""
    ext = file_ext(name)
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
            names = (
                ["word/document.xml"]
                if ext == ".docx"
                else [n for n in zf.namelist() if n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/")]
            )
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


def save_attachment(filename: str, raw: bytes, text: str = "") -> Path:
    """Save bytes under workspace/uploads with a unique prefix + .txt sidecar."""
    folder = WORKSPACE_DIR / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    safe = sanitize_filename(filename)
    stored = folder / f"{secrets.token_hex(4)}-{safe}"
    stored.write_bytes(raw)
    if text.strip():
        stored.with_name(stored.name + ".txt").write_text(text[:60000], encoding="utf-8")
    return stored


def _multipart_body(fields: dict[str, str], filename: str, raw: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = f"----rayek{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )
    safe_name = filename.replace('"', "_")
    chunks.append(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe_name}\"\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        + raw
        + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe_audio_sync(filename: str, raw: bytes, groq_api_key: str, mime_type: str = "") -> str:
    """Transcribe voice/audio with Groq Whisper. Raises AttachmentError (Arabic)."""
    key = (groq_api_key or "").strip()
    if not key:
        raise AttachmentError(
            "وصلني الصوت وحفظته، بس ما قدرتش أفرّغه لنص لأن مفتاح Groq مش مضبوط. "
            "ضيف GROQ_API_KEY في متغيرات السيرفر وابعته تاني."
        )
    ext = file_ext(filename)
    content_type = mime_type or {
        ".ogg": "audio/ogg", ".oga": "audio/ogg", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
        ".wav": "audio/wav", ".flac": "audio/flac", ".webm": "audio/webm", ".mp4": "audio/mp4",
    }.get(ext, "application/octet-stream")
    # Whisper keys off the filename extension; Telegram voice notes are .oga/.ogg.
    send_name = filename if ext in AUDIO_EXTS else (filename + ".ogg")
    body, ctype = _multipart_body(
        {"model": GROQ_WHISPER_MODEL, "language": "ar", "response_format": "json"},
        send_name, raw, content_type,
    )
    req = urllib.request.Request(
        GROQ_TRANSCRIBE_URL,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": ctype},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload: dict[str, Any] = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise AttachmentError(
            f"وصلني الصوت وحفظته، بس تفريغه لنص فشل من خدمة Groq (خطأ {exc.code}). "
            "جرّب تبعته تاني، ولو اتكرر اتأكد إن مفتاح Groq سليم وفيه رصيد."
            + (f" [{detail}]" if detail else "")
        ) from exc
    except Exception as exc:
        raise AttachmentError(
            f"وصلني الصوت وحفظته، بس تفريغه لنص فشل ({exc}). جرّب تبعته تاني."
        ) from exc
    text = str(payload.get("text") or "").strip()
    if not text:
        raise AttachmentError("وصلني الصوت وحفظته، بس التفريغ رجع فاضي — يمكن الصوت مش واضح. جرّب تسجيل أوضح.")
    return text
