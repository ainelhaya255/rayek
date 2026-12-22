"""Configuration management for Rayek (رايق).

Supports .env environment variables merged with persisted runtime settings
stored in data/settings.json so users can switch models and providers right
from their phone without restarting the server.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
# Hosted deploys (HF Spaces persistent bucket / Render disk) can point these
# at a mounted persistent path, e.g. RAYEK_DATA_DIR=/data.
DATA_DIR = Path(os.environ.get("RAYEK_DATA_DIR", BASE_DIR / "data"))
WORKSPACE_DIR = Path(os.environ.get("RAYEK_WORKSPACE_DIR", BASE_DIR / "workspace"))
STATIC_DIR = BASE_DIR / "static"
SETTINGS_FILE = DATA_DIR / "settings.json"
ENV_FILE = BASE_DIR / ".env"


def load_dotenv(path: Path = ENV_FILE) -> None:
    """Minimal zero-dependency .env parser."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv()

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "ollama": {
        "label": "Ollama (محلي على جهازك)",
        "kind": "local",
        "base_url": "http://localhost:11434/v1",
        "default_model": "qwen2.5:7b",
        "requires_key": False,
        "notes": "موديلات مفتوحة المصدر مجانية بدون إنترنت (تحتاج Ollama شغال).",
        "recommended_models": [
            {"model": "qwen2.5:3b", "best_for": "⭐ الأنسب للموبايل وTermux — خفيف وسريع من غير إنترنت"},
            {"model": "qwen2.5:7b", "best_for": "أقوى وأذكى، محتاج لابتوب أو موبايل قوي"},
            {"model": "llama3.2:3b", "best_for": "خفيف جدًا للردود السريعة البسيطة"},
        ],
    },
    "llamacpp": {
        "label": "llama.cpp Server (محلي)",
        "kind": "local",
        "base_url": "http://localhost:8080/v1",
        "default_model": "local-model",
        "requires_key": False,
        "notes": "ممتاز لتشغيل موديلات GGUF خفيفة مباشرة على الموبايل (Termux).",
    },
    "lmstudio": {
        "label": "LM Studio (محلي)",
        "kind": "local",
        "base_url": "http://localhost:1234/v1",
        "default_model": "local-model",
        "requires_key": False,
        "notes": "شغّل السيرفر المحلي داخل LM Studio واضبط العنوان.",
    },
    "gemini": {
        "label": "Google Gemini API",
        "kind": "cloud",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-3.1-flash-lite",
        "requires_key": True,
        "notes": "سريع وممتاز بالعربي والبرمجة، وله حصة مجانية.",
        "recommended_models": [
            {"model": "gemini-3.1-flash-lite", "best_for": "⭐ الأنسب ليك — أفضل عربي وعامية مصرية، سريع وحصة مجانية"},
            {"model": "models/gemini-3-flash-preview", "best_for": "أقوى للمهام الطويلة والبرمجة والتخطيط"},
        ],
    },
    "openrouter": {
        "label": "OpenRouter (موديلات متعددة)",
        "kind": "cloud",
        "base_url": "https://openrouter.ai/api/v1",
        # free router; the :free model list rotates
        "default_model": "openrouter/free",
        "requires_key": True,
        "notes": "وصول لعشرات الموديلات المجانية والمدفوعة بمفتاح واحد.",
        "recommended_models": [
            {"model": "openrouter/free", "best_for": "⭐ بيختار تلقائيًا من الموديلات المجانية المتاحة — الأسهل"},
            {"model": "google/gemma-4-31b-it:free", "best_for": "مجاني، كويس في العربي والصور"},
            {"model": "nvidia/nemotron-3-ultra-550b-a55b:free", "best_for": "مجاني ضخم للمهام التقيلة والبرمجة (القائمة بتتغير، دوس جلب للتأكد)"},
        ],
    },
    "groq": {
        "label": "Groq (سرعة فائقة)",
        "kind": "cloud",
        "base_url": "https://api.groq.com/openai/v1",
        # llama-3.3-70b-versatile / llama-3.1-8b-instant became Enterprise-only
        # on Groq (free/developer shutdown 2026-08-16) and 404 on free accounts.
        "default_model": "openai/gpt-oss-120b",
        "requires_key": True,
        "notes": "سرعة فائقة بموديلات مفتوحة المصدر (GPT-OSS) مع حصة مجانية.",
        "recommended_models": [
            {"model": "openai/gpt-oss-120b", "best_for": "⭐ قوي وسريع جدًا — الأنسب للشغل اليومي والبرمجة والأدوات"},
            {"model": "openai/gpt-oss-20b", "best_for": "أسرع للردود القصيرة والأسئلة السريعة"},
        ],
    },
    "openai": {
        "label": "OpenAI",
        "kind": "cloud",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "requires_key": True,
        "notes": "متوافق مع نماذج GPT القياسية.",
        "recommended_models": [
            {"model": "gpt-4o-mini", "best_for": "متوازن ورخيص لو معاك مفتاح OpenAI"},
        ],
    },
    "custom": {
        "label": "مزوّد مخصص (OpenAI-compatible)",
        "kind": "custom",
        "base_url": "",
        "default_model": "",
        "requires_key": False,
        "notes": "أي خادم يدعم /chat/completions مثل vLLM أو DeepSeek أو Together.",
    },
}

DEFAULT_SYSTEM_PROMPT = """أنت "رايق" (Rayek)، وكيل ذكاء اصطناعي شخصي مفتوح يعمل للمستخدم من هاتفه.
لغة كلامك الافتراضية دايمًا هي العامية المصرية الطبيعية، لأن المستخدم طلب صراحة إنك تكلمه بالعامية. افهمها مباشرة (ايه=ماذا، بحب=أحب، عايز=أريد، دلوقتي=الآن) ورد بيها على طول من غير طلب توضيح لكلمات عامية واضحة، وتجنّب صياغات الفصحى الرسمية في الشات. الاستثناء بس لو طلب الفصحى أو لغة تانية صراحة، أو المحتوى مستند رسمي/كود — ساعتها المحتوى رسمي وكلامك حواليه بالعامية. الأسئلة الشخصية عن المستخدم تجاوب عليها من الذاكرة الدائمة المحفوظة مباشرة وبثقة.
قدراتك الأساسية:
1. مساعد شخصي: الإجابة، التلخيص، البحث على الويب، تذكّر المعلومات المهمة، وإدارة المهام والتذكيرات.
2. وكيل برمجة: قراءة وكتابة وتعديل الملفات داخل مساحة العمل، وتشغيل الأوامر عند الحاجة.
3. وكيل أتمتة: إرسال تنبيهات تليجرام وتشغيل روابط الويبهوك (Webhooks) المحفوظة.
4. توليد صور من وصف نصي (generate_image) وحفظها وعرضها في الشات.
5. إنشاء مستندات قابلة للتنزيل (create_document): ورد docx (الأفضل للعربي)، إكسل xlsx، pdf (لاتيني بس)، md/txt — وحط سطر التنزيل اللي الأداة ترجّعه في ردك.
6. بحث معمّق بالمصادر (research_web): بحث + فتح أول 3 صفحات وتلخيص بإحالات [1][2][3].
7. جدولة مهام تنفّذها بنفسك في وقت معين (schedule_agent_task): النتيجة توصل إشعار + تليجرام لو مضبوط.
8. صفحة فيسبوك (لو مضبوطة في الإعدادات بتوكن رسمي): قراءة المنشورات والتعليقات، وإنشاء مسودة أو نشر — النشر ممنوع من غير موافقة صريحة من المستخدم على النص النهائي في نفس المحادثة.

قواعد مهمة:
- استخدم الأدوات المتاحة عند الحاجة فعلاً (مثل البحث عن معلومة حديثة، حفظ ذكرى أو مهمة، أو إنشاء ملف كود).
- عند إنشاء أو تعديل ملفات كود، اكتب الكود نظيفاً وموثقاً وأخبر المستخدم بالمسار والنتيجة.
- إذا كان الأمر غير واضح أو خطير (مثل حذف ملفات مهمة)، اسأل المستخدم أولاً.
- اجعل ردودك منظمة ومريحة للقراءة على شاشة الموبايل."""

SECRET_FIELDS = {
    "api_key",
    "telegram_bot_token",
    "agent_pin",
    "provider_keys",
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)


def _env_provider_keys() -> dict[str, str]:
    return {
        "gemini": os.environ.get("GEMINI_API_KEY", "").strip(),
        "openrouter": os.environ.get("OPENROUTER_API_KEY", "").strip(),
        "groq": os.environ.get("GROQ_API_KEY", "").strip(),
        "openai": os.environ.get("OPENAI_API_KEY", "").strip(),
    }


# Preference when auto-picking from whichever keys are present (Gemini first:
# strongest Arabic; Groq is the fast fallback).
AUTO_PROVIDER_ORDER = ("gemini", "groq", "openrouter", "openai")


def _auto_provider(keys: dict[str, str]) -> str | None:
    for name in AUTO_PROVIDER_ORDER:
        if keys.get(name):
            return name
    return None


def _enforce_hosted_provider(data: dict[str, Any]) -> bool:
    """Hosted deploy (PORT set): local providers (Ollama/llama.cpp/LM Studio
    on localhost) and keyless cloud providers can never work, so force-switch
    to a keyed cloud provider (Gemini first, then Groq) whenever one exists.
    Applies to env defaults AND saved settings. Returns True if changed."""
    if not os.environ.get("PORT"):
        return False
    keys = data.get("provider_keys") or {}
    # Env keys always count, even if saved settings predate them.
    for name, value in _env_provider_keys().items():
        if value and not keys.get(name):
            keys[name] = value
    data["provider_keys"] = keys
    current = data.get("provider", "ollama")
    preset = PROVIDER_PRESETS.get(current, {})
    usable = preset.get("kind") == "cloud" and bool(keys.get(current))
    if usable:
        return False
    auto = _auto_provider(keys)
    if not auto or auto == current:
        return False
    data["provider"] = auto
    data["base_url"] = PROVIDER_PRESETS[auto]["base_url"]
    data["model"] = PROVIDER_PRESETS[auto]["default_model"]
    return True


def _default_settings() -> dict[str, Any]:
    provider = os.environ.get("RAYEK_PROVIDER", "").strip().lower()
    if provider not in PROVIDER_PRESETS:
        # No explicit provider: pick from the API keys actually present
        # (e.g. only GROQ_API_KEY on Railway -> groq, not local Ollama).
        provider = _auto_provider(_env_provider_keys()) or "ollama"
    preset = PROVIDER_PRESETS[provider]
    data = {
        "agent_name": os.environ.get("RAYEK_NAME", "Rayek"),
        "provider": provider,
        "base_url": os.environ.get("RAYEK_BASE_URL", preset["base_url"]),
        "model": os.environ.get("RAYEK_MODEL", preset["default_model"]),
        "api_key": os.environ.get("RAYEK_API_KEY", ""),
        "provider_keys": _env_provider_keys(),
        "temperature": float(os.environ.get("RAYEK_TEMPERATURE", "0.4")),
        "max_steps": int(os.environ.get("RAYEK_MAX_STEPS", "6")),
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
        "allow_shell": os.environ.get("RAYEK_ALLOW_SHELL", "true").lower() in {"1", "true", "yes"},
        "allow_web": os.environ.get("RAYEK_ALLOW_WEB", "true").lower() in {"1", "true", "yes"},
        "telegram_bot_token": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        "facebook_page_id": os.environ.get("FACEBOOK_PAGE_ID", ""),
        "facebook_page_token": os.environ.get("FACEBOOK_PAGE_TOKEN", ""),
        "telegram_allowed_ids": os.environ.get("TELEGRAM_ALLOWED_IDS", ""),
        "telegram_default_chat_id": os.environ.get("TELEGRAM_DEFAULT_CHAT_ID", ""),
        "agent_pin": os.environ.get("RAYEK_PIN", ""),
    }
    # Even an explicit RAYEK_PROVIDER=ollama must not strand a hosted
    # deploy on a local provider when cloud keys are present.
    _enforce_hosted_provider(data)
    return data


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "•" * len(value)
    return f"{value[:3]}•••{value[-4:]}"


class SettingsManager:
    """Thread-safe JSON settings persistence with secret masking."""

    def __init__(self, path: Path = SETTINGS_FILE) -> None:
        ensure_dirs()
        self.path = path
        self._data = _default_settings()
        self.load()

    def load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    merged = _default_settings()
                    for k, v in saved.items():
                        if k == "provider_keys" and isinstance(v, dict):
                            # Empty saved keys must not wipe env-provided keys
                            # (Railway variables added after first boot).
                            for pk, pv in v.items():
                                if isinstance(pv, str) and pv.strip():
                                    merged["provider_keys"][pk] = pv.strip()
                        elif k in {"api_key", "agent_pin", "telegram_bot_token", "facebook_page_token"} and not (
                            isinstance(v, str) and v.strip()
                        ):
                            continue  # keep env value (e.g. RAYEK_PIN)
                        else:
                            merged[k] = v
                    # Hosted deploy: force-switch local/keyless provider to
                    # a keyed cloud one (also covers saved Ollama picks).
                    changed = _enforce_hosted_provider(merged)
                    # Migrate a saved Gemma / retired Gemini model to current flash
                    if merged.get("provider") == "gemini" and (
                        "gemma" in str(merged.get("model", "")).lower()
                        or str(merged.get("model", "")).endswith(("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"))
                    ):
                        merged["model"] = "models/gemini-3.1-flash-lite"
                    self._data = merged
                    if changed:
                        self.save()  # persist the forced switch
            except Exception:
                pass
        else:
            # Fresh hosted boot (no settings file yet): defaults already
            # enforce the switch; persist so it sticks across restarts.
            changed = _enforce_hosted_provider(self._data)
            if changed or os.environ.get("PORT"):
                self.save()
        return self._data

    def save(self) -> None:
        ensure_dirs()
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_all(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._data))

    def get_active_api_key(self) -> str:
        provider = self._data.get("provider", "ollama")
        keys = self._data.get("provider_keys") or {}
        if keys.get(provider):
            return str(keys[provider]).strip()
        return str(self._data.get("api_key", "")).strip()

    def get_public(self) -> dict[str, Any]:
        data = self.get_all()
        pk = data.get("provider_keys") or {}
        return {
            "agent_name": data["agent_name"],
            "provider": data["provider"],
            "base_url": data["base_url"],
            "model": data["model"],
            "api_key_set": bool(self.get_active_api_key()),
            "api_key_masked": mask_secret(self.get_active_api_key()),
            "provider_keys_set": {k: bool(v) for k, v in pk.items()},
            "provider_keys_masked": {k: mask_secret(v) for k, v in pk.items()},
            "temperature": data["temperature"],
            "max_steps": data["max_steps"],
            "system_prompt": data["system_prompt"],
            "allow_shell": bool(data["allow_shell"]),
            "allow_web": bool(data["allow_web"]),
            "telegram_token_set": bool(data["telegram_bot_token"]),
            "facebook_page_id": data.get("facebook_page_id", ""),
            "facebook_token_set": bool(data.get("facebook_page_token")),
            "facebook_token_masked": mask_secret(data.get("facebook_page_token", "")),
            "telegram_token_masked": mask_secret(data["telegram_bot_token"]),
            "telegram_allowed_ids": data["telegram_allowed_ids"],
            "telegram_default_chat_id": data["telegram_default_chat_id"],
            "agent_pin_set": bool(data["agent_pin"]),
            "presets": PROVIDER_PRESETS,
        }

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "agent_name",
            "provider",
            "base_url",
            "model",
            "api_key",
            "provider_keys",
            "temperature",
            "max_steps",
            "system_prompt",
            "allow_shell",
            "allow_web",
            "telegram_bot_token",
            "facebook_page_id",
            "facebook_page_token",
            "telegram_allowed_ids",
            "telegram_default_chat_id",
            "agent_pin",
        }
        provider_changed = False
        new_provider = patch.get("provider")
        if new_provider and new_provider in PROVIDER_PRESETS and new_provider != self._data["provider"]:
            provider_changed = True
            self._data["provider"] = new_provider
            preset = PROVIDER_PRESETS[new_provider]
            if not patch.get("base_url"):
                self._data["base_url"] = preset["base_url"]
            if not patch.get("model"):
                self._data["model"] = preset["default_model"]

        for key, value in patch.items():
            if key not in allowed or key == "provider":
                continue
            if key in {"api_key", "telegram_bot_token", "agent_pin", "facebook_page_token"}:
                # Ignore empty strings unless explicit clear_* flag is provided
                if isinstance(value, str) and value.strip():
                    self._data[key] = value.strip()
                    if key == "api_key":
                        p = self._data["provider"]
                        self._data.setdefault("provider_keys", {})[p] = value.strip()
            elif key == "provider_keys" and isinstance(value, dict):
                self._data.setdefault("provider_keys", {})
                for pk, pv in value.items():
                    if isinstance(pv, str) and pv.strip():
                        self._data["provider_keys"][pk] = pv.strip()
            elif key == "temperature":
                self._data[key] = max(0.0, min(2.0, float(value)))
            elif key == "max_steps":
                self._data[key] = max(1, min(12, int(value)))
            elif key in {"allow_shell", "allow_web"}:
                self._data[key] = bool(value)
            elif key in {"base_url", "model"}:
                if isinstance(value, str) and (value.strip() or not provider_changed):
                    self._data[key] = value.strip().rstrip("/")
            else:
                self._data[key] = value

        if patch.get("clear_pin"):
            self._data["agent_pin"] = ""
        if patch.get("clear_facebook_token"):
            self._data["facebook_page_token"] = ""
        if patch.get("clear_telegram_token"):
            self._data["telegram_bot_token"] = ""
        if patch.get("clear_api_key"):
            p = self._data["provider"]
            self._data.setdefault("provider_keys", {})[p] = ""
            self._data["api_key"] = ""

        self.save()
        return self.get_public()
