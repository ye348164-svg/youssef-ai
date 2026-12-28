# التفعيل الصريح للخدمات الخارجية

القاعدة: **الافتراضي Cloudflare Workers AI ثم Ollama المحلي، وبس.**
أي خدمة خارجية أو keyless تانية مقفولة افتراضيًا، ووجود مفتاح محفوظ
في الإعدادات أو في بيئة السيرفر **مش** تفعيل. التفعيل لازم يكون
صريحًا وموثقًا هنا، من متغيرات بيئة السيرفر (مش من الشات، ومش من
حساب مستخدم عادي).

## الافتراضي

- `AI_PROVIDER=auto` (الافتراضي): السلسلة
  `cloudflare → ollama → (خارجي مفعّل صراحة) → (keyless مفعّل صراحة)`.
- Cloudflare بيشتغل بس لما عنوان الـWorker والتوكن والموديل
  متظبطين (`CLOUDFLARE_BASE_URL` + `CLOUDFLARE_API_TOKEN` +
  `CLOUDFLARE_MODEL`). من غيرهم مش بيتم الاتصال بيه أصلًا.
- Ollama شغال افتراضيًا كمزوّد محلي تاني؛ على سيرفر سحابي من غير
  موديل محلي لازم `OLLAMA_ENABLED=0` صراحة.

## جدول التفعيل

| الخدمة | التفعيل الصريح | ملاحظات |
|---|---|---|
| Groq / OpenRouter / Gemini / OpenAI / Anthropic / OpenAI-compatible | `EXTERNAL_PROVIDERS_ENABLED=1` أو `EXTERNAL_PROVIDERS=groq,gemini` أو اختيار المزود بالاسم في الإعدادات/`AI_PROVIDER`/`AI_FALLBACK_CHAIN` | المفتاح لوحده مش تفعيل. زرار «اختبر المفتاح» للمالك فحص واحد صريح ومش بيدخل المزود في السلسلة. |
| Kilo / Pollinations (keyless) | `KEYLESS_FALLBACK_ENABLED=1` | آخر بديل بس، بعد كل اللي فوق. |
| edge-tts (صوت keyless) | `EDGE_TTS_ENABLED=1` | من غيره مفيش توليد صوت خارجي ولا prewarm عند الإقلاع. |
| بحث/فتح روابط الويب | `WEB_ACCESS_ENABLED=1` | موافقة المستخدم على رابط مش بتفعّل خروج السيرفر لوحدها. |
| Agnes / Magic Hour (فيديو) | `VIDEO_PROVIDER_ENABLED=1` أو الاسم في `EXTERNAL_PROVIDERS` | المفتاح لوحده مش تفعيل. |
| Supabase (حسابات/بيانات/ملفات) | `SUPABASE_ENABLED=1` + `SUPABASE_URL` + `SUPABASE_PUBLISHABLE_KEY` | عنوان HTTPS بس، ومن بيئة السيرفر فقط: خانات Supabase في بطاقة المفاتيح مش بتفعّل ولا بتغيّر إعداد السيرفر. النسخة الاحتياطية كمان محتاجة `SUPABASE_SNAPSHOT_ENABLED=1`. |
| مزود صوت مهيأ (STT/TTS بمفتاح) | `VOICE_BASE_URL` + `VOICE_API_KEY` (أو `VOICE_PROVIDER=openai` + مفتاح) | Groq STT بيتبع تفعيل Groq نفسه. |
| Anchor بعيد (HTTP/S3) | `ANCHOR_PROVIDER=http` أو `s3` + إعداداته | الافتراضي ملف محلي. |
| نشر عام (Railway وغيره) | `AUTH_MODE=public` + `HOST=0.0.0.0` صراحة | مفيش أي كود بيستنتج وضع النشر من متغيرات Railway؛ من غير التفعيل ده السيرفر loopback بس. |

`EXTERNAL_PROVIDERS_ENABLED=1` بيفعّل المزودين الخارجيين بمفاتيح
(شات + Groq STT + فيديو بالأسماء) لكنه **مش** بديل عن
`EDGE_TTS_ENABLED` ولا `WEB_ACCESS_ENABLED` ولا
`KEYLESS_FALLBACK_ENABLED` ولا `SUPABASE_ENABLED`: كل خدمة keyless
أو بيانات ليها مفتاحها الصريح لوحدها.

## الحفاظ على النشر الحالي (Railway)

النشر الحالي كان معتمد على Groq/OpenRouter/Gemini وedge-tts وبحث
الويب وSupabase شغالين ضمنيًا. عشان يفضل زي ما هو بعد التغيير ده،
ضيف في Railway Variables (مرة واحدة، من صاحب السيرفر):

```
EXTERNAL_PROVIDERS_ENABLED=1
EDGE_TTS_ENABLED=1
WEB_ACCESS_ENABLED=1
SUPABASE_ENABLED=1
VIDEO_PROVIDER_ENABLED=1
```

وسيب اللي موجود زي ما هو: `AI_PROVIDER=auto`، `OLLAMA_ENABLED=0`
(مفيش موديل محلي على Railway)، `AUTH_MODE=public`،
`SUPABASE_SNAPSHOT_ENABLED=1`، والمفاتيح في Variables بس.
لو عايز keyless كمان: `KEYLESS_FALLBACK_ENABLED=1` — وده اختيار
منفصل مش مطلوب للحفاظ على النشر.

من غير المتغيرات دي التطبيق بيشتغل بردو، بس بصراحة: Cloudflare
(لو متظبط) ثم Ollama (مقفول على Railway بـ`OLLAMA_ENABLED=0`)،
وأي خدمة تانية بتظهر «مش مفعّلة» بدل ما تشتغل في صمت.
