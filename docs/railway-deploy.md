# نشر YOUSSEF AI على Railway Free (من غير بطاقة)

التركيبة: **Railway Free = العقل**، **Supabase المجاني = البيانات
والحسابات والملفات**. خطتا Oracle وRender اتلغتا لأنهما طلبتا بطاقة
تحقق إجبارية رغم الخطة المجانية، وصاحب المشروع طلب كل حاجة مجاني
ومن غير بطاقة.

## حدود المجاني بصراحة

- **5 دولار استخدام شهريًا** بس؛ لو خلصوا الخدمة بتقف لآخر الشهر.
  مفيش بطاقة، فمفيش خصم مفاجئ، لكن مفيش تشغيل بعد نفاد الرصيد.
- الذاكرة **0.5GB RAM**، فالتطبيق مضبوط خفيف: عامل واحد، مهمة أدوات
  واحدة في نفس الوقت، وحد يومي لكل مستخدم.
- السيرفر **بينام بعد 5–10 دقايق** من غير استخدام، وأول فتح بعده
  بياخد وقت على ما يصحى. الواجهة بتقول «السيرفر بيصحى» بالعربي.
- **Volume بحجم 0.5GB** للبيانات المحلية (قاعدة البيانات ومساحة
  العمل) على مسار `/data`. ده صغير: ملفات وفيديوهات كتير هتملاه،
  فالملفات الدائمة مكانها Supabase Storage، والنسخة الاحتياطية
  الدورية لSupabase شغالة بردو كطبقة أمان تانية.
- مفيش محاكي أندرويد ولا موديل محلي على 0.5GB؛ الموديل مزود سحابي
  بمفتاح صاحب السيرفر، ومن غير مفتاح التطبيق بيقول «مش مفعّل».

## خطوات صاحب المشروع

1. اعمل حساب على https://railway.com واختار الدخول بـGitHub بحساب
   `ye348164-svg`. الخطة المجانية مش بتطلب بطاقة؛ لو طلب بطاقة في
   أي خطوة وقف وما تدخلهاش.
2. **New Project ← Deploy from GitHub repo** واربط مستودع
   `ye348164-svg/youssef-ai` وفرع أحدث دورة. ملف `railway.toml`
   هيعرّف البناء من `Dockerfile` والتشغيل على `$PORT` وفحص الصحة
   `/api/health`.
3. من إعدادات الخدمة ضيف **Volume** وخلّي مسار تركيبه `/data`
   بالظبط، عشان قاعدة البيانات ومساحة العمل يعيشوا بعد النوم
   وإعادة النشر.
4. في **Variables** حط المتغيرات دي (الأسرار في Railway بس، عمرها
   ما تتبعت في شات ولا تتكتب في الريبو):
   - `AUTH_MODE=public`، `HOST=0.0.0.0`، `YOUSSEF_RUNTIME=server`
   - `ALLOW_REGISTRATION=1`، `USER_DAILY_TASK_LIMIT=20`،
     `MAX_CONCURRENT_TOOL_RUNS=1`، `WORKER_POLL_MS=1000`
   - `DATABASE_PATH=/data/youssef_ai.db`،
     `WORKSPACE_DIR=/data/workspace`،
     `AUDIT_ANCHOR_PATH=/data/audit_anchor.jsonl`،
     `PROVIDER_SETTINGS_PATH=/data/provider_settings.json`،
     `PROVIDER_KEYS_PATH=/data/provider_keys.json`
   - `EPHEMERAL_FS=0` (البيانات على volume)،
     `SUPABASE_SNAPSHOT_ENABLED=1`،
     `SUPABASE_SNAPSHOT_INTERVAL_SECONDS=60`
   - `SUPABASE_URL=https://igmzssxemvwjqtcvhuun.supabase.co`،
     `SUPABASE_STORAGE_BUCKET=user-files`
   - أسرار: `SUPABASE_PUBLISHABLE_KEY` و`SUPABASE_SECRET_KEY` من
     Supabase (Project Settings ← API Keys)، و`OWNER_EMAILS` بإيميل
     حسابك، و`AUTH_SESSION_SECRET` بقيمة عشوائية طويلة تولدها انت.
   - الذكاء: `AI_PROVIDER=auto`، `OLLAMA_ENABLED=0`،
     `GROQ_MODEL=openai/gpt-oss-120b`،
     `OPENROUTER_MODEL=openrouter/free`، والمفاتيح
     `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `GEMINI_API_KEY` لما
     تتوفر (شروط المزودين 18+، فبحساب ولي أمر بالغ).
   - **التفعيل الصريح للخدمات الخارجية** (انظر
     `docs/external-activations.md`): الافتراضي Cloudflare ثم Ollama
     بس، والمفتاح لوحده مش تفعيل. للحفاظ على سلوك النشر الحالي ضيف
     `EXTERNAL_PROVIDERS_ENABLED=1`، `EDGE_TTS_ENABLED=1`،
     `WEB_ACCESS_ENABLED=1`، `SUPABASE_ENABLED=1`،
     `VIDEO_PROVIDER_ENABLED=1`. من غيرهم الخدمات دي بتظهر
     «مش مفعّلة» ومش بتشتغل في صمت.
5. قبل أول تشغيل ناجح: شغّل migration الـSQL في Supabase SQL Editor
   (انظر `docs/supabase-setup.md`) عشان الجداول وباكت `user-files`
   يبقوا موجودين.
6. من إعدادات الخدمة فعّل **Public Networking / Generate Domain**
   عشان يطلع رابط عام، وافتحه. أول صحيان بعد النوم بياخد وقت.
7. في Supabase ← Authentication ← URL Configuration حط رابط
   Railway في Site URL وRedirect URLs.
8. جرّب: سجل حساب، اعمل محادثة، استنى السيرفر ينام، افتح تاني:
   بياناتك موجودة من الـvolume ومن نسخة Supabase الاحتياطية.

## التحقق

- `GET /api/health` بيرجع `persistence` فيها حالة النسخة الاحتياطية
  وآخر رفع، من غير أي مفاتيح.
- لو `snapshot_last_error` ظهر، راجع مفاتيح Supabase وباكت
  `user-files`؛ التطبيق بيكمل شغل وبيقول الخطأ بصراحة بدل ما يقع.
- راقب استهلاك الـ5 دولار من لوحة Railway؛ النوم وقت الخمول بيقلل
  الاستهلاك، والخدمة الواحدة الخفيفة هي المقصودة هنا.
