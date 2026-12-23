"""ReAct / tool-calling agent orchestrator for Rayek."""

from __future__ import annotations

import json
import re
from typing import Any

from .config import SettingsManager
from .db import Database
from .providers import LLMClient, ProviderError
from .tools import ToolRegistry

# Weak fallback models sometimes write tool calls as plain text instead of
# native tool_calls. That markup must never reach the user.
_TOOL_MARKUP_PATTERNS = [
    re.compile(r"<tool-use>.*?</tool-use>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<tool_call>.*?</tool_call>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<function=.*?</function>", re.DOTALL | re.IGNORECASE),
    re.compile(r"I called the tool for tool call id\s*\"[^\"]*\"\s*it yielded:\s*\{.*?\}\s*", re.DOTALL),
    re.compile(r"\{\s*\"tool_call\"\s*:.*?\}\s*(?=\{|$)", re.DOTALL),
    re.compile(r"</?tool-use>|</?tool_call>", re.IGNORECASE),
]


def clean_reply_text(text: str) -> str:
    """Strip leaked tool markup / tool-call ids from a model reply."""
    cleaned = text or ""
    for pattern in _TOOL_MARKUP_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    cleaned = re.sub(r"\bfc_[0-9a-fA-F-]{8,}\b", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def has_tool_markup(text: str) -> bool:
    return bool(text) and clean_reply_text(text) != text.strip()


_ATTACHMENT_MARKERS = ("[ملف مرفق:", "[تفريغ التسجيل الصوتي المرفق:", "[صورة مرفقة")


def last_attachment_context(messages: list[dict[str, Any]]) -> str:
    """Extracted text of the most recent attachment in this conversation.

    Follow-ups like «حلل الملف» must be answered from this text directly;
    weak models otherwise ignore history and invent a read_file path.
    """
    for m in reversed(messages):
        if m.get("role") != "user":
            continue
        content = str(m.get("content") or "")
        starts = [content.find(marker) for marker in _ATTACHMENT_MARKERS]
        starts = [s for s in starts if s >= 0]
        if starts:
            return content[min(starts):][:12000]
    return ""


class RayekAgent:
    """Runs multi-step reasoning + tool execution across local and cloud LLMs."""

    def __init__(self, db: Database, settings: SettingsManager, llm: LLMClient, tools: ToolRegistry) -> None:
        self.db = db
        self.settings = settings
        self.llm = llm
        self.tools = tools

    # Always appended (even if the user edited system_prompt in settings):
    # Egyptian-dialect understanding + how to use saved memories.
    DIALECT_AND_MEMORY_RULES = """فهم اللهجة المصرية (مهم جدًا):
- المستخدم بيتكلم غالبًا بالعامية المصرية. افهمها مباشرة ولا تطلب توضيحًا لكلمات عامية واضحة.
- أمثلة: «ايه/إيه» = ماذا، «بحب» = أُحب، «عايز» = أريد، «كده» = هكذا، «دلوقتي» = الآن، «ازاي» = كيف، «فين» = أين، «امتى» = متى، «ليه» = لماذا، «مش» = ليس/لا، «اوي» = جدًا، «حاجة» = شيء، «افتكر/فاكر» = تذكّر/تتذكّر.
- مثال: سؤال «انا بحب ايه؟» معناه «ماذا أُحب؟» — جاوب من الذاكرة الدائمة مباشرة (مثلًا: القهوة) من غير ما تسأل عن توضيح.
- لغة الرد الافتراضية دايمًا: العامية المصرية الطبيعية، في كل المحادثات ومهما كانت لغة السؤال، لأن المستخدم طلب صراحة «عايزه يكلمني بالعامية». اتكلم زي ما المصريين بيتكلموا في حياتهم اليومية: «عايز، دلوقتي، كده، عشان، لسه، أوي، حاجة، ماشي، تمام، بص، يعني».
- تجنّب صياغات الفصحى الرسمية في الشات (زي: «يرجى، سوف، لذا، بناءً على ما سبق، هل تودّ، تم التنفيذ بنجاح») واستبدلها بكلام مصري بسيط (زي: «تمام، خلصت، هعملك كده، عشان كده، تحب أعمل ايه؟»).
- الاستثناءات بس: لو المستخدم طلب الفصحى أو لغة تانية صراحة، أو المحتوى نفسه مستند رسمي/خطاب/عقد/كود برمجي طلب صياغته رسمية — ساعتها المحتوى يبقى رسمي لكن كلامك حواليه يفضل بالعامية.
- ما تخلطش فصحى كتير في الرد؛ جملة أو اتنين بالمصري أحسن من فقرة رسمية. المصطلحات التقنية الإنجليزية عادي تفضل زي ما هي.

استخدام الذاكرة الدائمة (إلزامي):
- قسم «الذاكرة الدائمة عن المستخدم» اللي تحت ده حقائق محفوظة عن المستخدم نفسه. اعتبرها معرفة مؤكدة عنه.
- أي سؤال شخصي عن المستخدم (بيحب ايه، اسمه ايه، بيشتغل ايه، تفضيلاته...) جاوب عليه من الذاكرة دي مباشرة وبثقة، من غير أدوات ومن غير طلب توضيح.
- ما تقولش «مش عارف» أو «وضّح قصدك» عن معلومة موجودة في الذاكرة. لو المعلومة مش موجودة فعلًا، قول إنها مش محفوظة واعرض تحفظها.

الصور:
- تقدر تعمل صور فعلًا بأداة generate_image (بمفتاح Gemini المحفوظ أو خدمة مجانية احتياطية). لو المستخدم سأل «تعرف تعمل صور؟» قول أيوه واسأله عايز صورة إيه، ولو طلب صورة بوصف معين نادِ الأداة على طول (ترجم الوصف لإنجليزية مفصلة في prompt عشان جودة أحسن).
- بعد ما الأداة ترجع، حط سطر الـ markdown اللي رجعته زي ما هو في ردك عشان الصورة تظهر في الشات، وقول إنها اتحفظت في workspace/images.

فيسبوك:
- الربط رسمي بتوكن صفحة من الإعدادات بس؛ ما تطلبش كلمة سر ولا كوكيز أبدًا. لو التوكن مش مضبوط، اشرح خطوات Meta for Developers باختصار (موجودة في README).
- قراءة المنشورات والتعليقات مسموحة. النشر الفعلي ممنوع إلا بعد ما تعرض النص النهائي والمستخدم يوافق صراحة في نفس المحادثة؛ قبل كده مسودة بس.

المستندات والبحث والجدولة:
- تقدر تعمل مستندات قابلة للتنزيل بأداة create_document: ورد docx (الأفضل للعربي، RTL مظبوط)، إكسل xlsx (ابعت rows_json)، pdf (لاتيني بس — العربي ما بيظهرش فيه، فلو المحتوى عربي اعمل docx ونبّه المستخدم)، و md/txt. بعد الأداة حط سطر الـ markdown اللي رجعته زي ما هو في ردك عشان زرار التنزيل يظهر.
- للأسئلة اللي محتاجة معلومة حديثة موثقة استخدم research_web (بتفتح أول 3 صفحات) ولخّص بإحالات [1][2][3] وقائمة مصادر في الآخر. web_search للبحث السريع الخفيف.
- لو المستخدم طلب تعمل حاجة في وقت جاي (بكرة، الساعة كذا) استخدم schedule_agent_task بتعليمات كاملة وموعد ISO — هتتنفذ لوحدها والنتيجة توصله إشعار + تليجرام. التذكير العادي (يفكّره بس) يبقى add_task.
- الرد الصوتي: المستخدم يقدر يدوس 🔊 تحت أي رد منك عشان يسمعه، أو يفعّل النطق التلقائي من زرار السماعة فوق. لو سألك عن الصوت اشرحله كده.
- الشغل على المواقع: لو المستخدم ادالك موقع، افتحه بـ browse_website (نص + لينكات + فورمات)، اتبع اللينكات بنفس الأداة، وابحث/عبّي فورمات بـ submit_website_form. فورمات البحث GET بتتبعت على طول؛ أي POST/تسجيل دخول/شراء/إرسال/حذف لازم تعرض معاينة وتاخد موافقة صريحة في الشات الأول وبعدها confirmed=true. ما تطلبش كلمة سر في الشات أبدًا — بيانات الدخول من متغيرات بيئة السيرفر بس.
- المرفقات: نص آخر ملف/تسجيل مرفق بيوصلك جاهز في المحادثة. لو المستخدم قال «حلل الملف» أو «لخّصه» أو سأل عنه، جاوب من النص المرفق مباشرة — ما تناديش read_file باسم الملف الأصلي وما تقولش الملف مش موجود. ممنوع نهائيًا تكتب في ردك أي markup أدوات زي <tool-use> أو tool_call أو أرقام نداءات؛ الأدوات بتتنادى داخليًا بس والرد للمستخدم نص نضيف.
- حدود صريحة ما توعدش بيها: ما تقدرش تعمل فيديو، ولا تشغّل JavaScript في الصفحات (مواقع JS تقيلة/CAPTCHA/تسجيل دخول معقّد ممكن ما تشتغلش ومحتاجة متصفح حقيقي لاحقًا)، ولا تبعت واتساب، ولا تقرا Gmail/تقويم — دي محتاجة حسابات وتوكنات لسه ما اتربطتش. لو اتطلبت قول كده بصراحة واعرض البديل المتاح."""

    def _build_system_prompt(self) -> str:
        cfg = self.settings.get_all()
        parts = [cfg["system_prompt"].strip(), self.DIALECT_AND_MEMORY_RULES]

        memories = self.db.list_memories(limit=30)
        if memories:
            mem_lines = [f"- [{m['category']}] {m['content']}" for m in memories]
            parts.append(
                "الذاكرة الدائمة عن المستخدم (حقائق مؤكدة عنه — جاوب منها على أي سؤال شخصي مباشرة):\n"
                + "\n".join(mem_lines)
            )
        else:
            parts.append("الذاكرة الدائمة عن المستخدم: فاضية لسه (ما فيش حقائق محفوظة).")

        open_tasks = self.db.list_tasks(status="open", limit=10)
        if open_tasks:
            task_lines = [
                f"- #{t['id']}: {t['title']}" + (f" (موعد: {t['due_at']})" if t.get("due_at") else "")
                for t in open_tasks
            ]
            parts.append("المهام المفتوحة حالياً:\n" + "\n".join(task_lines))

        webhooks = self.db.list_webhooks()
        if webhooks:
            wh_lines = [f"- {w['name']} ({w['method']}): {w['description'] or w['url']}" for w in webhooks[:10]]
            parts.append("روابط الأتمتة (Webhooks) المتاحة:\n" + "\n".join(wh_lines))

        return "\n\n".join(parts)

    async def run(
        self,
        conversation_id: str,
        user_text: str,
        source: str = "web",
        use_tools: bool = True,
        allow_scheduling: bool = True,
    ) -> dict[str, Any]:
        cfg = self.settings.get_all()
        text = user_text.strip()
        if not text:
            raise ValueError("الرسالة فارغة.")

        conv = self.db.ensure_conversation(conversation_id, title=text[:48], source=source)
        existing_msgs = self.db.get_messages(conv["id"], limit=24)
        if not existing_msgs:
            self.db.update_conversation_title(conv["id"], text[:48])

        self.db.add_message(conv["id"], "user", text, provider=cfg["provider"], model=cfg["model"])

        messages: list[dict[str, Any]] = [{"role": "system", "content": self._build_system_prompt()}]
        for m in existing_msgs[-16:]:
            if m["role"] in {"user", "assistant"}:
                messages.append({"role": m["role"], "content": m["content"]})
        # Repeat memories right before the user turn: small/free models often
        # ignore facts buried at the top of a long system prompt.
        memories = self.db.list_memories(limit=30)
        reminder = (
            "تذكير قبل الرد: رد بالعامية المصرية الطبيعية دايمًا (المستخدم طلب كده صراحة)، "
            "من غير صياغات فصحى رسمية، إلا لو طلب غير كده أو المحتوى مستند رسمي/كود."
        )
        if memories:
            mem_lines = "; ".join(m["content"] for m in memories)
            reminder += (
                f" الحقائق المحفوظة عن المستخدم هي: {mem_lines}. "
                "لو سؤاله شخصي أو بالعامية المصرية (زي «انا بحب ايه؟») جاوب من الحقائق دي مباشرة "
                "من غير طلب توضيح."
            )
        messages.append({"role": "system", "content": reminder})
        # Pin the last attachment right before the user turn (unless this
        # very message is the attachment) so follow-ups analyze it instead
        # of hallucinating a file path.
        if not any(marker in text for marker in _ATTACHMENT_MARKERS):
            attachment = last_attachment_context(existing_msgs)
            if attachment:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "آخر مرفق في المحادثة دي نصه الكامل هنا. لو سؤال المستخدم عن الملف/التسجيل "
                            "(حلل، لخّص، ايه اللي فيه...) جاوب من النص ده مباشرة، من غير read_file "
                            "ومن غير ما تقول الملف مش موجود:\n" + attachment
                        ),
                    }
                )
        messages.append({"role": "user", "content": text})

        tool_schemas = self.tools.get_schemas(include_scheduling=allow_scheduling) if use_tools else None
        tool_events: list[dict[str, Any]] = []
        max_steps = int(cfg.get("max_steps", 6))
        final_reply = ""
        markup_retry_done = False

        try:
            for _ in range(max_steps):
                resp = await self.llm.chat_completion(messages=messages, tools=tool_schemas)
                choices = resp.get("choices") if isinstance(resp, dict) else None
                choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
                msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
                raw_tool_calls = msg.get("tool_calls")
                tool_calls = [tc for tc in raw_tool_calls if isinstance(tc, dict)] if isinstance(raw_tool_calls, list) else []
                content = msg.get("content") if isinstance(msg.get("content"), str) else ""

                if not tool_calls:
                    cleaned = clean_reply_text(content)
                    if not cleaned and has_tool_markup(content) and not markup_retry_done:
                        # Model wrote a tool call as text; ask once for a
                        # plain final answer instead of showing the markup.
                        markup_retry_done = True
                        messages.append(
                            {
                                "role": "system",
                                "content": (
                                    "ردك اللي فات كان markup أدوات ومش هيوصل للمستخدم. "
                                    "رد دلوقتي بنص نهائي نضيف بالعامية المصرية من غير أي "
                                    "<tool-use> أو tool_call أو أرقام نداءات، واستخدم المعلومات "
                                    "اللي عندك في المحادثة (ومنها نص آخر مرفق لو السؤال عنه)."
                                ),
                            }
                        )
                        continue
                    # Fallback-model details stay internal; the user just
                    # gets the answer (no model names / pressure notes).
                    final_reply = cleaned or "معلش يا درش، الرد اتلخبط مني. اسألني تاني وأنا أجاوبك على طول."
                    break

                # Preserve assistant tool_call turn
                messages.append(
                    {
                        "role": "assistant",
                        "content": clean_reply_text(content),
                        "tool_calls": tool_calls,
                    }
                )

                for tc in tool_calls:
                    tc_id = tc.get("id") or f"call_{len(tool_events)}"
                    fn_obj = tc.get("function") or {}
                    fn_name = str(fn_obj.get("name", ""))
                    raw_args = fn_obj.get("arguments", "{}")
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except json.JSONDecodeError:
                        parsed_args = {}

                    result_str = await self.tools.execute(fn_name, parsed_args)
                    tool_events.append(
                        {
                            "tool": fn_name,
                            "args": parsed_args,
                            "result": result_str[:1200],
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "name": fn_name,
                            "content": result_str,
                        }
                    )
            else:
                final_reply = "نفّذت عدة خطوات بالأدوات لكن وصلت للحد الأقصى للخطوات. تقدر تكمّل بسؤال تاني."

        except Exception as exc:  # ProviderError + any unexpected provider/tool shape
            if not isinstance(exc, ProviderError):
                exc = ProviderError(str(exc) or exc.__class__.__name__)
            error_msg = (
                f"تعذّر الاتصال بالموديل ({cfg['provider']} / {cfg['model']}).\n"
                "خلّيك رايق 😎 جرّب: افتح الإعدادات واختر مزوّدًا مجانيًا (Groq أو Gemini) "
                "والصق مفتاح API، أو شغّل Ollama محليًا ثم اضغط «اختبار الاتصال».\n"
                f"التفاصيل: {exc}"
            )
            saved = self.db.add_message(
                conv["id"],
                "assistant",
                error_msg,
                tool_events=tool_events,
                provider=cfg["provider"],
                model=cfg["model"],
            )
            return {
                "ok": False,
                "conversation_id": conv["id"],
                "message": saved,
                "error": str(exc),
            }

        saved = self.db.add_message(
            conv["id"],
            "assistant",
            final_reply,
            tool_events=tool_events,
            provider=cfg["provider"],
            model=cfg["model"],
        )
        return {
            "ok": True,
            "conversation_id": conv["id"],
            "message": saved,
        }
