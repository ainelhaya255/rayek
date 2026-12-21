# Rayek — وكيلك الشخصي المفتوح على الموبايل

**Rayek** هو وكيل ذكاء اصطناعي **مفتوح المصدر وقابل للاستضافة الذاتية** مصمّم للعمل بسهولة من الموبايل، ويجمع بين:
1. **المساعد الشخصي**: دردشة عربية، بحث ويب (DuckDuckGo بدون مفتاح API)، قراءة صفحات، ذاكرة دائمة (SQLite)، مهام وتذكيرات، حاسبة آمنة، وإملاء صوتي بالعربية.
2. **وكيل البرمجة**: تصفح وقراءة وكتابة وتعديل الملفات داخل مجلد `workspace/` المحمي، وتشغيل أوامر Shell.
3. **الأتمتة والربط**: بوت تليجرام مدمج يعمل بـ **Long-Polling** (بدون IP عام)، ودعم كامل لروابط الـ Webhooks (n8n / Make / Zapier / Home Assistant)، ومجدول تذكيرات تلقائي.
4. **محرك مزدوج للموديلات**: بدّل بلمسة واحدة بين:
   - **موديلات محلية مفتوحة المصدر**: `Ollama` · `llama.cpp` · `LM Studio`
   - **واجهات API سحابية**: `Gemini` · `OpenRouter` · `Groq` · `OpenAI` · أو أي سيرفر `OpenAI-compatible`

---

## التثبيت السريع على الموبايل (Android / Termux)

ثبّت **Termux** من F-Droid ثم انسخ الأمر ده وشغّله:

```bash
pkg update -y && pkg install -y git python && git clone https://github.com/ainelhaya255/rayek.git && cd rayek && bash termux_setup.sh && bash start.sh
```

بعد التشغيل، افتح في متصفح الموبايل:
```
http://127.0.0.1:8080
```
ثم اضغط قائمة المتصفح (⋮) ← **إضافة إلى الشاشة الرئيسية (Add to Home Screen)** لتثبيته كتطبيق **Rayek**.

---

## التشغيل على الكمبيوتر / اللابتوب وفتحه من الفون
```bash
git clone https://github.com/ainelhaya255/rayek.git
cd rayek
pip install -r requirements.txt
bash start.sh
```
على نفس الواي فاي افتح من الفون: `http://<IP-جهازك>:8080` (أو عبر **Tailscale** من خارج البيت بأمان).

## التشغيل عبر Docker / VPS + تليجرام
```bash
git clone https://github.com/ainelhaya255/rayek.git
cd rayek
cp .env.example .env
# أضف RAYEK_PIN و TELEGRAM_BOT_TOKEN داخل .env عند الحاجة
docker compose up -d --build
```

---

## ربط بوت تليجرام (اختياري)
1. راسل `@BotFather` على تليجرام وأرسل `/newbot` للحصول على **Bot Token**.
2. افتح تبويب **الإعدادات** داخل واجهة Rayek وألصق التوكن واحفظ.
3. أرسل `/id` للبوت لمعرفة رقمك، ثم ضعه في **الأرقام المسموح لها (Allowed IDs)** لحماية وكيلك.

أوامر تليجرام:
- `/model` — عرض أو تبديل المزوّد والموديل (مثال: `/model groq llama-3.3-70b-versatile`)
- `/tasks` — عرض المهام المفتوحة
- `/mem` — عرض أو حفظ ذكرى
- `/new` — محادثة جديدة
- `/id` — معرفة رقم المحادثة

---

## الاختبارات
```bash
python3 tests/test_agent.py
```

## الأمان والخصوصية
- المحادثات والذكريات والمهام محفوظة محلياً في `data/rayek.db`.
- أوامر وملفات وكيل البرمجة محصورة داخل `workspace/` لمنع `path traversal`.
- عند فتح الواجهة من خارج شبكتك، فعّل **رمز الدخول (PIN)** من الإعدادات وأضف رقمك في **Telegram Allowed IDs**.
