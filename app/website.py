"""Website work for Rayek: fetch/read pages, extract links + forms, submit.

Stdlib only (urllib + html.parser). Safety rules:
- SSRF guard: only http/https, host must resolve to public IPs only
  (localhost / private / link-local / reserved are blocked, redirects too).
- GET forms (search etc.) may auto-submit; POST / state-changing submits
  need explicit user confirmation in chat (enforced in tools.py).
- Passwords never come from chat: login fields are filled only from the
  RAYEK_SITE_USERNAME / RAYEK_SITE_PASSWORD environment variables, and
  credential values are never returned or logged.
- Session cookies live in memory only (per process), so a login can be
  followed by browsing the same site until the server restarts.
Limits: no JavaScript execution — JS-heavy / CAPTCHA sites may return
little text and need real browser automation later.
"""

from __future__ import annotations

import http.cookiejar
import ipaddress
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

MAX_BYTES = 600_000
USER_AGENT = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/126.0 Mobile Safari/537.36 RayekAgent/1.0"

_cookie_jar = http.cookiejar.CookieJar()


def validate_public_url(url: str) -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("يُسمح فقط بروابط http أو https.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("الرابط ناقص اسم الموقع.")
    if host in {"localhost"} or host.endswith((".local", ".internal", ".lan", ".home")):
        raise ValueError("ممنوع الوصول لعناوين داخلية/محلية (حماية SSRF).")
    # Literal IP?
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError("ممنوع الوصول لعناوين IP داخلية/خاصة (حماية SSRF).")
        return url.strip()
    except ValueError as exc:
        if "SSRF" in str(exc):
            raise
    # Behind a configured proxy the proxy resolves the name (local DNS may
    # be fake-IP, e.g. 198.18.x) — literal/name blocks above still apply.
    if os.environ.get(f"{parsed.scheme}_proxy") or os.environ.get(f"{parsed.scheme.upper()}_PROXY"):
        return url.strip()
    # Hostname: every resolved address must be public.
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"مش قادر أوصل للموقع {host}: {exc}") from exc
    if not infos:
        raise ValueError(f"الموقع {host} ما اتحلّلش لعنوان.")
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if not ip.is_global:
            raise ValueError("الموقع بيتحلّل لعنوان داخلي/خاص — اتمنع (حماية SSRF).")
    return url.strip()


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_GuardedRedirect(), urllib.request.HTTPCookieProcessor(_cookie_jar)]
    proxies = {}
    for scheme in ("https", "http"):
        val = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if val:
            proxies[scheme] = val
    if proxies:
        handlers.append(urllib.request.ProxyHandler(proxies))
    return urllib.request.build_opener(*handlers)


def fetch_page(url: str, method: str = "GET", form_data: dict[str, str] | None = None,
               timeout: int = 20) -> dict[str, Any]:
    """Fetch a public page (SSRF-guarded). Returns status/final_url/html/text."""
    url = validate_public_url(url)
    data = None
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "ar,en;q=0.8"}
    if method.upper() == "POST":
        data = urllib.parse.urlencode(form_data or {}).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif form_data:
        qs = urllib.parse.urlencode(form_data)
        url = url + ("&" if "?" in url else "?") + qs
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with _opener().open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES)
            final_url = resp.geturl()
            status = resp.status
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_BYTES)
        final_url, status, ctype = exc.geturl(), exc.code, exc.headers.get("Content-Type", "") if exc.headers else ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError(f"الموقع ما ردّش في الوقت المناسب أو الاتصال فشل: {exc}") from exc
    validate_public_url(final_url)
    charset = "utf-8"
    m = re.search(r"charset=([\w\-]+)", ctype or "", re.I)
    if m:
        charset = m.group(1)
    body = raw.decode(charset, errors="replace")
    return {"status": status, "final_url": final_url, "content_type": ctype, "body": body}


class _PageParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self._in_title = False
        self._skip = 0
        self.text_parts: list[str] = []
        self.links: list[dict[str, str]] = []
        self._link_href: str | None = None
        self._link_text: list[str] = []
        self.forms: list[dict[str, Any]] = []
        self._form: dict[str, Any] | None = None
        self._select: dict[str, Any] | None = None
        self._textarea: dict[str, Any] | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a" and a.get("href"):
            self._link_href = urllib.parse.urljoin(self.base_url, a["href"])
            self._link_text = []
        elif tag == "form":
            self._form = {
                "action": urllib.parse.urljoin(self.base_url, a.get("action") or self.base_url),
                "method": (a.get("method") or "GET").upper(),
                "fields": [],
            }
            self.forms.append(self._form)
        elif tag == "input" and self._form is not None:
            ftype = (a.get("type") or "text").lower()
            if ftype in {"submit", "button", "image", "reset", "file"}:
                if a.get("name"):
                    self._form["fields"].append({"name": a["name"], "type": ftype, "value": a.get("value", "")})
            elif a.get("name"):
                field = {"name": a["name"], "type": ftype}
                if "required" in a:
                    field["required"] = True
                if ftype == "hidden":
                    field["value"] = a.get("value", "")
                elif a.get("placeholder"):
                    field["placeholder"] = a["placeholder"]
                self._form["fields"].append(field)
        elif tag == "select" and self._form is not None and a.get("name"):
            self._select = {"name": a["name"], "type": "select", "options": []}
            self._form["fields"].append(self._select)
        elif tag == "option" and self._select is not None:
            self._select["options"].append(a.get("value", ""))
        elif tag == "textarea" and self._form is not None and a.get("name"):
            self._textarea = {"name": a["name"], "type": "textarea"}
            self._form["fields"].append(self._textarea)
        if tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.text_parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._link_href:
            text = " ".join("".join(self._link_text).split())[:120]
            if self._link_href.startswith(("http://", "https://")):
                self.links.append({"text": text, "url": self._link_href})
            self._link_href = None
        elif tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip:
            return
        if self._link_href:
            self._link_text.append(data)
        if data.strip():
            self.text_parts.append(data.strip())


def parse_page(body: str, base_url: str, max_text: int = 5000) -> dict[str, Any]:
    parser = _PageParser(base_url)
    try:
        parser.feed(body or "")
    except Exception:
        pass
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in "\n".join(parser.text_parts).splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    seen: set[str] = set()
    links = []
    for link in parser.links:
        if link["url"] not in seen:
            seen.add(link["url"])
            links.append(link)
    forms = []
    for idx, form in enumerate(parser.forms[:10]):
        forms.append({"index": idx, **form, "fields": form["fields"][:30]})
    return {
        "title": " ".join(parser.title.split())[:200],
        "text": text[:max_text],
        "links": links[:60],
        "forms": forms,
    }


def browse_website_sync(url: str) -> dict[str, Any]:
    page = fetch_page(url)
    parsed = parse_page(page["body"], page["final_url"])
    return {
        "url": page["final_url"],
        "status": page["status"],
        **parsed,
        "instruction": (
            "دي صفحة حقيقية اتفتحت. عشان تتبع لينك نادِ browse_website برابطه، "
            "وعشان تبحث/تعبّي فورم استخدم submit_website_form برقم الفورم (index). "
            "لو النص قليل أو فاضي غالبًا الموقع محتاج JavaScript/تسجيل دخول/CAPTCHA — قول كده بصراحة."
        ),
    }


def _is_login_form(form: dict[str, Any]) -> bool:
    return any(f.get("type") == "password" for f in form.get("fields", []))


def submit_form_sync(
    url: str,
    form_index: int = 0,
    fields: dict[str, Any] | None = None,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Submit a form found on `url`. GET auto; POST/login need confirmation.

    Password/username values supplied by the model are ignored — credentials
    come only from RAYEK_SITE_USERNAME / RAYEK_SITE_PASSWORD env vars.
    """
    fields = {str(k): str(v) for k, v in (fields or {}).items()}
    page = fetch_page(url)
    parsed = parse_page(page["body"], page["final_url"])
    forms = parsed["forms"]
    if not forms:
        return {"error": "الصفحة دي ما فيهاش فورمات. جرّب browse_website وشوف اللينكات.", "url": page["final_url"]}
    if form_index < 0 or form_index >= len(forms):
        return {"error": f"رقم الفورم غلط — الصفحة فيها {len(forms)} فورم (0..{len(forms) - 1}).", "forms": forms}
    form = forms[form_index]
    method = str(form.get("method") or "GET").upper()
    login = _is_login_form(form)

    # Build submission data: hidden defaults + user fields (minus credentials).
    data: dict[str, str] = {}
    for f in form["fields"]:
        if f.get("type") == "hidden" and f.get("name"):
            data[f["name"]] = str(f.get("value", ""))
    credential_names = {
        f["name"] for f in form["fields"]
        if f.get("type") == "password"
        or re.search(r"user|email|login|phone|mobile", str(f.get("name", "")), re.I)
    }
    for key, value in fields.items():
        if key in credential_names and login:
            continue  # never accept credentials from chat/model
        data[key] = value

    if login:
        username = os.environ.get("RAYEK_SITE_USERNAME", "").strip()
        password = os.environ.get("RAYEK_SITE_PASSWORD", "")
        if not username or not password:
            return {
                "needs_credentials": True,
                "error": (
                    "الفورم ده تسجيل دخول. كلمات السر ما بتتبعتش في الشات أبدًا — "
                    "حط RAYEK_SITE_USERNAME و RAYEK_SITE_PASSWORD في متغيرات بيئة السيرفر (Railway Variables) الأول."
                ),
                "form": {"action": form["action"], "method": method},
            }
        for f in form["fields"]:
            name = str(f.get("name", ""))
            if f.get("type") == "password":
                data[name] = password
            elif re.search(r"user|email|login|phone|mobile", name, re.I):
                data[name] = username

    if (method == "POST" or login) and not confirmed:
        preview_fields = {
            k: ("••••••" if k in credential_names else v[:80]) for k, v in data.items()
        }
        return {
            "needs_confirmation": True,
            "preview": {
                "action": form["action"],
                "method": method,
                "is_login": login,
                "fields": preview_fields,
            },
            "instruction": (
                "اعرض الملخص ده على المستخدم واطلب موافقة صريحة في الشات قبل الإرسال "
                "(ده إجراء بيغيّر حالة: إرسال/تسجيل دخول/شراء/حذف). بعد الموافقة نادِ الأداة تاني بـ confirmed=true."
            ),
        }

    result = fetch_page(form["action"], method=method, form_data=data)
    parsed_result = parse_page(result["body"], result["final_url"])
    return {
        "submitted": True,
        "method": method,
        "status": result["status"],
        "url": result["final_url"],
        **parsed_result,
    }
