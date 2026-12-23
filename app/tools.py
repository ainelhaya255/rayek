"""Real tool registry for Rayek: Personal Assistant + Coding + Automation."""

from __future__ import annotations

import ast
import asyncio
import html
import json
import operator
import os
import random
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import WORKSPACE_DIR, SettingsManager, ensure_dirs
from .documents import create_document_bytes, has_arabic, safe_filename
from .website import browse_website_sync, submit_form_sync, validate_public_url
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


def resolve_readable_file(rel_path: str) -> Path:
    """resolve_workspace_path + upload lookup by original filename.

    Uploads are stored as uploads/<hex>-<original name>; models often ask
    read_file for the original (e.g. Arabic) name alone. Match that name
    against stored uploads, preferring the extracted .txt sidecar for
    binary documents so the model gets readable text.
    """
    target = resolve_workspace_path(rel_path)
    if target.is_file():
        return target
    wanted = Path((rel_path or "").strip()).name
    if not wanted:
        return target
    uploads = WORKSPACE_DIR.resolve() / "uploads"
    if not uploads.is_dir():
        return target
    matches = [
        p for p in uploads.iterdir()
        if p.is_file() and (p.name == wanted or p.name.endswith("-" + wanted))
    ]
    if not matches:
        # Also try the sidecar name directly (…pdf.txt requested loosely).
        matches = [p for p in uploads.iterdir() if p.is_file() and p.name.endswith("-" + wanted + ".txt")]
    if not matches:
        return target
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    newest = matches[0]
    sidecar = newest.with_name(newest.name + ".txt")
    if sidecar.is_file() and newest.suffix.lower() not in {".txt", ".md", ".csv", ".json"}:
        return sidecar
    return newest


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
    url = validate_public_url(url)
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


def _proxy_opener() -> urllib.request.OpenerDirector:
    proxies = {}
    for scheme in ("https", "http"):
        val = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if val:
            proxies[scheme] = val
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies)) if proxies else urllib.request.build_opener()


def _gemini_image_sync(prompt: str, api_key: str) -> tuple[bytes, str]:
    """Image generation via the user's saved Gemini key (never logged)."""
    import base64

    last_err: Exception | None = None
    for model in ("gemini-2.5-flash-image", "gemini-3.1-flash-lite-image", "gemini-3.1-flash-image"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE"]},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with _proxy_opener().open(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            last_err = ValueError(f"Gemini image HTTP {exc.code}: {body}")
            continue
        for cand in data.get("candidates", []):
            for part in (cand.get("content") or {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data") or {}
                if inline.get("data"):
                    return base64.b64decode(inline["data"]), str(inline.get("mimeType") or "image/png")
        last_err = ValueError(f"Gemini ({model}) ما رجّعش صورة.")
    raise last_err or ValueError("Gemini image failed.")


def _pollinations_image_sync(prompt: str, width: int, height: int, seed: int) -> tuple[bytes, str]:
    """Free Pollinations route. The referrer param + Referer header are
    required — without them the service answers HTTP 402."""
    url = (
        "https://image.pollinations.ai/prompt/"
        + urllib.parse.quote(prompt)
        + f"?width={width}&height={height}&seed={seed}&nologo=true&model=flux&referrer=rayek"
    )
    last_exc: Exception | None = None
    for attempt_model in ("flux", "turbo", "flux"):
        attempt_url = url.replace("model=flux", f"model={attempt_model}")
        req = urllib.request.Request(
            attempt_url,
            headers={"User-Agent": "RayekAgent/1.0", "Referer": "https://github.com/ainelhaya255/rayek"},
        )
        try:
            with _proxy_opener().open(req, timeout=120) as resp:
                data = resp.read(12_000_000)
                ctype = (resp.headers.get("Content-Type") or "image/jpeg").lower()
            if len(data) >= 2000 and ctype.startswith("image/"):
                return data, ctype
            last_exc = ValueError("Pollinations returned no valid image.")
        except Exception as exc:  # transient proxy truncation (IncompleteRead) etc.
            last_exc = exc
    raise last_exc or ValueError("Pollinations failed.")


def _generate_image_sync(prompt: str, width: int = 1024, height: int = 1024, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate an image: Gemini (user's saved key) first, free Pollinations
    fallback. Saved to workspace/images/ and served via /api/images/<name>."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("وصف الصورة فارغ.")
    width = max(256, min(1536, int(width or 1024)))
    height = max(256, min(1536, int(height or 1024)))
    seed = random.randint(1, 999_999)
    cfg = cfg or {}
    gemini_key = str(
        (cfg.get("provider_keys") or {}).get("gemini")
        or (cfg.get("api_key") if cfg.get("provider") == "gemini" else "")
        or os.environ.get("GEMINI_API_KEY", "")
    ).strip()
    errors: list[str] = []
    data: bytes | None = None
    ctype = ""
    source = ""
    if gemini_key:
        try:
            data, ctype = _gemini_image_sync(prompt, gemini_key)
            source = "gemini"
        except Exception as exc:  # fall through to the free route
            errors.append(str(exc)[:300])
    if not data:
        try:
            data, ctype = _pollinations_image_sync(prompt, width, height, seed)
            source = "pollinations"
        except urllib.error.HTTPError as exc:
            errors.append(f"Pollinations HTTP {exc.code}")
        except Exception as exc:
            errors.append(str(exc)[:300])
    if not data or len(data) < 2000 or not (
        ctype.startswith("image/") or data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")
    ):
        raise ValueError("خدمة الصور ما رجّعتش صورة صالحة دلوقتي (" + "؛ ".join(errors) + ")، جرّب تاني بعد شوية.")
    ext = "png" if "png" in ctype or data[:8].startswith(b"\x89PNG") else "jpg"
    ensure_dirs()
    out_dir = WORKSPACE_DIR / "images"
    out_dir.mkdir(parents=True, exist_ok=True)
    token = "".join(random.choices("0123456789abcdef", k=16))
    name = f"rayek-{datetime.now():%Y%m%d-%H%M%S}-{token}.{ext}"
    (out_dir / name).write_bytes(data)
    rel = f"images/{name}"
    return {
        "saved": True,
        "path": rel,
        "bytes": len(data),
        "source": source,
        "url": f"/api/images/{name}",
        "markdown": f"![صورة من رايق](/api/images/{name})",
        "instruction": "انسخ سطر markdown زي ما هو في ردك عشان الصورة تظهر في الشات.",
    }


def _facebook_graph_sync(cfg: dict[str, Any], path: str, params: dict[str, Any] | None = None, method: str = "GET") -> dict[str, Any]:
    """Official Graph API only (Page Access Token entered by the user in
    settings). No cookies, no login scraping — ever."""
    page_id = str(cfg.get("facebook_page_id") or "").strip()
    token = str(cfg.get("facebook_page_token") or "").strip()
    if not page_id or not token:
        raise ValueError("فيسبوك مش مضبوط: حط Page ID و Page Access Token في الإعدادات الأول (الشرح في README).")
    url = "https://graph.facebook.com/v21.0/" + path.lstrip("/")
    data = None
    if method == "GET":
        qs = urllib.parse.urlencode({**(params or {}), "access_token": token})
        url = f"{url}?{qs}"
    else:
        data = urllib.parse.urlencode({**(params or {}), "access_token": token}).encode()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "RayekAgent/1.0"}, method=method)
    proxies = {}
    for scheme in ("https", "http"):
        val = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if val:
            proxies[scheme] = val
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies)) if proxies else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise ValueError(f"Graph API HTTP {exc.code}: {body}") from exc


def _research_web_sync(query: str, max_sources: int = 3) -> dict[str, Any]:
    """Search + fetch the top pages so the model can answer with citations."""
    results = _duckduckgo_search_sync(query, max_results=max(5, max_sources))
    sources: list[dict[str, Any]] = []
    for item in results[:max_sources]:
        excerpt, error = "", None
        try:
            excerpt = _fetch_url_sync(item["url"], max_chars=3000)
        except Exception as exc:  # keep snippet, note the failure honestly
            error = str(exc)[:200]
        sources.append({
            "n": len(sources) + 1,
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("snippet", ""),
            "excerpt": excerpt,
            **({"fetch_error": error} if error else {}),
        })
    return {
        "query": query,
        "sources": sources,
        "instruction": (
            "لخّص الإجابة من المصادر دي بس، وحط مرجع [1] [2] [3] بعد كل معلومة، "
            "وفي الآخر اكتب قائمة المصادر بالعناوين والروابط. لو المصادر ما جاوبتش قول كده بصراحة."
        ),
    }


def _create_document_sync(fmt: str, title: str, content: str, rows_json: str = "") -> dict[str, Any]:
    fmt = (fmt or "docx").strip().lower().lstrip(".")
    if fmt in {"word"}:
        fmt = "docx"
    if fmt in {"excel", "xls"}:
        fmt = "xlsx"
    if fmt == "markdown":
        fmt = "md"
    if fmt == "pdf" and has_arabic((title or "") + (content or "")):
        # Still produce the file (graceful note inside) but warn the model.
        pass
    data, warning = create_document_bytes(fmt, title, content, rows_json)
    ensure_dirs()
    out_dir = WORKSPACE_DIR / "documents"
    out_dir.mkdir(parents=True, exist_ok=True)
    token = "".join(random.choices("0123456789abcdef", k=8))
    stem = safe_filename(title or "document", fmt).rsplit(".", 1)[0]
    name = f"{stem}-{datetime.now():%Y%m%d-%H%M%S}-{token}.{fmt}"
    (out_dir / name).write_bytes(data)
    rel = f"documents/{name}"
    download_url = "/api/files/download?path=" + urllib.parse.quote(rel)
    result: dict[str, Any] = {
        "saved": True,
        "path": rel,
        "filename": name,
        "format": fmt,
        "bytes": len(data),
        "download_url": download_url,
        "markdown": f"[⬇️ تنزيل {name}]({download_url})",
        "instruction": "انسخ سطر markdown زي ما هو في ردك عشان زرار التنزيل يظهر في الشات.",
    }
    if warning:
        result["warning"] = warning
        result["instruction"] += " ونبّه المستخدم للتحذير واعرض عليه نسخة docx للعربي."
    return result



class ToolRegistry:
    """Executes tools and exports OpenAI-compatible function schemas."""

    def __init__(self, db: Database, settings: SettingsManager) -> None:
        self.db = db
        self.settings = settings

    def get_schemas(self, include_scheduling: bool = True) -> list[dict[str, Any]]:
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
                "facebook_list_posts",
                "قراءة أحدث منشورات صفحة فيسبوك المضبوطة في الإعدادات (Graph API الرسمي).",
                {"limit": {"type": "integer", "description": "عدد المنشورات (افتراضي 5)"}},
            ),
            _fn(
                "facebook_read_comments",
                "قراءة تعليقات منشور على صفحة فيسبوك برقمه (post_id).",
                {"post_id": {"type": "string", "description": "رقم المنشور"}, "limit": {"type": "integer"}},
                ["post_id"],
            ),
            _fn(
                "facebook_create_post",
                "إنشاء منشور على صفحة فيسبوك. الافتراضي مسودة غير منشورة. النشر الفعلي (publish=true) ممنوع إلا لو المستخدم وافق صراحة على النص النهائي في نفس المحادثة وconfirmed=true.",
                {
                    "message": {"type": "string", "description": "نص المنشور النهائي"},
                    "link": {"type": "string", "description": "رابط اختياري"},
                    "publish": {"type": "boolean", "description": "true للنشر الفعلي، false/فارغ لمسودة"},
                    "confirmed": {"type": "boolean", "description": "true فقط بعد موافقة المستخدم الصريحة على النص"},
                },
                ["message"],
            ),
            _fn(
                "send_telegram_note",
                "إرسال رسالة أو تنبيه فوري إلى حساب المستخدم على تليجرام (إذا كان مضبوطاً).",
                {"text": {"type": "string", "description": "نص الرسالة"}},
                ["text"],
            ),
            _fn(
                "create_document",
                "إنشاء مستند قابل للتنزيل (docx ورد / xlsx إكسل / pdf / md / txt) وحفظه في workspace/documents. للعربي اختار docx دايمًا (PDF البسيط ما بيدعمش عربي). للإكسل ابعت rows_json مصفوفة صفوف أو content بصيغة CSV. في docx تقدر تستخدم عناوين # وجداول markdown.",
                {
                    "format": {"type": "string", "enum": ["docx", "xlsx", "pdf", "md", "txt"]},
                    "title": {"type": "string", "description": "عنوان المستند واسم الملف"},
                    "content": {"type": "string", "description": "نص المستند الكامل (أو CSV للإكسل)"},
                    "rows_json": {"type": "string", "description": "للإكسل بس: JSON مصفوفة صفوف مثل [[\"الاسم\",\"العمر\"],[\"أحمد\",30]]"},
                },
                ["format", "title", "content"],
            ),
        ]
        if include_scheduling:
            schemas.append(
                _fn(
                    "schedule_agent_task",
                    "جدولة مهمة تنفّذها انت بنفسك في وقت معين (مش مجرد تذكير): لما ييجي الموعد هتتنفذ التعليمات وتوصل النتيجة إشعار + تليجرام لو مضبوط. استخدمها لما المستخدم يقول اعمل كذا بكرة/الساعة كذا.",
                    {
                        "title": {"type": "string", "description": "عنوان قصير للمهمة"},
                        "prompt": {"type": "string", "description": "التعليمات الكاملة اللي هتنفذها وقتها"},
                        "due_at": {"type": "string", "description": "الموعد بصيغة ISO مثل 2026-12-23T09:00"},
                    },
                    ["title", "prompt", "due_at"],
                )
            )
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
                        "generate_image",
                        "توليد صورة من وصف نصي وحفظها في workspace/images وعرضها في الشات. استخدمها لما المستخدم يطلب صورة/رسمة.",
                        {
                            "prompt": {"type": "string", "description": "وصف مفصل للصورة، يفضّل بالإنجليزية لجودة أحسن"},
                            "width": {"type": "integer", "description": "العرض بالبكسل (افتراضي 1024)"},
                            "height": {"type": "integer", "description": "الارتفاع بالبكسل (افتراضي 1024)"},
                        },
                        ["prompt"],
                    ),
                    _fn(
                        "fetch_webpage",
                        "قراءة النص من رابط ويب عام (HTTP/HTTPS).",
                        {"url": {"type": "string", "description": "الرابط الكامل"}},
                        ["url"],
                    ),
                    _fn(
                        "research_web",
                        "بحث معمّق: بيدوّر على الويب ويفتح أول 3 صفحات ويرجع محتواها بالمصادر عشان تلخّص بإحالات [1][2][3]. استخدمها للأسئلة اللي محتاجة معلومة حديثة موثقة، بدل web_search لوحدها.",
                        {"query": {"type": "string", "description": "سؤال أو عبارة البحث"}},
                        ["query"],
                    ),
                    _fn(
                        "browse_website",
                        "فتح موقع/صفحة حقيقية وقراءتها: العنوان، النص، اللينكات، والفورمات (حقولها وطريقتها). استخدمها لما المستخدم يديلك موقع يشتغل عليه، واتبع اللينكات بنفس الأداة. مواقع JavaScript/CAPTCHA ممكن ما تطلعش محتوى كامل.",
                        {"url": {"type": "string", "description": "رابط الصفحة الكامل https://..."}},
                        ["url"],
                    ),
                    _fn(
                        "submit_website_form",
                        "تعبئة وإرسال فورم من صفحة (بحث داخل الموقع، إرسال بيانات...). فورمات GET (بحث) بتتبعت على طول. أي POST أو تسجيل دخول أو شراء/إرسال/حذف لازم موافقة صريحة من المستخدم في الشات الأول: نادِ من غير confirmed هترجع معاينة، اعرضها، وبعد موافقته نادِ بـ confirmed=true. كلمات السر ما بتتبعتش في الشات أبدًا (من متغيرات البيئة بس).",
                        {
                            "url": {"type": "string", "description": "رابط الصفحة اللي فيها الفورم"},
                            "form_index": {"type": "integer", "description": "رقم الفورم من browse_website (افتراضي 0)"},
                            "fields_json": {"type": "string", "description": "JSON بالحقول، مثال: {\"q\": \"السويس\"}"},
                            "confirmed": {"type": "boolean", "description": "true بس بعد موافقة المستخدم الصريحة على المعاينة"},
                        },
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
                target = resolve_readable_file(str(arguments.get("path", "")))
                if not target.is_file():
                    return json.dumps(
                        {"error": "الملف غير موجود. لو قصدك ملف مرفق في المحادثة، نصه موجود في سياق المحادثة نفسه — جاوب منه مباشرة."},
                        ensure_ascii=False,
                    )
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

            if name == "generate_image":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "الوصول للويب معطّل من الإعدادات."}, ensure_ascii=False)
                res = await asyncio.to_thread(
                    _generate_image_sync,
                    str(arguments.get("prompt", "")),
                    int(arguments.get("width", 1024) or 1024),
                    int(arguments.get("height", 1024) or 1024),
                    cfg,
                )
                return json.dumps(res, ensure_ascii=False)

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

            if name == "facebook_list_posts":
                page_id = str(cfg.get("facebook_page_id") or "").strip()
                n = max(1, min(25, int(arguments.get("limit", 5) or 5)))
                res = await asyncio.to_thread(_facebook_graph_sync, cfg, f"{page_id}/posts",
                                              {"fields": "id,message,created_time,permalink_url", "limit": n})
                return json.dumps({"posts": res.get("data", [])}, ensure_ascii=False)

            if name == "facebook_read_comments":
                post_id = str(arguments.get("post_id", "")).strip()
                n = max(1, min(50, int(arguments.get("limit", 20) or 20)))
                res = await asyncio.to_thread(_facebook_graph_sync, cfg, f"{post_id}/comments",
                                              {"fields": "id,message,from,created_time", "limit": n})
                return json.dumps({"comments": res.get("data", [])}, ensure_ascii=False)

            if name == "facebook_create_post":
                message = str(arguments.get("message", "")).strip()
                if not message:
                    return json.dumps({"error": "نص المنشور فارغ."}, ensure_ascii=False)
                publish = bool(arguments.get("publish"))
                if publish and not bool(arguments.get("confirmed")):
                    return json.dumps({
                        "needs_confirmation": True,
                        "draft_preview": message,
                        "instruction": "اعرض النص على المستخدم واطلب موافقة صريحة، وبعدها نادِ الأداة تاني بـ publish=true و confirmed=true.",
                    }, ensure_ascii=False)
                page_id = str(cfg.get("facebook_page_id") or "").strip()
                params: dict[str, Any] = {"message": message, "published": "true" if publish else "false"}
                if str(arguments.get("link", "")).strip():
                    params["link"] = str(arguments["link"]).strip()
                res = await asyncio.to_thread(_facebook_graph_sync, cfg, f"{page_id}/feed", params, "POST")
                return json.dumps({"created": True, "published": publish, "id": res.get("id")}, ensure_ascii=False)

            if name == "send_telegram_note":
                token = cfg.get("telegram_bot_token", "")
                chat_id = cfg.get("telegram_default_chat_id", "")
                if not chat_id and cfg.get("telegram_allowed_ids"):
                    chat_id = cfg["telegram_allowed_ids"].split(",")[0].strip()
                await asyncio.to_thread(send_telegram_message_sync, token, chat_id, str(arguments.get("text", "")))
                return json.dumps({"sent": True}, ensure_ascii=False)

            if name == "create_document":
                res = await asyncio.to_thread(
                    _create_document_sync,
                    str(arguments.get("format", "docx")),
                    str(arguments.get("title", "")),
                    str(arguments.get("content", "")),
                    str(arguments.get("rows_json", "") or ""),
                )
                return json.dumps(res, ensure_ascii=False)

            if name == "research_web":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "البحث على الويب معطّل من الإعدادات."}, ensure_ascii=False)
                q = str(arguments.get("query", "")).strip()
                if not q:
                    return json.dumps({"error": "عبارة البحث فارغة."}, ensure_ascii=False)
                res = await asyncio.to_thread(_research_web_sync, q)
                return json.dumps(res, ensure_ascii=False)

            if name == "schedule_agent_task":
                title = str(arguments.get("title", "")).strip()
                prompt = str(arguments.get("prompt", "")).strip()
                due_at = str(arguments.get("due_at", "")).strip()
                if not title or not prompt or not due_at:
                    return json.dumps({"error": "لازم عنوان وتعليمات وموعد (due_at)."}, ensure_ascii=False)
                try:
                    datetime.fromisoformat(due_at)
                except ValueError:
                    return json.dumps({"error": "due_at لازم بصيغة ISO مثل 2026-12-23T09:00"}, ensure_ascii=False)
                item = self.db.add_task(title, f"نفذ: {prompt}", due_at)
                return json.dumps(
                    {"scheduled": True, "task": item,
                     "note": "هتنفذ لوحدها في الموعد والنتيجة هتوصل إشعار + تليجرام لو مضبوط."},
                    ensure_ascii=False,
                )

            if name == "browse_website":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "الوصول للويب معطّل من الإعدادات."}, ensure_ascii=False)
                res = await asyncio.to_thread(browse_website_sync, str(arguments.get("url", "")))
                return json.dumps(res, ensure_ascii=False)

            if name == "submit_website_form":
                if not cfg.get("allow_web", True):
                    return json.dumps({"error": "الوصول للويب معطّل من الإعدادات."}, ensure_ascii=False)
                raw_fields = arguments.get("fields_json", "{}")
                try:
                    fields = json.loads(raw_fields) if isinstance(raw_fields, str) and raw_fields.strip() else (raw_fields if isinstance(raw_fields, dict) else {})
                except json.JSONDecodeError:
                    return json.dumps({"error": "fields_json لازم JSON سليم مثل {\"q\": \"بحث\"}"}, ensure_ascii=False)
                res = await asyncio.to_thread(
                    submit_form_sync,
                    str(arguments.get("url", "")),
                    int(arguments.get("form_index", 0) or 0),
                    fields,
                    bool(arguments.get("confirmed")),
                )
                return json.dumps(res, ensure_ascii=False)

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
