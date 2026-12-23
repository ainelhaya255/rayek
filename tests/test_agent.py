"""Automated tests for Rayek (config, db, tools, sandbox, agent loop, FastAPI endpoints)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import subprocess
import time
import urllib.error
import urllib.request

from app import config
from app.agent import RayekAgent, clean_reply_text, last_attachment_context
from app.config import SettingsManager
from app.db import Database
from app.tools import ToolRegistry, resolve_workspace_path


class FakeLLM:
    """Deterministic mock LLM that tests multi-step tool calling."""

    def __init__(self) -> None:
        self.calls = 0

    async def chat_completion(self, messages, tools=None, override=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "save_memory",
                                        "arguments": json.dumps({"content": "المستخدم يفضل بايثون", "category": "code"}),
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "calculate",
                                        "arguments": json.dumps({"expression": "(15 + 5) * 3"}),
                                    },
                                },
                            ],
                        }
                    }
                ]
            }
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 2, f"Expected 2 tool messages, got {len(tool_msgs)}"
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "تم الحفظ في الذاكرة والناتج هو 60.",
                    }
                }
            ]
        }


def _req(base: str, method: str, path: str, body=None, headers=None):
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if "application/json" in resp.headers.get("Content-Type", "") else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, raw


def test_settings_and_masking():
    with tempfile.TemporaryDirectory() as tmp:
        sm = SettingsManager(Path(tmp) / "settings.json")
        pub = sm.update({"provider": "gemini", "api_key": "AIzaSyTestSecretKey1234", "agent_pin": "2468"})
        assert pub["provider"] == "gemini"
        assert pub["api_key_set"] is True
        assert "TestSecret" not in pub["api_key_masked"]
        assert pub["agent_pin_set"] is True

        pub2 = sm.update({"model": "gemini-2.5-pro", "api_key": ""})
        assert pub2["model"] == "gemini-2.5-pro"
        assert pub2["api_key_set"] is True
        assert sm.get_active_api_key() == "AIzaSyTestSecretKey1234"


def test_workspace_sandbox():
    p = resolve_workspace_path("sub/demo.py")
    assert config.WORKSPACE_DIR.resolve() in p.parents
    try:
        resolve_workspace_path("../../etc/passwd")
        raise AssertionError("Path traversal should have been blocked")
    except ValueError:
        pass


def test_agent_tool_calling_loop():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sm = SettingsManager(tmp_path / "settings.json")
        db = Database(tmp_path / "rayek.db")
        tools = ToolRegistry(db, sm)
        fake_llm = FakeLLM()
        agent = RayekAgent(db, sm, fake_llm, tools)

        res = asyncio.run(agent.run("conv_test", "احفظ إني بحب بايثون واحسب (15+5)*3"))
        assert res["ok"] is True
        assert len(res["message"]["tool_events"]) == 2
        assert "60" in res["message"]["content"]
        assert any("بايثون" in m["content"] for m in db.list_memories(limit=50))  # + seeded profile memories


def test_api_endpoints_and_pin():
    port = 18089
    base = f"http://127.0.0.1:{port}"
    import os
    _tmp = tempfile.mkdtemp(prefix="rayek-api-test-")
    _env = {**os.environ, "RAYEK_DATA_DIR": f"{_tmp}/data", "RAYEK_WORKSPACE_DIR": f"{_tmp}/workspace",
            "RAYEK_ALLOW_SHELL": "true", "AGENT_PIN": "", "RAYEK_PIN": ""}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_env,
    )
    try:
        # Wait for server ready
        for _ in range(30):
            try:
                code, data = _req(base, "GET", "/api/health")
                if code == 200 and data.get("ok"):
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise AssertionError("Server did not start in time")

        # Static PWA assets
        for asset in ("/", "/manifest.json", "/sw.js", "/static/styles.css", "/static/app.js", "/static/icon.svg"):
            code, _ = _req(base, "GET", asset)
            assert code == 200, f"Asset {asset} returned {code}"

        # Tools schema list
        code, tools_data = _req(base, "GET", "/api/tools")
        assert code == 200 and len(tools_data["tools"]) >= 15
        assert {"create_document", "research_web", "schedule_agent_task"} <= {t["name"] for t in tools_data["tools"]}

        # Files write/read/shell/delete round-trip
        code, _ = _req(base, "POST", "/api/files/write", {"path": "_test_check.py", "content": "print('rayek_ok')"})
        assert code == 200
        code, rdata = _req(base, "GET", "/api/files/read?path=_test_check.py")
        assert code == 200 and "rayek_ok" in rdata["content"]
        code, sdata = _req(base, "POST", "/api/shell", {"command": "python3 _test_check.py"})
        assert code == 200 and "rayek_ok" in sdata["stdout"]
        code, _ = _req(base, "DELETE", "/api/files?path=_test_check.py")
        assert code == 200

        # Path traversal rejected via API
        code, _ = _req(base, "GET", "/api/files/read?path=../../etc/passwd")
        assert code == 400

        # Tasks & Memory CRUD
        code, t = _req(base, "POST", "/api/tasks", {"title": "Test Task"})
        assert code == 200
        code, u = _req(base, "PATCH", f"/api/tasks/{t['id']}", {"status": "done"})
        assert code == 200 and u["updated"] is True
        code, d = _req(base, "DELETE", f"/api/tasks/{t['id']}")
        assert code == 200 and d["deleted"] is True

        code, m = _req(base, "POST", "/api/memories", {"content": "Test Memory", "category": "pref"})
        assert code == 200
        code, d = _req(base, "DELETE", f"/api/memories/{m['id']}")
        assert code == 200 and d["deleted"] is True

        # Webhook CRUD
        code, wh = _req(base, "POST", "/api/webhooks", {"name": "test_hook", "url": "https://example.com/hook", "method": "POST"})
        assert code == 200
        code, d = _req(base, "DELETE", f"/api/webhooks/{wh['id']}")
        assert code == 200 and d["deleted"] is True

        # Document download endpoint (workspace/documents only)
        code, _ = _req(base, "POST", "/api/files/write", {"path": "documents/hello.txt", "content": "rayek doc"})
        assert code == 200
        code, ddata = _req(base, "GET", "/api/files/download?path=documents%2Fhello.txt")
        assert code == 200 and "rayek doc" in ddata
        code, _ = _req(base, "GET", "/api/files/download?path=welcome.py")
        assert code == 404
        code, _ = _req(base, "GET", "/api/files/download?path=..%2Fdata%2Fsettings.json")
        assert code in (400, 404)

        # PIN auth enforcement & clearing
        code, _ = _req(base, "PUT", "/api/settings", {"agent_pin": "9999"})
        assert code == 200
        code, _ = _req(base, "GET", "/api/settings")
        assert code == 401
        code, _ = _req(base, "GET", "/api/settings", headers={"X-Agent-Pin": "9999"})
        assert code == 200
        code, _ = _req(base, "PUT", "/api/settings", {"clear_pin": True}, headers={"X-Agent-Pin": "9999"})
        assert code == 200
        code, _ = _req(base, "GET", "/api/settings")
        assert code == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_create_document_formats():
    import zipfile as _zip
    from app import tools as tools_mod
    from app.documents import create_document_bytes

    arabic = "# تقرير\n\nده **نص عربي** للتجربة.\n\n| الاسم | العمر |\n|---|---|\n| أحمد | 30 |\n| سارة | 25 |"
    docx, warn = create_document_bytes("docx", "تقرير تجريبي", arabic)
    assert warn is None and docx[:2] == b"PK"
    with _zip.ZipFile(__import__("io").BytesIO(docx)) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "word/document.xml", "word/styles.xml"} <= names
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "نص عربي" in doc_xml and "<w:bidi" in doc_xml and "<w:tbl>" in doc_xml

    xlsx, _ = create_document_bytes("xlsx", "بيانات", "", '[["الاسم","العمر"],["أحمد",30]]')
    with _zip.ZipFile(__import__("io").BytesIO(xlsx)) as zf:
        assert zf.testzip() is None
        sheet = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "أحمد" in sheet and "<v>30</v>" in sheet and 'rightToLeft="1"' in sheet
    xlsx_csv, _ = create_document_bytes("xlsx", "csv", "name,age\nMona,41")
    assert xlsx_csv[:2] == b"PK"

    pdf, warn = create_document_bytes("pdf", "Report", "Hello Rayek\nSecond line")
    assert pdf.startswith(b"%PDF") and b"%%EOF" in pdf and warn is None
    pdf_ar, warn_ar = create_document_bytes("pdf", "تقرير", "نص عربي بس")
    assert pdf_ar.startswith(b"%PDF") and warn_ar and "docx" in warn_ar

    md, _ = create_document_bytes("md", "عنوان", "محتوى")
    assert "محتوى" in md.decode("utf-8")

    # Tool layer writes into workspace/documents with a download URL.
    with tempfile.TemporaryDirectory() as tmp:
        old = tools_mod.WORKSPACE_DIR
        tools_mod.WORKSPACE_DIR = Path(tmp)
        try:
            res = tools_mod._create_document_sync("docx", "تقرير", arabic)
        finally:
            tools_mod.WORKSPACE_DIR = old
        assert res["saved"] and res["path"].startswith("documents/")
        assert res["download_url"].startswith("/api/files/download?path=")
        assert (Path(tmp) / res["path"]).is_file()


def test_research_web_mocked():
    from app import tools as tools_mod

    orig_search, orig_fetch = tools_mod._duckduckgo_search_sync, tools_mod._fetch_url_sync
    tools_mod._duckduckgo_search_sync = lambda q, max_results=5: [
        {"title": f"مصدر {i}", "url": f"https://example.com/{i}", "snippet": f"نبذة {i}"}
        for i in range(1, 6)
    ]
    def fake_fetch(url, max_chars=4000):
        if url.endswith("/2"):
            raise RuntimeError("blocked")
        return f"محتوى {url}"
    tools_mod._fetch_url_sync = fake_fetch
    try:
        res = tools_mod._research_web_sync("سؤال تجريبي")
    finally:
        tools_mod._duckduckgo_search_sync, tools_mod._fetch_url_sync = orig_search, orig_fetch
    assert len(res["sources"]) == 3
    assert [s["n"] for s in res["sources"]] == [1, 2, 3]
    assert res["sources"][0]["excerpt"].startswith("محتوى")
    assert "fetch_error" in res["sources"][1]  # failure kept honest, snippet remains
    assert res["sources"][1]["snippet"]


def test_scheduled_agent_task_execution():
    from app.scheduler import ReminderScheduler, execution_prompt

    assert execution_prompt({"notes": "نفذ: اعمل كذا", "title": "x"}) == "اعمل كذا"
    assert execution_prompt({"notes": "تذكير عادي", "title": "x"}) is None

    class FakeAgent:
        def __init__(self):
            self.calls = []
        async def run(self, conv_id, text, source="web", use_tools=True, allow_scheduling=True):
            self.calls.append((conv_id, text, source, allow_scheduling))
            return {"ok": True, "message": {"content": "النتيجة جاهزة ✅"}}

    class FakeTelegram:
        def __init__(self):
            self.sent = []
        async def send_text(self, chat_id, text):
            self.sent.append((chat_id, text))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sm = SettingsManager(tmp_path / "settings.json")
        sm.update({"telegram_bot_token": "test-token", "telegram_default_chat_id": "123"})
        db = Database(tmp_path / "rayek.db")
        agent, tg = FakeAgent(), FakeTelegram()
        sched = ReminderScheduler(db, sm, tg, agent=agent)

        exec_task = db.add_task("ملخص الصبح", "نفذ: لخّص أخبار النهاردة", "2020-01-01T09:00")
        plain_task = db.add_task("اشرب مية", "", "2020-01-01T09:00")
        future_task = db.add_task("لسه بدري", "نفذ: حاجة", "2999-01-01T09:00")

        outcomes = asyncio.run(sched.run_due_once("2020-01-02T00:00"))
        assert outcomes == ["executed", "reminded"], outcomes
        assert len(agent.calls) == 1 and agent.calls[0][3] is False  # no re-scheduling loop
        notifs = db.list_notifications()
        assert any("خلصت مهمة مجدولة" in n["title"] and "النتيجة جاهزة" in n["body"] for n in notifs)
        assert any("تذكير" in n["title"] for n in notifs)
        assert len(tg.sent) == 2
        tasks = {t["id"]: t for t in db.list_tasks()}
        assert tasks[exec_task["id"]]["status"] == "done" and tasks[exec_task["id"]]["notified"] == 1
        assert tasks[future_task["id"]]["notified"] == 0
        # Second pass: nothing re-runs (no loops).
        assert asyncio.run(sched.run_due_once("2020-01-02T00:00")) == []
        assert len(agent.calls) == 1


def test_new_tool_schemas():
    with tempfile.TemporaryDirectory() as tmp:
        sm = SettingsManager(Path(tmp) / "settings.json")
        db = Database(Path(tmp) / "rayek.db")
        tools = ToolRegistry(db, sm)
        names = {s["function"]["name"] for s in tools.get_schemas()}
        assert {"create_document", "research_web", "schedule_agent_task", "browse_website", "submit_website_form"} <= names
        names_no_sched = {s["function"]["name"] for s in tools.get_schemas(include_scheduling=False)}
        assert "schedule_agent_task" not in names_no_sched
        # schedule_agent_task tool round-trip
        out = asyncio.run(tools.execute("schedule_agent_task", {
            "title": "تقرير", "prompt": "اعمل تقرير", "due_at": "2999-01-01T09:00",
        }))
        data = json.loads(out)
        assert data["scheduled"] and data["task"]["notes"].startswith("نفذ:")


def test_website_tools_and_ssrf():
    from app import website as web

    # SSRF guard: internal targets blocked before any fetch.
    for bad in ("http://localhost/admin", "http://127.0.0.1/", "http://10.0.0.5/",
                "http://192.168.1.1/", "http://[::1]/", "ftp://example.com/", "http://169.254.169.254/"):
        try:
            web.validate_public_url(bad)
            raise AssertionError(f"SSRF guard let through: {bad}")
        except ValueError:
            pass

    html = """<html><head><title>موقع تجريبي</title></head><body>
    <h1>أهلاً</h1><p>نص الصفحة</p><a href="/about">من نحن</a>
    <form action="/search" method="get"><input name="q" placeholder="ابحث"><input type="submit" value="بحث"></form>
    <form action="/login" method="post"><input name="username"><input type="password" name="password">
    <input type="hidden" name="csrf" value="tok123"></form>
    <form action="/order" method="post"><input name="item"><select name="qty"><option value="1">1</option></select></form>
    </body></html>"""
    parsed = web.parse_page(html, "https://example.com/")
    assert parsed["title"] == "موقع تجريبي" and "نص الصفحة" in parsed["text"]
    assert parsed["links"][0]["url"] == "https://example.com/about"
    assert len(parsed["forms"]) == 3
    assert parsed["forms"][0]["method"] == "GET"
    assert any(f["type"] == "password" for f in parsed["forms"][1]["fields"])

    # Mocked fetch: GET search auto-submits; POST needs confirmation; login
    # refuses chat credentials and demands env vars.
    calls = []
    orig_fetch = web.fetch_page
    def fake_fetch(url, method="GET", form_data=None, timeout=20):
        calls.append((url, method, dict(form_data or {})))
        if method == "GET" and url == "https://example.com/":
            return {"status": 200, "final_url": url, "content_type": "text/html", "body": html}
        return {"status": 200, "final_url": url, "content_type": "text/html",
                "body": "<html><head><title>نتيجة</title></head><body>تمام</body></html>"}
    web.fetch_page = fake_fetch
    try:
        res = web.submit_form_sync("https://example.com/", 0, {"q": "السويس"})
        assert res["submitted"] and calls[-1][1] == "GET" and calls[-1][2]["q"] == "السويس"

        res = web.submit_form_sync("https://example.com/", 2, {"item": "حاجة"})
        assert res["needs_confirmation"] and res["preview"]["method"] == "POST"
        res = web.submit_form_sync("https://example.com/", 2, {"item": "حاجة"}, confirmed=True)
        assert res["submitted"] and calls[-1][1] == "POST"

        import os
        os.environ.pop("RAYEK_SITE_USERNAME", None); os.environ.pop("RAYEK_SITE_PASSWORD", None)
        res = web.submit_form_sync("https://example.com/", 1, {"username": "x", "password": "from-chat"}, confirmed=True)
        assert res["needs_credentials"]
        assert all("from-chat" not in str(c) for c in calls)  # chat password never sent
    finally:
        web.fetch_page = orig_fetch


def test_tool_markup_stripped_and_attachment_followup():
    # Exact leak shape seen on Telegram 2026-12-23 (weak fallback model).
    leaked = (
        'I called the tool for tool call id "fc_13096749-9ccb-4fd6-aa4c-85a3a6de1034"'
        'it yielded: {"error": "الملف مش موجود."}'
        '<tool-use>{"tool_call":{"name":"read_file"}}</tool-use>'
        '<tool-use> {"tool_call": {"parameters": {"path":"ملف تجربة رايق.pdf"}}}</tool-use>'
    )
    assert clean_reply_text(leaked) == ""
    assert clean_reply_text("تمام يا درش <tool-use>{}</tool-use> خلصت") == "تمام يا درش  خلصت"

    history = [
        {"role": "user", "content": "لخّص الملف\n\n[ملف مرفق: ملف تجربة رايق.pdf | محفوظ: uploads/ab12-ملف تجربة رايق.pdf]\nQAHWA-SABAH"},
        {"role": "assistant", "content": "QAHWA-SABAH"},
    ]
    ctx = last_attachment_context(history)
    assert "QAHWA-SABAH" in ctx and "uploads/ab12-" in ctx

    # Follow-up run: attachment text is pinned before the user turn, a
    # markup-only reply is retried, and no fallback note leaks.
    class MarkupThenAnswerLLM:
        def __init__(self):
            self.calls = 0
            self.seen = []

        async def chat_completion(self, messages, tools=None, override=None):
            self.calls += 1
            self.seen.append(messages)
            if self.calls == 1:
                return {"choices": [{"message": {"role": "assistant", "content": leaked}}],
                        "_rayek_fallback": "الموديل x كان مضغوط، كمّلت بـ y."}
            return {"choices": [{"message": {"role": "assistant",
                                              "content": "الملف فيه الكلمة السرية QAHWA-SABAH يا درش."}}],
                    "_rayek_fallback": "الموديل x كان مضغوط، كمّلت بـ y."}

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        sm = SettingsManager(tmp_path / "settings.json")
        db = Database(tmp_path / "rayek.db")
        agent = RayekAgent(db, sm, MarkupThenAnswerLLM(), ToolRegistry(db, sm))
        db.ensure_conversation("tg_test", title="t", source="telegram")
        db.add_message("tg_test", "user", history[0]["content"])
        db.add_message("tg_test", "assistant", "QAHWA-SABAH")
        res = asyncio.run(agent.run("tg_test", "حلل الملف", source="telegram"))
        content = res["message"]["content"]
        assert "QAHWA-SABAH" in content
        assert "tool-use" not in content and "fc_" not in content
        assert "مضغوط" not in content  # fallback details hidden
        first_call = agent.llm.seen[0]
        assert any("آخر مرفق" in str(m.get("content")) and "QAHWA-SABAH" in str(m.get("content"))
                   for m in first_call if m["role"] == "system")


def test_read_file_resolves_upload_by_original_name():
    from app.tools import resolve_readable_file

    uploads = config.WORKSPACE_DIR / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    stored = uploads / "zz99-ملف تجربة رايق.pdf"
    sidecar = uploads / "zz99-ملف تجربة رايق.pdf.txt"
    stored.write_bytes(b"%PDF-fake")
    sidecar.write_text("QAHWA-SABAH", encoding="utf-8")
    try:
        assert resolve_readable_file("ملف تجربة رايق.pdf") == sidecar.resolve()
        assert resolve_readable_file("uploads/zz99-ملف تجربة رايق.pdf") == stored.resolve()
    finally:
        stored.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)


if __name__ == "__main__":
    test_settings_and_masking()
    test_workspace_sandbox()
    test_agent_tool_calling_loop()
    test_create_document_formats()
    test_research_web_mocked()
    test_scheduled_agent_task_execution()
    test_new_tool_schemas()
    test_website_tools_and_ssrf()
    test_tool_markup_stripped_and_attachment_followup()
    test_read_file_resolves_upload_by_original_name()
    test_api_endpoints_and_pin()
    print("ALL RAYEK TESTS PASSED")
