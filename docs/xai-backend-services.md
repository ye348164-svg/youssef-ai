# X AI — توثيق الـBackend والخدمات

آخر تحديث: 2026-12-28 (بتوقيت القاهرة). اللقطة دي من فرع
`feature/xai-v60-2040` عند commit `8415a90` **مع تغييرات غير مُسلَّمة
(uncommitted) وقت الكتابة**: مزود Cloudflare (`cloudflare/` +
`tests/test_cloudflare_provider.py`) وتحديثات Android 6.1. أي رقم أو حالة
تحت مربوطة باللقطة دي، مش بوعد مستقبلي.

## 1. الصورة العامة

```
Android app (Java native, android-app/) ─┐
Web UI (static/index.html) ──────────────┼─ HTTPS ─> FastAPI backend (app/)
                                          │            │
                                          │            ├─ SQLite على volume (/data)
                                          │            ├─ مزودو ذكاء (app/providers.py)
                                          │            ├─ أدوات + موافقات (app/tools/, app/agent/)
                                          │            ├─ صوت (app/voice.py)
                                          │            ├─ فيديو (app/video_provider.py)
                                          │            └─ Supabase اختياري (app/supabase_client.py)
Cloudflare control Worker (cloudflare/control-worker) ─> Workers AI (اختياري، scaffold)
Ollama محلي (اختياري، على جهاز المشغّل بس)
```

- الـBackend: Python 3.12 + FastAPI + Uvicorn (`requirements.txt`:
  fastapi, uvicorn, httpx, python-dotenv, cryptography, python-multipart,
  edge-tts). مفيش ORM؛ SQLite مباشرة (`app/db.py`).
- التشغيل الحالي فعليًا: **Railway** (انظر §5). الـDockerfile بيبني صورة
  خفيفة (Python + ffmpeg + nodejs) وبيشغّل كمستخدم غير root.
- الواجهات: ويب عربي RTL في `static/index.html`، وتطبيق Android native
  من غير WebView (`android-app/`، انظر §6).

## 2. مكونات الـBackend (`app/`)

| الملف | الدور |
|---|---|
| `main.py` | كل الـroutes (حوالي 110 endpoint): حسابات، شات، streaming، ذاكرة، أدوات، موافقات، ملفات، صوت، أجهزة/تحكم هاتف، مشاريع، إعدادات مزودين ومفاتيح، لوحة مالك، Supabase |
| `providers.py` | توجيه المزودين: مين متظبط، مين بيرد، fallback معلن، health cache، streaming |
| `provider_settings.py` + `keys.py` | اختيار المزود/الموديل، وحفظ المفاتيح مشفرة (AES-GCM) لكل مستخدم أو للمالك |
| `config.py` | كل الإعدادات من متغيرات البيئة (انظر `.env.example`) |
| `db.py` | SQLite: مستخدمون، جلسات، محادثات، رسائل، ذكريات، مهام، موافقات، audit، مشاريع |
| `auth.py` + `users.py` + `security.py` | جلسات أجهزة، كلمات مرور PBKDF2، pairing، حدود محاولات، منع bind عام غير آمن، تنقيح الأسرار من الردود |
| `agent/` | مخطط، orchestrator، multi-agent، طابور مهام، approvals، leases، recovery، policy |
| `tools/` | سجل أدوات صريح + executor واحد ببوابة موافقة (انظر §4) |
| `memory.py` + `conversation_summary.py` + `relevance.py` | ذاكرة وتلخيص محادثات واسترجاع بالصلة |
| `voice.py` | TTS مصري من السيرفر بـedge-tts من غير مفتاح؛ STT بمفتاح Groq Whisper أو مزود صوت متوافق |
| `video_provider.py` | فيديو حقيقي: Agnes أولًا ثم Magic Hour (انظر §7) |
| `supabase_client.py` + `snapshot.py` | Supabase اختياري: Auth/DB/Storage + نسخة احتياطية دورية (انظر §8) |
| `phone_control.py` + `devices.py` | إقران هاتف وأوامر تحكم بموافقة وتأكيد |
| `admin.py` + `identity.py` | لوحة المالك (مستخدمون ومحادثاتهم) بهوية متحقق منها من الحساب |
| `fast_path.py` | ردود فورية من غير موديل (حسابات، قدرات، أوامر هاتف مباشرة) |
| `web_access.py` + `tools/web.py` | بحث/جلب ويب بأدوات مقيدة |

أهم مجموعات الـAPI: `/api/health`، `/api/users/*` (تسجيل/ضيف/دخول/خروج)،
`/api/chat` و`/api/chat/stream`، `/api/conversations*`، `/api/memories*`،
`/api/tools*` و`/api/approvals*`، `/api/agent/run|multi-run|tasks*`،
`/api/files/upload|download`، `/api/voice/*`، `/api/phone/*`،
`/api/settings/providers|keys*`، `/api/admin/*`، `/api/supabase/*`،
`/api/projects*`، `/api/runtime/status`.

## 3. مزودو الذكاء (`app/providers.py`)

القاعدة الصارمة: **مزود مش متظبط لا يُستدعى ولا يُفحص ولا يدخل سلسلة
البدائل**. الـfallback معلن في الرد (مين رد فعلًا)، وإعادة المحاولة
للفشل المؤقت بس (شبكة/429/5xx). الـmock للاختبار فقط ومش بديل تلقائي.

ترتيب `auto`: Groq ← OpenRouter ← Gemini ← OpenAI ← Anthropic ←
OpenAI-compatible ← **Cloudflare** ← Ollama المحلي ← keyless
(Kilo ثم Pollinations) كآخر حاجة. اختيار مزود بعينه بيقدمه وبيخلي
الباقي المتظبط بدائل وراه.

### 3.1 Cloudflare Workers AI (جديد — scaffold، مش منشور)

- الكود: `cloudflare/control-worker/` — Worker صغير قدام Workers AI
  بيتكلم OpenAI API: `GET /health` (عام)، `GET /v1/models`،
  `POST /v1/chat/completions` (streaming أو لا) بتوكن `API_TOKEN`،
  وسطح تحكم `/control/*` بتوكن منفصل `CONTROL_TOKEN`.
- أمانه: fail-closed (مفيش توكن = 503)، توكنات `change-me` مرفوضة بره
  mock، allowlist موديلات (`ALLOWED_MODELS`، الافتراضي
  `@cf/meta/llama-3.1-8b-instruct`)، حدود رسائل/حجم/`max_tokens`،
  allowlist IP/origin اختيارية، أخطاء الـupstream ما بتتعداش، ومفيش
  محتوى أو توكنات في اللوجز.
- وضع mock محلي (`MOCK_AI=1` في `.dev.vars`) بيرد ردود ثابتة متعلمة
  `[mock]` بنفس شكل Workers AI، فمسارات الترجمة بتتجرب من غير حساب.
- جهة Python: مزود `cloudflare` في `providers.py`/`provider_settings.py`/
  `keys.py`. بيتحسب متظبط بس لو التلاتة موجودين: `CLOUDFLARE_BASE_URL`
  (عنوان `/v1` بتاع الـWorker) + `CLOUDFLARE_API_TOKEN` (توكن الـWorker،
  **مش** مفتاح حساب Cloudflare) + `CLOUDFLARE_MODEL` في الـallowlist.
  في `auto` بييجي قبل Ollama. وفي «وضع Cloudflare» (مختار أو متظبط)
  الـkeyless fallback **مقفول افتراضيًا**؛ تشغيله محتاج
  `KEYLESS_FALLBACK_ENABLED=1` صريحة.
- **الحالة بصراحة: مفيش حساب Cloudflare اتعمل، ومفيش حاجة اتنشرت،
  ومفيش استدعاء Workers AI حقيقي اتجرب.** النشر محتاج حساب بحساب ولي
  أمر بالغ (شروط الخدمة 18+) وبعدين `wrangler secret put API_TOKEN`،
  `wrangler secret put CONTROL_TOKEN`، `wrangler deploy` (تفاصيل:
  `cloudflare/control-worker/README.md`).

### 3.2 Ollama (محلي فقط)

- `OLLAMA_BASE_URL` (الافتراضي `http://127.0.0.1:11434`) +
  `OLLAMA_MODEL` (الافتراضي `llama3.2`). بيتحسب شغال لو
  `AI_PROVIDER=ollama` أو العنوان متظبط صراحة أو `OLLAMA_ENABLED=1`؛
  `OLLAMA_ENABLED=0` بيقفله.
- على Railway هو **مقفول** (`OLLAMA_ENABLED=0` في الـDockerfile): مفيش
  RAM لموديل محلي على الخطة المجانية. دوره الحقيقي: تشغيل محلي على
  جهاز المشغّل، ومخطط الـagent المقيد بالgrammar (`app/llm.py`) بيشتغل
  عليه هو بس.
- اختباراته الحقيقية (`tests/test_ollama_live.py`) بتتخطى لو مفيش
  Ollama بيرد؛ مفيش ادعاء إنه اتجرب حيًا في اللقطة دي.

### 3.3 باقي المزودين وحدود المفاتيح

- Groq / OpenRouter / Gemini / OpenAI / Anthropic / OpenAI-compatible:
  مفاتيحها في بيئة السيرفر أو في كارت مفاتيح التطبيق/الويب (مشفرة،
  مفتاح المالك بيشتغل للكل، ومفتاح المستخدم لحسابه). القيمة ما بتظهرش
  تاني بعد الحفظ.
- **حد العمر: شروط مزودي المفاتيح المجانية (Groq/OpenRouter/Gemini
  وغيرهم) 18+**، فالحساب والمفتاح لازم يتعملوا بحساب ولي أمر بالغ
  ويتحطوا في الإعدادات > المفاتيح. المشروع ما بيطلبش مفتاح في الشات
  وما بيعملش حسابات بالغين نيابة عن حد.
- من غير أي مفتاح: الـkeyless fallback (Kilo ثم Pollinations) هو آخر
  حاجة قبل رسالة «مش متاح»، بحدود مجانية مشتركة ومهلة قصيرة، وممكن
  يتقفل بـ`KEYLESS_FALLBACK_ENABLED=0`. الذكاء العام على قد النموذج
  المجاني أو المفاتيح المدخلة — مفيش ادعاء بمستوى أقوى من اللي شغال.

## 4. الأدوات والـAgent

- سجل صريح (`app/tools/registry.py`): أداة مش مسجلة ما بتتنفذش،
  والتنفيذ الوحيد من `ToolExecutor` بسياسة وموافقات. حوالي 30 أداة:
  حاسبة، workspace (قراءة/كتابة/قائمة/zip)، shell مقيد، web search/fetch،
  ذاكرة، إنشاء مشاريع/ألعاب/مواقع (`project_scaffold/build/verify`)،
  وسائط (poster/chart/csv/text extract/media info)، فيديو
  (`video_generate/slideshow/text_video/status`)، تذكيرات، حالة جهاز،
  وأمر هاتف.
- مستويات خطورة (tiers) وبوابة موافقة للأفعال المؤثرة، وaudit log
  لكل تنفيذ، ومهام خلفية بطابور وleases وresume/cancel/retry.
- حدود صريحة: توليد APK من داخل X AI نفسه مش مضمون على سيرفر Railway
  المجاني (مفيش Android SDK هناك)؛ اللي شغال هو إنشاء مشروع/لعبة
  ويب وتصديرها، وبناء APK التطبيق نفسه من جهاز فيه الـtoolchain (§6).

## 5. التشغيل الحالي: Railway

- الرابط الحي: https://youssef-ai-production.up.railway.app
  وفحص الصحة `/api/health` رد `status: ok` و`app: X AI` وقت كتابة
  التوثيق ده (2026-12-28). نفس الرد قال `supabase_configured: false`
  و`snapshot_last_error: SupabaseNotConfigured` — يعني النسخة
  الاحتياطية لSupabase مش شغالة لأن Supabase مش مربوط (§8).
- البناء من `Dockerfile` عبر `railway.toml`، healthcheck على
  `/api/health`، replica واحدة، restart on failure.
- حدود الخطة المجانية/التجريبية بصراحة: رصيد استخدام محدود
  (~5 دولار/شهر أو فترة تجريبية)، RAM حوالي 0.5GB، نوم بعد خمول
  (أول فتح بعده بطيء)، وvolume حوالي 0.5GB على `/data` للبيانات
  (قاعدة البيانات ومساحة العمل والمفاتيح المشفرة). لو الرصيد خلص
  الخدمة بتقف؛ مفيش بطاقة فمفيش خصم مفاجئ، بس مفيش استمرارية مضمونة.
- إعدادات الإنتاج في الـDockerfile: `AUTH_MODE=public`،
  `DATABASE_PATH=/data/youssef_ai.db`، `WORKSPACE_DIR=/data/workspace`،
  `AI_PROVIDER=auto`، `OLLAMA_ENABLED=0`، حد مهام يومي لكل مستخدم،
  ومهمة أدوات واحدة في نفس الوقت.
- Oracle وRender اترفضا قبل كده لأنهما طلبا بطاقة تحقق؛ التفاصيل في
  `docs/railway-deploy.md` و`docs/deploy-free-server.md`.

## 6. Android (وAndroid 15)

- التطبيق: Java native من غير مكتبات خارجية ومن غير WebView
  (`android-app/app/src/main/java/com/youssefai/app/`)، عربي RTL،
  الحزمة `com.youssefai.app`، `minSdk 26`. بيتكلم مع سيرفر Railway
  فوق HTTPS، وتوكن الجلسة مشفر بـAndroidKeyStore.
- **Android 15 (SDK 35): الكود جاهز له لكنه مش مبني ولا متجرب عليه
  في اللقطة دي.** `build-apk.sh` و`build.gradle` بيختاروا targetSdk 35
  لو SDK 35 مثبت (أو `XAI_TARGET_SDK=35`)، وإلا 34. الـSDK المثبت
  محليًا وقت الكتابة هو android-34 بس، فالـAPK الموجود على القرص
  (`android-app/build/outputs/apk/debug/x-ai-debug.apk`) هو
  **6.0 / versionCode 21 / targetSdk 34**، وتوقيعه debug واتحقق منه
  بـapksigner (v2/v3) وقت الكتابة. مصدر التطبيق وقت الكتابة 6.1 /
  versionCode 22 (غير مُسلَّم) ولسه ما اتبناش في اللقطة دي.
- الشاشات بتحترم system-bar وkeyboard insets (edge-to-edge آمن على
  34 و35)، والأذونات بتتطلب عند الحاجة بس (ميكروفون للصوت،
  accessibility للتحكم بالهاتف بعد إقران، إشعارات، QUERY_ALL_PACKAGES
  لفتح التطبيقات بالاسم).
- توقيع release من البيئة بس (`XAI_KEYSTORE_PATH` وكلمات السر)؛ من
  غيرها البناء بيوقع بمفتاح debug وبيحذر. مفيش keystore في الريبو.
- البناء: `bash android-app/build-apk.sh` (JDK 17 + Android SDK في
  `~/workspace/tools`) أو Gradle لو متوفر. التحقق على جهاز حقيقي
  (تثبيت، دخول مالك، wake word، فتح تطبيقات) لسه مطلوب من صاحب
  الجهاز؛ مفيش ادعاء إنه تم هنا.

## 7. الفيديو الحقيقي

- المدمج: **Agnes** (`agnes-video-2.5-flash`) أولًا ثم **Magic Hour**
  احتياطيًا عند حد طلبات/كريديت/سيرفر قبل إنشاء المهمة
  (`app/video_provider.py`، تفاصيل وحدود: `docs/video-services.md`).
  سينمائي/أنمي/كرتون/شرح/سوشيال من نص، وأنواع تانية عبر Magic Hour.
- **الحد الصريح: مفيش فيديو حقيقي من غير مفتاح مزود، والمفاتيح دي
  شروطها 18+** (حساب ولي أمر بالغ، تتحط في الإعدادات > المفاتيح أو
  `AGNES_API_KEY`/`MAGIC_HOUR_API_KEY` في بيئة السيرفر). Agnes سعره
  $0/ثانية كعرض مؤقت ممكن ينتهي، وMagic Hour المجاني كريديت محدود
  وعلامة مائية. من غير مفتاح، طلب سينمائي/أنمي بيترفض برسالة عربية
  صريحة، والبديل المحلي `video_slideshow` (ffmpeg) بيشتغل بس لو اتطلب
  صراحة كـ«فيديو محلي» — وده مش توليد مشاهد واقعية.
- مفيش توليد فيديو حقيقي اتجرب حيًا بمفتاح في اللقطة دي.

## 8. Supabase

- الكود جاهز: `app/supabase_client.py` (Auth، جداول، Storage، روابط
  موقعة، snapshot للسيرفر) + migration في
  `supabase/migrations/20261227000001_youssef_ai_core.sql` (جداول مع
  RLS وباكت `user-files`) + نسخة احتياطية دورية (`app/snapshot.py`).
- **الحالة الحالية: مش مربوط على السيرفر الحي**
  (`supabase_configured: false` في `/api/health` وقت الكتابة).
  المشروع موجود عند صاحب المشروع، لكن الـmigration والمفاتيح
  (`SUPABASE_URL` + publishable + secret في بيئة السيرفر بس) وإعدادات
  URL لسه خطوات على صاحب المشروع/بالغ (انظر `docs/supabase-setup.md`).
  المفتاح السري عمره ما يروح للعميل أو الريبو أو الشات.
- لحد ما يتربط: الحسابات والمحادثات والذاكرة عايشة على SQLite في
  volume الـRailway بس، ومفيش نسخة احتياطية خارجية شغالة.
- حدود المجاني: قاعدة 500MB، تخزين 1GB، والمشروع بيقف بعد أسبوع
  قلة استخدام.

## 9. الأمان

- وضع عام متعدد المستخدمين: جلسات حساب بتقفل كل الـAPI، وبيانات كل
  مستخدم معزولة بـuser_id وworkspace خاص، وحد مهام يومي.
- كلمات المرور PBKDF2 بسولت، توكنات الجلسات والـpairing بتتخزن
  hashes بس، مقارنة ثابتة الزمن، قفل بعد محاولات فاشلة، وكوكي
  `HttpOnly; SameSite=Strict` لجلسات الأجهزة.
- المفاتيح مشفرة AES-GCM على السيرفر، ما بتظهرش في أي رد أو لوج،
  وmiddleware بينقح الأسرار من الردود. لوحة المالك بتتفتح بهوية
  حساب متحقق منها (`OWNER_EMAILS`)، مش بادعاء في الشات.
- bind عام مرفوض بره وضع public/LAN المقترن، وأدوات مؤثرة بموافقة،
  وتحكم الهاتف بإقران وتأكيد وإيقاف فوري، وaudit log للتنفيذات.
- حدود أمان معروفة: مفيش مراجعة أمنية خارجية، والتوقيع الحالي debug،
  وQUERY_ALL_PACKAGES وaccessibility أذونات حساسة بطبيعتها وبتشتغل
  بإذن صاحب الجهاز بس.

## 10. التشغيل والإعداد

### محلي (تطوير)
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # املأ اللي محتاجه بس؛ الأسرار ما تدخلش الريبو
python run.py          # 127.0.0.1:8000 افتراضيًا
```
Ollama محلي اختياري: شغّل `ollama serve` واسحب موديل، وحط
`AI_PROVIDER=ollama` و`OLLAMA_MODEL=<model>`.

### Docker / Railway
```bash
docker build -t x-ai . && docker run -p 8000:8000 -v xai-data:/data x-ai
```
على Railway: اربط الريبو، volume على `/data`، والمتغيرات في
`docs/railway-deploy.md`. الأسرار في Variables بتاعة Railway بس.

### Cloudflare Worker (بعد حساب بالغ)
```bash
cd cloudflare/control-worker
cp .dev.vars.example .dev.vars   # mock محلي بس
node --test test/worker.test.mjs
# نشر (حساب بالغ): wrangler secret put API_TOKEN / CONTROL_TOKEN ثم wrangler deploy
```
وبعد النشر حط `CLOUDFLARE_BASE_URL`/`CLOUDFLARE_API_TOKEN`/
`CLOUDFLARE_MODEL` في بيئة السيرفر.

### Android
```bash
bash android-app/build-apk.sh                 # target 34 أو 35 لو SDK 35 موجود
XAI_TARGET_SDK=35 bash android-app/build-apk.sh
```

## 11. الاختبارات — ما اتنفذ فعلًا وقت كتابة التوثيق

- اتنفذ هنا: اختبارات الـWorker `node --test test/worker.test.mjs`
  = **13/13 ناجحة** (mock، من غير شبكة ولا حساب). وفحص `/api/health`
  الحي على Railway (نتيجته في §5). والتحقق من توقيع الـAPK الموجود
  وبياناته بـaapt/apksigner (§6).
- **ما اتنفذش هنا:** مجموعة اختبارات Python (`tests/`، حوالي 86 ملف
  اختبار) — بيئة Python النظامية هنا من غير dependencies المشروع،
  فمفيش رقم نجاح/فشل يُدعى في اللقطة دي. كمان ما اتجربش: Workers AI
  حقيقي، Ollama حي، فيديو Agnes/Magic Hour بمفتاح، Supabase مربوط،
  Android 15 على جهاز، أو wake word/تحكم هاتف على جهاز صاحب المشروع.
