"""Unified OpenAI-compatible LLM client for Rayek.

Works with BOTH:
- Local open-source engines: Ollama, llama.cpp server, LM Studio, vLLM
- Cloud APIs: Gemini (OpenAI endpoint), OpenRouter, Groq, OpenAI, Custom

Uses Python stdlib urllib so zero heavy SDKs are needed (ideal for Android Termux).
"""

from __future__ import annotations

import asyncio
import http.client
import time
import json
import os
import urllib.error
import urllib.request
from typing import Any

from .config import PROVIDER_PRESETS, SettingsManager


class ProviderError(RuntimeError):
    """Actionable error raised when an LLM provider request fails."""


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "RayekAgent/1.0",
    }
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    # Explicit proxy from env (systemd services / Termux may not inherit shell env)
    proxies = {}
    for scheme in ("https", "http"):
        val = os.environ.get(f"{scheme}_proxy") or os.environ.get(f"{scheme.upper()}_PROXY")
        if val:
            proxies[scheme] = val
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies)) if proxies else urllib.request.build_opener()
    attempts = 3 if method == "GET" else 1
    last_exc = None
    for attempt in range(attempts):
        try:
            return _do_request(opener, req, timeout)
        except ProviderError as exc:
            last_exc = exc
            if attempt + 1 >= attempts or "HTTP " in str(exc):
                raise
    raise last_exc  # pragma: no cover


def _do_request(opener, req, timeout):
    url = req.full_url
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise ProviderError(f"HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"تعذّر الاتصال بالمزوّد ({url}): {exc.reason}") from exc
    except (TimeoutError, http.client.IncompleteRead, ConnectionError, OSError) as exc:
        raise ProviderError(f"انقطع الاتصال بالمزوّد ({url}): {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProviderError("استجابة غير صالحة (ليست JSON) من المزوّد.") from exc


def _build_headers(provider: str, api_key: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif provider == "ollama":
        headers["Authorization"] = "Bearer ollama"
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/rayek-agent"
        headers["X-Title"] = "Rayek Personal Agent"
    return headers


def _chat_completion_sync(
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.4,
    timeout: int = 90,
) -> dict[str, Any]:
    if not base_url:
        raise ProviderError("لم يتم تحديد رابط السيرفر (Base URL) في الإعدادات.")
    if not model:
        raise ProviderError("لم يتم تحديد اسم الموديل في الإعدادات.")

    preset = PROVIDER_PRESETS.get(provider, {})
    if preset.get("requires_key") and not api_key:
        raise ProviderError(
            f"المزوّد '{preset.get('label', provider)}' يحتاج مفتاح API. أضفه من تبويب الإعدادات أو بدّل إلى Ollama المحلي."
        )

    url = base_url.rstrip("/") + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = _build_headers(provider, api_key)
    try:
        return _http_json(url, method="POST", payload=payload, headers=headers, timeout=timeout)
    except ProviderError as exc:
        # Some local/free models reject native tool calling schemas; fall back cleanly.
        msg = str(exc).lower()
        if tools and ("tool" in msg or "function" in msg or "http 400" in msg or "http 422" in msg):
            payload.pop("tools", None)
            payload.pop("tool_choice", None)
            return _http_json(url, method="POST", payload=payload, headers=headers, timeout=timeout)
        raise


def _list_models_sync(provider: str, base_url: str, api_key: str) -> list[str]:
    if not base_url:
        return []
    # Ollama native /api/tags gives clean installed local models list
    if provider == "ollama":
        root = base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        try:
            data = _http_json(f"{root}/api/tags", method="GET", timeout=8)
            models = [m["name"] for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
            if models:
                return models
        except ProviderError:
            pass

    headers = _build_headers(provider, api_key)
    try:
        data = _http_json(base_url.rstrip("/") + "/models", method="GET", headers=headers, timeout=12)
        items = data.get("data", []) if isinstance(data, dict) else []
        return [str(m["id"]) for m in items if isinstance(m, dict) and m.get("id")][:80]
    except ProviderError:
        return []


# Preferred chat models when the configured one disappears (e.g. Groq retired
# llama-3.3-70b-versatile from free accounts -> 404 model_not_found).
_FALLBACK_MODEL_PREFERENCE = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.6-27b",
    "qwen/qwen3-32b",
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    # Gemini /models ids come prefixed ("models/gemini-2.5-flash"); matching
    # below is prefix-insensitive. Stable flash first; Gemma is excluded
    # (free-tier Gemma endpoints 503 under demand, e.g. gemma-4-26b-a4b-it).
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-flash-latest",
]
# allam: Arabic chat model but writes tool calls as text markup — never a
# fallback for this tool-using agent.
_NON_CHAT_MARKERS = ("whisper", "tts", "orpheus", "guard", "embed", "compound", "prompt-guard", "safeguard", "rerank", "vision-only", "gemma", "image", "audio", "live", "veo", "imagen", "aqa", "allam")


def _is_model_not_found(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "model_not_found" in msg or ("http 404" in msg and "model" in msg) or "does not exist or you do not have access" in msg or "no longer available" in msg


def _is_transient(exc: Exception) -> bool:
    """503/429/high-demand: worth one retry, then a model/provider switch."""
    msg = str(exc).lower()
    return any(s in msg for s in ("http 503", "http 429", "http 500", "http 502", "high demand", "unavailable", "overloaded", "resource_exhausted", "rate limit", "rate_limit"))


def pick_fallback_model(available: list[str], current: str = "") -> str:
    """First suitable chat model from the provider's live /models list.

    Prefix-insensitive: Gemini lists "models/gemini-2.5-flash" while presets
    say "gemini-2.5-flash" — exact matching used to miss flash entirely and
    fall through to the first listed model (a Gemma that 503s)."""
    ids = [m for m in available if m and m != current]
    for pref in _FALLBACK_MODEL_PREFERENCE:
        for m in ids:
            if m == pref or m.endswith("/" + pref):
                return m
    for m in ids:
        if not any(marker in m.lower() for marker in _NON_CHAT_MARKERS):
            return m
    return ""


class LLMClient:
    """Async facade over SettingsManager + OpenAI-compatible HTTP calls."""

    def __init__(self, settings: SettingsManager) -> None:
        self.settings = settings

    async def chat_completion(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = self.settings.get_all()
        provider = (override or {}).get("provider", cfg["provider"])
        base_url = (override or {}).get("base_url", cfg["base_url"])
        model = (override or {}).get("model", cfg["model"])
        temperature = (override or {}).get("temperature", cfg["temperature"])
        api_key = (override or {}).get("api_key") or self.settings.get_active_api_key()

        async def _call(prov, url, mdl, key):
            return await asyncio.to_thread(
                _chat_completion_sync, prov, url, mdl, key, messages, tools, temperature
            )

        try:
            return await _call(provider, base_url, model, api_key)
        except ProviderError as exc:
            if not (_is_model_not_found(exc) or _is_transient(exc)):
                raise
            last_exc = exc
            # 503/high-demand is often momentary: retry the same model once.
            if _is_transient(exc):
                await asyncio.sleep(2)
                try:
                    return await _call(provider, base_url, model, api_key)
                except ProviderError as exc2:
                    last_exc = exc2
                    if not (_is_model_not_found(exc2) or _is_transient(exc2)):
                        raise
            # Switch to the next preferred model this account actually has
            # (flash before anything else; Gemma excluded). Persist the
            # switch only when the configured model is gone for good — a
            # transient 429/503 must not permanently demote the agent to
            # whatever weak fallback answered once.
            model_gone = _is_model_not_found(last_exc)
            available = await asyncio.to_thread(_list_models_sync, provider, base_url, api_key)
            tried = {model}
            for _ in range(2):
                fallback = pick_fallback_model([m for m in available if m not in tried], current=model)
                if not fallback:
                    break
                tried.add(fallback)
                try:
                    resp = await _call(provider, base_url, fallback, api_key)
                    if provider == cfg["provider"] and model_gone:
                        self.settings.update({"model": fallback})
                    resp["_rayek_fallback"] = f"الموديل {model} كان مضغوط/غير متاح، كمّلت تلقائيًا بـ {fallback}."
                    return resp
                except ProviderError as exc3:
                    last_exc = exc3
                    if not (_is_model_not_found(exc3) or _is_transient(exc3)):
                        raise
            # Last resort: the other saved cloud key (Groq <-> Gemini).
            if not (override or {}).get("provider"):
                keys = cfg.get("provider_keys") or {}
                for other in ("groq", "gemini", "openrouter"):
                    if other == provider or not (keys.get(other) or "").strip():
                        continue
                    preset = PROVIDER_PRESETS[other]
                    try:
                        resp = await _call(other, preset["base_url"], preset["default_model"], keys[other].strip())
                        resp["_rayek_fallback"] = (
                            f"{provider} مضغوط دلوقتي، كمّلت تلقائيًا بـ {other} "
                            f"({preset['default_model']}) من مفتاحك المحفوظ."
                        )
                        return resp
                    except ProviderError as exc4:
                        last_exc = exc4
            raise last_exc

    async def list_models(
        self,
        provider: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> list[str]:
        cfg = self.settings.get_all()
        p = provider or cfg["provider"]
        u = base_url or cfg["base_url"]
        k = api_key if api_key else (cfg.get("provider_keys", {}).get(p) or (cfg.get("api_key", "") if p == cfg["provider"] else ""))
        return await asyncio.to_thread(_list_models_sync, p, u, k)

    async def test_connection(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = self.settings.get_all()
        ov = override or {}
        provider = ov.get("provider") or cfg["provider"]
        model = ov.get("model") or cfg["model"]
        base_url = (ov.get("base_url") or cfg["base_url"] or "").rstrip("/")
        api_key = (ov.get("api_key") or "").strip() or cfg.get("provider_keys", {}).get(provider) or (cfg.get("api_key", "") if provider == cfg["provider"] else "")
        preset = PROVIDER_PRESETS.get(provider, {})
        if preset.get("requires_key") and not api_key:
            return {"ok": False, "provider": provider, "model": model, "base_url": base_url,
                    "error": f"المزوّد '{preset.get('label', provider)}' يحتاج مفتاح API. حطه في خانة المفتاح ودوس اختبار الاتصال."}
        # Fast validation via /models (validates key + reachability without a full completion)
        try:
            data = await asyncio.to_thread(
                _http_json, base_url + "/models", "GET", None, _build_headers(provider, api_key), 20
            )
            items = data.get("data", []) if isinstance(data, dict) else []
            ids = [str(m["id"]) for m in items if isinstance(m, dict) and m.get("id")]
            if ids and (model not in ids or "gemma" in model.lower()):
                # Key works but the chosen model isn't on this account (Groq
                # llama-3.3-70b-versatile is Enterprise-only now) or is a Gemma
                # endpoint that 503s under demand — switch to preferred flash.
                fallback = pick_fallback_model(ids, current=model)
                if fallback:
                    if provider == cfg["provider"]:
                        self.settings.update({"model": fallback})
                    return {"ok": True, "provider": provider, "model": fallback, "base_url": base_url,
                            "reply": f"الموديل {model} مش متاح على حسابك، بدّلت تلقائيًا إلى {fallback}"}
                return {"ok": False, "provider": provider, "model": model, "base_url": base_url,
                        "error": f"الموديل {model} مش متاح على حسابك. المتاح: {', '.join(ids[:8])}"}
            return {"ok": True, "provider": provider, "model": model, "base_url": base_url,
                    "reply": f"{len(items)} موديل متاح"}
        except ProviderError as exc:
            # Some local servers lack /models; fall back to a tiny completion for ollama/custom
            if provider not in ("ollama", "custom", "llamacpp", "lmstudio"):
                return {"ok": False, "provider": provider, "model": model, "base_url": base_url, "error": str(exc)}
        try:
            res = await self.chat_completion(
                messages=[{"role": "user", "content": "Reply with OK only."}],
                tools=None,
                override={"provider": provider, "base_url": base_url, "model": model, "api_key": api_key},
            )
            choice = (res.get("choices") or [{}])[0]
            text = ((choice.get("message") or {}).get("content") or "").strip()
            return {"ok": True, "provider": provider, "model": model, "base_url": base_url, "reply": text[:120]}
        except ProviderError as exc:
            return {"ok": False, "provider": provider, "model": model, "base_url": base_url, "error": str(exc)}
