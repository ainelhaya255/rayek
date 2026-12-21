"""Real tool registry for Rayek: Personal Assistant + Coding + Automation."""

from __future__ import annotations

import ast
import asyncio
import html
import json
import operator
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import WORKSPACE_DIR, SettingsManager, ensure_dirs
from .db import Database

SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def resolve_workspace_path(rel_path: str) -> Path:
    """Resolve a user/agent path strictly inside WORKSPACE_DIR to prevent traversal."""
    ensure_dirs()
    base = WORKSPACE_DIR.resolve()
    cleaned = (rel_path or ".").strip().lstrip("/")
    target = (base / cleaned).resolve()
    if target != base and base not in target.parents:
        raise ValueError("المسار خارج مساحة العمل المسموح بها (workspace/).")
    return target


def _safe_eval_math(expr: str) -> str:
    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in SAFE_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError("الأس كبير جداً.")
            return float(SAFE_OPS[type(node.op)](left, right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in SAFE_OPS:
            return float(SAFE_OPS[type(node.op)](_eval(node.operand)))
        raise ValueError("تعبير رياضي غير مدعوم.")

    tree = ast.parse(expr.strip(), mode="eval")
    val = _eval(tree.body)
    if val.is_integer():
        return str(int(val))
    return f"{val:.8g}"


def _strip_html(raw: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _duckduckgo_search_sync(query: str, max_results: int = 5) -> list[dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36",
            "Accept-Language": "ar,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read().decode("utf-8", errors="replace")

    results: list[dict[str, str]] = []
    blocks = re.findall(
        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>(?:.*?<a[^>]*class="result__snippet"[^>]*>(.*?)</a>)?',
        page,
        flags=re.S | re.I,
    )
    for href, title_html, snippet_html in blocks[:max_results]:
        real_url = html.unescape(href)
        if "uddg=" in real_url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(real_url).query)
            if qs.get("uddg"):
                real_url = qs["uddg"][0]
        results.append(
            {
                "title": _strip_html(title_html).strip(),
                "url": real_url,
                "snippet": _strip_html(snippet_html or "").strip(),
            }
        )
    return results


def _fetch_url_sync(url: str, max_chars: int = 4000) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("يُسمح فقط بروابط http أو https.")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 RayekAgent/1.0"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read(250_000).decode("utf-8", errors="replace")
        ctype = resp.headers.get("Content-Type", "")
    if "html" in ctype.lower():
        text = _strip_html(raw)
    else:
        text = raw.strip()
    return text[:max_chars]


def _run_shell_sync(command: str, timeout: int = 20) -> dict[str, Any]:
    ensure_dirs()
    proc = subprocess.run(
        command,
        shell=True,
        cwd=str(WORKSPACE_DIR),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return {
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "")[:6000],
        "stderr": (proc.stderr or "")[:3000],
    }


def _http_webhook_sync(url: str, method: str, payload: dict[str, Any] | None, headers: dict[str, str] | None) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("رابط الويبهوك يجب أن يبدأ بـ http:// أو https://")
    m = method.upper() if method.upper() in {"GET", "POST", "PUT"} else "POST"
    req_headers = {"Content-Type": "application/json", "User-Agent": "RayekAgent/1.0"}
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if m in {"POST", "PUT"} else None
    req = urllib.request.Request(url, data=data, headers=req_headers, method=m)
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read(16_000).decode("utf-8", errors="replace")
        return {"status": resp.status, "body": body[:2000]}


def send_telegram_message_sync(bot_token: str, chat_id: str, text: str) -> dict[str, Any]:
    if not bot_token or not chat_id:
        raise ValueError("التليجرام غير مُعدّ (ينقص التوكن أو معرف المحادثة chat_id).")
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = json.dumps({"chat_id": chat_id, "text": text[:4000]}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


class ToolRegistry:
    """Executes tools and exports OpenAI-compatible function schemas."""

    def __init__(self, db: Database, settings: SettingsManager) -> None:
        self.db = db
        self.settings = settings

    def get_schemas(self) -> list[dict[str, Any]]:
        cfg = self.settings.get_all()
        schemas: list[dict[str, Any]] = [
            _fn("get_current_time", "يعيد التاريخ والوقت الحاليين على السيرفر.", {}),
            _fn(
                "calculate",
                "حساب عملية رياضية بدقة (جمع، طرح، ضرب، قسمة، أس).",
                {"expression": {"type": "string", "description": "مثال: (125 * 4) / 5"}},
                ["expression"],
            ),
            _fn(
                "save_memory",
                "حفظ معلومة مهمة عن المستخدم أو تفضيلاته في الذاكرة الدائمة.",
                {
                    "content": {"type": "string", "description": "المعلومة المراد تذكّرها"},
                    "category": {"type": "string", "description": "تصنيف مثل: personal, work, code, pref"},
                },
                ["content"],
            ),
            _fn(
                "search_memory",
                "البحث في الذاكرة الدائمة عن معلومات سابقة تخص المستخدم.",
                {"query": {"type": "string", "description": "كلمة بحث أو فارغ لعرض الكل"}},
            ),
            _fn(
                "add_task",
                "إضافة مهمة أو تذكير للمستخدم.",
                {
                    "title": {"type": "string", "description": "عنوان المهمة"},
                    "notes": {"type": "string", "description": "تفاصيل اختيارية"},
                    "due_at": {"type": "string", "description": "موعد اختياري بصيغة ISO مثل 2026-12-22T09:00"},
                },
                ["title"],
            ),
            _fn(
                "list_tasks",
                "عرض قائمة مهام المستخدم الحالية.",
                {"status": {"type": "string", "enum": ["open", "done", "all"]}},
            ),
            _fn(
                "complete_task",
                "تحديد مهمة كمكتملة باستخدام رقمها (id).",
                {"task_id": {"type": "integer", "description": "رقم المهمة"}},
                ["task_id"],
            ),
            _fn(
                "list_files",
                "عرض الملفات والمجلدات داخل مساحة العمل workspace/.",
                {"path": {"type": "string", "description": "مسار نسبي اختياري مثل src"}},
            ),
            _fn(
                "read_file",
                "قراءة محتوى ملف داخل مساحة العمل workspace/.",
                {"path": {"type": "string", "description": "مسار الملف النسبي داخل workspace/"}},
                ["path"],
            ),
            _fn(
                "write_file",
                "إنشاء أو تعديل ملف داخل مساحة العمل workspace/.",
                {
                    "path": {"type": "string", "description": "مسار الملف النسبي مثل hello.py"},
                    "content": {"type": "string", "description": "المحتوى الكامل للملف"},
                },
                ["path", "content"],
            ),
            _fn(
                "trigger_webhook",
                "تشغيل أتمتة/ويبهوك محفوظ باسمه أو رقمه (مثل n8n أو Make أو Zapier).",
                {
                    "name_or_id": {"type": "string", "description": "اسم أو رقم الويبهوك المحفوظ"},
                    "payload_json": {"type": "string", "description": "بيانات JSON اختيارية تُرسل مع الطلب"},
                },
                ["name_or_id"],
            ),
            _fn(
                "send_telegram_note",
                "إرسال رسالة أو تنبيه فوري إلى حساب المستخدم على تليجرام (إذا كان مضبوطاً).",
                {"text": {"type": "string", "description": "نص الرسالة"}},
                ["text"],
            ),
        ]
        if cfg.get("allow_web", True):
            schemas.extend(
                [
                    _fn(
                        "web_search",
                        "البحث على الإنترنت عبر DuckDuckGo للحصول على معلومات حديثة.",
                        {
                            "query": {"type": "string", "description": "عبارة البحث"},
                            "max_results": {"type": "integer", "description": "عدد النتائج (1-8)"},
                        },
                        ["query"],
                    ),
                    _fn(
                        "fetch_webpage",
                        "قراءة النص من رابط ويب عام (HTTP/HTTPS).",
                        {"url": {"type": "string", "description": "الرابط الكامل"}},
                        ["url"],
                    ),
                ]
            )
        if cfg.get("allow_shell", True):
            schemas.append(
                _fn(
                    "run_command",
                    "تشغيل أمر سطر أوامر (Shell) داخل مجلد workspace/ لبرمجة أو اختبار المشاريع.",
                    {"command": {"type": "string", "description": "الأمر المراد تنفيذه"}},
                    ["command"],
                )
            )
        return schemas

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        cfg = self.settings.get_all()
        try:
            if name == "get_current_time":
                return json.dumps({"local_time": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False)

            if name == "calculate":
                return json.dumps({"result": _safe_eval_math(str(arguments.get("expression", "")))}, ensure_ascii=False)

            if name == "save_memory":
                item = self.db.add_memory(str(arguments.get("content", "")), str(arguments.get("category", "general")))
                return json.dumps({"saved": True, "memory": item}, ensure_ascii=False)

            if name == "search_memory":
                items = self.db.list_memories(str(arguments.get("query", "")), limit=20)
                return json.dumps({"memories": items}, ensure_ascii=False)

            if name == "add_task":
                item = self.db.add_task(
                    str(arguments.get("title", "")),
                    str(arguments.get("notes", "")),
                    arguments.get("due_at"),
                )
                return json.dumps({"created": True, "task": item}, ensure_ascii=False)

            if name == "list_tasks":
                st = arguments.get("status")
                items = self.db.list_tasks(None if st in {None, "all"} else str(st))
                return json.dumps({"tasks": items}, ensure_ascii=False)

            if name == "complete_task":
                ok = self.db.set_task_status(int(arguments["task_id"]), "done")
                return json.dumps({"completed": ok, "task_id": int(arguments["task_id"])}, ensure_ascii=False)

            if name == "list_files":
                target = resolve_workspace_path(str(arguments.get("path", ".")))
                if not target.exists():
                    return json.dumps({"error": "المسار غير موجود."}, ensure_ascii=False)
                entries = []
                for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:100]:
                    rel = str(p.relative_to(WORKSPACE_DIR.resolve()))
                    entries.append({"name": p.name, "path": rel, "type": "dir" if p.is_dir() else "file", "size": p.stat().st_size if p.is_file() else 0})
                return json.dumps({"files": entries}, ensure_ascii=False)

            if name == "read_file":
                target = resolve_workspace_path(str(arguments.get("path", "")))
                if not target.is_file():
                    return json.dumps({"error": "الملف غير موجود."}, ensure_ascii=False)
                content = target.read_text(encoding="utf-8", errors="replace")
                return json.dumps({"path": str(target.relative_to(WORKSPACE_DIR.resolve())), "content": content[:12_000]}, ensure_ascii=False)

            if name == "write_file":
                target = resolve_workspace_path(str(arguments.get("path", "")))
                if target == WORKSPACE_DIR.resolve():
                    return json.dumps({"error": "حدد اسم ملف صالح."}, ensure_ascii=False)
                target.parent.mkdir(parents=True, exist_ok=True)
                content = str(arguments.get("content", ""))
                target.write_text(content, encoding="utf-8")
                return json.dumps({"written": True, "path": str(target.relative_to(WORKSPACE_DIR.resolve())), "bytes": len(content.encode("utf-8"))}, ensure_ascii=False)

            if name == "run_command":
                if not cfg.get("allow_shell", True):
                    return json.dumps({"error": "تشغيل الأوامر معطّل من الإعدادات."}, ensure_ascii=False)
                cmd = str(arguments.get("command", "")).strip()
                if not cmd:
                    return json.dumps({"error": "الأمر فارغ."}, ensure_ascii=False)
                res = await asyncio.to_thread(_run_shell_sync, cmd)
                return json.dumps(res, ensure_ascii=False)

            if name == "web_search":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "البحث على الويب معطّل من الإعدادات."}, ensure_ascii=False)
                q = str(arguments.get("query", "")).strip()
                n = max(1, min(8, int(arguments.get("max_results", 5))))
                res = await asyncio.to_thread(_duckduckgo_search_sync, q, n)
                return json.dumps({"results": res}, ensure_ascii=False)

            if name == "fetch_webpage":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "الوصول للويب معطّل من الإعدادات."}, ensure_ascii=False)
                text = await asyncio.to_thread(_fetch_url_sync, str(arguments.get("url", "")))
                return json.dumps({"content": text}, ensure_ascii=False)

            if name == "trigger_webhook":
                wh = self.db.get_webhook_by_name_or_id(str(arguments.get("name_or_id", "")))
                if not wh:
                    return json.dumps({"error": "الويبهوك غير موجود. أضفه من تبويب الأتمتة أولاً."}, ensure_ascii=False)
                raw_payload = arguments.get("payload_json", "{}")
                payload = json.loads(raw_payload) if isinstance(raw_payload, str) and raw_payload.strip() else (raw_payload if isinstance(raw_payload, dict) else {})
                res = await asyncio.to_thread(_http_webhook_sync, wh["url"], wh["method"], payload, wh.get("headers"))
                self.db.add_notification("تشغيل أتمتة", f"تم تشغيل {wh['name']} (HTTP {res['status']})", source="webhook")
                return json.dumps({"triggered": True, "webhook": wh["name"], "response": res}, ensure_ascii=False)

            if name == "send_telegram_note":
                token = cfg.get("telegram_bot_token", "")
                chat_id = cfg.get("telegram_default_chat_id", "")
                if not chat_id and cfg.get("telegram_allowed_ids"):
                    chat_id = cfg["telegram_allowed_ids"].split(",")[0].strip()
                await asyncio.to_thread(send_telegram_message_sync, token, chat_id, str(arguments.get("text", "")))
                return json.dumps({"sent": True}, ensure_ascii=False)

            return json.dumps({"error": f"أداة غير معروفة: {name}"}, ensure_ascii=False)
        except subprocess.TimeoutExpired:
            return json.dumps({"error": "انتهت مهلة تنفيذ الأمر."}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }
