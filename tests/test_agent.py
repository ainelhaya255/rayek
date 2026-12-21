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
from app.agent import RayekAgent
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
        assert len(db.list_memories()) == 1


def test_api_endpoints_and_pin():
    port = 18089
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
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
        assert code == 200 and len(tools_data["tools"]) >= 12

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


if __name__ == "__main__":
    test_settings_and_masking()
    test_workspace_sandbox()
    test_agent_tool_calling_loop()
    test_api_endpoints_and_pin()
    print("ALL RAYEK TESTS PASSED")
