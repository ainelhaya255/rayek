---
title: Rayek رايق
emoji: 😎
colorFrom: green
colorTo: blue
sdk: docker
app_port: 8080
pinned: false
license: mit
short_description: وكيلك الشخصي المفتوح — خلّيك رايق وسيب الباقي عليّا
---

<p align="center"><img src="assets/rayek-logo.svg" alt="Rayek — رايق" width="520" /></p>

<h1 align="center">Rayek — رايق 💚</h1>
<p align="center"><strong>«خلّيك رايق.. وسيب الباقي عليّا.» 😎</strong></p>
<p align="center">وكيلك الشخصي المفتوح على الموبايل</p>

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

## النشر على استضافة ثابتة (Render / HuggingFace Spaces)
الريبو جاهز للنشر كـ Docker: `render.yaml` لـ Render المجاني، وبيانات HF Space في أول الـ README (`sdk: docker`، `app_port: 8080`)، والـ Dockerfile بيحترم `$PORT` وبيشتغل بمستخدم uid 1000.
الخطوات بالعربي خطوة خطوة في **[DEPLOY-AR.md](DEPLOY-AR.md)**.

---

## ربط بوت تليجرام (اختياري)
1. راسل `@BotFather` على تليجرام وأرسل `/newbot` للحصول على **Bot Token**.
2. افتح تبويب **الإعدادات** داخل واجهة Rayek وألصق التوكن واحفظ.
3. أرسل `/id` للبوت لمعرفة رقمك، ثم ضعه في **الأرقام المسموح لها (Allowed IDs)** لحماية وكيلك.

أوامر تليجرام:
- `/model` — عرض أو تبديل المزوّد والموديل (مثال: `/model groq openai/gpt-oss-120b`)
- `/tasks` — عرض المهام المفتوحة
- `/mem` — عرض أو حفظ ذكرى
- `/new` — محادثة جديدة
- `/id` — معرفة رقم المحادثة

---

## أول تجربة في 5 دقائق (مفتاح مجاني)
الوضع الافتراضي Ollama محلي، ولو مش مشغّله هتظهر رسالة تعذّر الاتصال. أسرع بداية:
1. اعمل مفتاحًا مجانيًا من **Groq** (console.groq.com) أو **Google AI Studio / Gemini** (aistudio.google.com).
2. افتح Rayek ← **الإعدادات** ← اختر المزوّد (Groq أو Gemini) والصق المفتاح واحفظ.
3. اضغط **اختبار الاتصال**، وبعد نجاحه جرّب: «احفظ إني بحب القهوة» ثم «احسب (15+5)*3».
المفتاح بيتحفظ محليًا عندك بس، ومش بيتبعت لأي حد غير المزوّد اللي اخترته.

## الاختبارات
```bash
python3 tests/test_agent.py
```

## الأمان والخصوصية
- المحادثات والذكريات والمهام محفوظة محلياً في `data/rayek.db`.
- أوامر وملفات وكيل البرمجة محصورة داخل `workspace/` لمنع `path traversal`.
- عند فتح الواجهة من خارج شبكتك، فعّل **رمز الدخول (PIN)** من الإعدادات وأضف رقمك في **Telegram Allowed IDs**.

## رايق يقدر يعمل إيه؟
- شات بالعامية المصرية + ذاكرة دائمة + مهام وتذكيرات + حاسبة آمنة.
- بحث وقراءة صفحات ويب، قراءة/كتابة ملفات داخل `workspace/`، أوامر Shell (اختيارية).
- **توليد صور** من وصف نصي — بيجرّب مفتاح Gemini المحفوظ الأول، ولو الحصة خلصت يحوّل لخدمة Pollinations المجانية (لازم `referrer` وإلا بترجع 402) — بتتحفظ في `workspace/images/` وتظهر في الشات. جرّب: «اعمل صورة قطة لابسة نضارة».
- تنبيهات تليجرام وWebhooks (n8n/Make/Zapier).
- **صفحة فيسبوك** بالطريقة الرسمية (تحت).

## ربط صفحة فيسبوك (Graph API الرسمي — من غير كوكيز)
رايق **ما بيستخدمش** كوكيز ولا تسجيل دخول متصفح لفيسبوك (ده بيعرّض الحساب للقفل). الربط الرسمي:
1. ادخل [Meta for Developers](https://developers.facebook.com/apps/) واعمل تطبيق (نوع: Business/Other).
2. ضيف منتج **Facebook Login** وافتح [Graph API Explorer](https://developers.facebook.com/tools/explorer/).
3. اختر تطبيقك، واطلب الصلاحيات: `pages_show_list`، `pages_read_engagement`، `pages_manage_posts`، ووافق بحسابك الأدمن على الصفحة.
4. نفّذ `GET /me/accounts` — هتلاقي صفحتك: خد **Page ID** و **Page Access Token** بتاعها.
5. لتوكن طويل العمر: بدّل User Token قصير العمر بـ long-lived من `/oauth/access_token?grant_type=fb_exchange_token&client_id=...&client_secret=...&fb_exchange_token=...` وبعدين أعد `GET /me/accounts` (توكن الصفحة الناتج بيكون طويل العمر).
6. في رايق: **الإعدادات ← صفحة فيسبوك** وحط Page ID والتوكن واحفظ (التوكن بيتحفظ مقنّع وما بيظهرش).
7. جرّب في الشات: «هات آخر منشورات الصفحة» أو «اقرأ تعليقات المنشور رقم ...». النشر: رايق يعرض النص الأول، وما ينشرش إلا بعد موافقتك الصريحة («انشر»)؛ من غير موافقة بيعمل مسودة غير منشورة بس.
