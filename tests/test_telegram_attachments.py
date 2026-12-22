"""Tests for Telegram attachment handling (voice/audio/document/photo/caption)."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import attachments, telegram_bot
from app.attachments import AttachmentError, extract_text, transcribe_audio_sync
from app.telegram_bot import TelegramBotService, _parse_attachment


def _docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="urn:x"><w:body><w:p><w:r>'
            f"<w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


def test_extract_text_types() -> None:
    assert "مرحبا" in extract_text("a.txt", "مرحبا بالعالم".encode())
    assert "تقرير" in extract_text("a.docx", _docx_bytes("تقرير شهري"))
    assert extract_text("a.xyz", b"junk") == ""


def test_parse_attachment_kinds() -> None:
    voice = _parse_attachment({"voice": {"file_id": "v1", "mime_type": "audio/ogg", "file_size": 10}})
    assert voice and voice["kind"] == "voice" and voice["filename"] == "voice.ogg"
    audio = _parse_attachment({"audio": {"file_id": "a1", "file_name": "ندا.m4a", "file_size": 10}})
    assert audio and audio["kind"] == "audio" and audio["filename"].endswith(".m4a")
    doc = _parse_attachment({"document": {"file_id": "d1", "file_name": "ياسمين احمد محمد.pdf", "file_size": 10}})
    assert doc and doc["kind"] == "document" and doc["filename"].endswith(".pdf")
    photo = _parse_attachment({"photo": [{"file_id": "small", "file_size": 5}, {"file_id": "big", "file_size": 50}]})
    assert photo and photo["file_id"] == "big"
    assert _parse_attachment({"text": "سلام"}) is None


def test_transcribe_without_key_is_honest_arabic() -> None:
    try:
        transcribe_audio_sync("voice.ogg", b"x", "")
    except AttachmentError as exc:
        assert "Groq" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected AttachmentError")


def test_transcribe_groq_request(monkeypatch=None) -> None:
    captured = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"text": "السلام عليكم يا درش"}).encode()

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["auth"] = req.headers.get("Authorization")
        captured["body"] = req.data
        return FakeResp()

    orig = attachments.urllib.request.urlopen
    attachments.urllib.request.urlopen = fake_urlopen
    try:
        text = transcribe_audio_sync("ندا.m4a", b"fake-audio", "test-key", "audio/mp4")
    finally:
        attachments.urllib.request.urlopen = orig
    assert text == "السلام عليكم يا درش"
    assert captured["url"].endswith("/audio/transcriptions")
    assert captured["auth"] == "Bearer test-key"
    assert b"whisper-large-v3-turbo" in captured["body"]
    assert "ندا.m4a".encode() in captured["body"]


class FakeAgent:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def run(self, cid, prompt, source="web", use_tools=True):
        self.prompts.append(prompt)
        return {"message": {"content": "تمام يا درش"}}


class FakeSettings:
    def get_all(self):
        return {
            "telegram_bot_token": "tok",
            "telegram_allowed_ids": "42",
            "provider_keys": {"groq": "test-key"},
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
        }

    def update(self, patch):
        return {**self.get_all(), **patch}


def _service(agent: FakeAgent) -> TelegramBotService:
    svc = TelegramBotService(agent, db=None, settings=FakeSettings())  # type: ignore[arg-type]
    svc.sent: list[tuple[str, str]] = []  # type: ignore[attr-defined]

    async def fake_send(chat_id, text):
        svc.sent.append((chat_id, text))  # type: ignore[attr-defined]

    svc.send_text = fake_send  # type: ignore[method-assign]
    return svc


def test_handle_voice_and_document_and_photo(tmp_path=None) -> None:
    agent = FakeAgent()
    svc = _service(agent)

    orig_download = telegram_bot._download_file_sync
    orig_transcribe = telegram_bot.transcribe_audio_sync
    orig_save = telegram_bot.save_attachment
    saved: dict[str, bytes] = {}

    def fake_save(name, raw, text=""):
        saved[name] = raw
        p = Path("/tmp") / f"rayek-test-{name}"
        p.write_bytes(raw)
        return p

    telegram_bot.save_attachment = fake_save
    try:
        # Voice note -> transcribed -> agent sees transcript + caption ask
        telegram_bot._download_file_sync = lambda token, fid: b"ogg-bytes"
        telegram_bot.transcribe_audio_sync = lambda name, raw, key, mime="": "محتوى التسجيل الصوتي"
        asyncio.run(svc._handle_message("tok", {
            "chat": {"id": 42}, "from": {"id": 42},
            "voice": {"file_id": "v1", "mime_type": "audio/ogg", "file_size": 9},
            "caption": "لخص ده",
        }))
        assert "محتوى التسجيل الصوتي" in agent.prompts[-1]
        assert "لخص ده" in agent.prompts[-1]
        assert svc.sent[-1][1] == "تمام يا درش"  # type: ignore[attr-defined]

        # PDF document (text layer via txt stand-in ext) -> extracted text in prompt
        telegram_bot._download_file_sync = lambda token, fid: "نص الملف المهم".encode()
        asyncio.run(svc._handle_message("tok", {
            "chat": {"id": 42}, "from": {"id": 42},
            "document": {"file_id": "d1", "file_name": "تقرير.txt", "file_size": 20},
        }))
        assert "نص الملف المهم" in agent.prompts[-1]
        assert "لخّص الملف المرفق" in agent.prompts[-1]

        # Photo -> saved + honest note
        telegram_bot._download_file_sync = lambda token, fid: b"jpg-bytes"
        asyncio.run(svc._handle_message("tok", {
            "chat": {"id": 42}, "from": {"id": 42},
            "photo": [{"file_id": "p1", "file_size": 9}],
        }))
        assert "صورة مرفقة" in agent.prompts[-1]

        # Transcription failure -> honest Arabic reply, agent not called with fake content
        def boom(name, raw, key, mime=""):
            raise AttachmentError("وصلني الصوت وحفظته، بس تفريغه فشل.")

        telegram_bot.transcribe_audio_sync = boom
        before = len(agent.prompts)
        asyncio.run(svc._handle_message("tok", {
            "chat": {"id": 42}, "from": {"id": 42},
            "voice": {"file_id": "v2", "file_size": 9},
        }))
        assert len(agent.prompts) == before
        assert "تفريغه فشل" in svc.sent[-1][1]  # type: ignore[attr-defined]

        # Stranger attachment -> rejected before any download
        telegram_bot._download_file_sync = lambda token, fid: (_ for _ in ()).throw(AssertionError("downloaded!"))
        asyncio.run(svc._handle_message("tok", {
            "chat": {"id": 99}, "from": {"id": 99},
            "document": {"file_id": "d9", "file_name": "x.pdf", "file_size": 1},
        }))
        assert "خاص" in svc.sent[-1][1]  # type: ignore[attr-defined]
    finally:
        telegram_bot._download_file_sync = orig_download
        telegram_bot.transcribe_audio_sync = orig_transcribe
        telegram_bot.save_attachment = orig_save


if __name__ == "__main__":
    test_extract_text_types()
    test_parse_attachment_kinds()
    test_transcribe_without_key_is_honest_arabic()
    test_transcribe_groq_request()
    test_handle_voice_and_document_and_photo()
    print("telegram attachment tests: OK")
