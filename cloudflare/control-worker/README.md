# X AI — Cloudflare control Worker (scaffold)

Worker صغير قدام Workers AI، بيكلم Python بنفس شكل OpenAI، وبيتحكم في مين
يقدر يستخدمه وإيه الموديلات المسموحة. ده **scaffold بس**: مفيش حساب
Cloudflare اتعمل، ومفيش مفاتيح حقيقية، ومفيش حاجة اتنشرت.

## السطح (endpoints)

| الطلب | التوكن | بيعمل إيه |
|---|---|---|
| `GET /health` | — (عام) | حي ولا لأ + وضع mock، من غير أي أسرار أو قائمة موديلات |
| `GET /v1/models` | `API_TOKEN` | قائمة الموديلات المسموحة بشكل OpenAI |
| `POST /v1/chat/completions` | `API_TOKEN` | شات بشكل OpenAI، streaming أو لا |
| `GET /control/status` | `CONTROL_TOKEN` | حالة الإعدادات من غير قيم التوكنات |
| `GET /control/models` | `CONTROL_TOKEN` | الـallowlist والموديل الافتراضي |
| `POST /control/validate-model` | `CONTROL_TOKEN` | الموديل ده مسموح ولا لأ |

## قواعد الأمان

- **Fail closed:** مفيش `API_TOKEN` يبقى مفيش شات (503)، ومفيش
  `CONTROL_TOKEN` يبقى مفيش سطح تحكم. التوكنات التجريبية اللي بتبدأ بـ
  `change-me` بتترفض بره وضع mock.
- **توكنين منفصلين:** توكن الشات اللي مع سيرفر Python ما يفتحش
  `/control/*`، وتوكن التحكم مش مطلوب للشات.
- **Allowlist موديلات:** `ALLOWED_MODELS` في `wrangler.toml` هي بس اللي
  بتشتغل؛ أي موديل تاني بيرجع 404 `model_not_found`، مش بيتبدل في صمت.
- **Allowlist اختيارية:** `ALLOWED_IPS` و`ALLOWED_ORIGINS` فاضيين يعني
  مفيش تقييد من النوع ده، والتوكن لسه مطلوب دايمًا. `/health` بره تقييد
  الـIP عشان فحوصات الحياة تشتغل.
- حدود على عدد الرسائل وحجمها و`max_tokens`، وأخطاء الـupstream ما
  بتتعداش للعميل، ومفيش محتوى رسائل أو توكنات في اللوجز.

## تشغيل محلي بـmock (من غير حساب ولا مفتاح حقيقي)

```sh
cd cloudflare/control-worker
cp .dev.vars.example .dev.vars   # وغيّر التوكنات المحلية لقيم من عندك
npx wrangler dev                 # MOCK_AI=1 من .dev.vars: مفيش استدعاء AI حقيقي
```

في وضع mock الردود ثابتة ومتعلمة بـ`[mock]`، وبنفس شكل Workers AI
(بما فيه SSE)، فمسارات الترجمة الحقيقية هي اللي بتتجرب. لو Wrangler
اصرّ على ربط الـAI محليًا، علّق قسم `[ai]` مؤقتًا للتجربة المحلية بس
ورجّعه قبل أي نشر.

اختبارات الـWorker (من غير أي dependencies):

```sh
node --test test/
```

## ربط Python

سيرفر Python عنده مزود `cloudflare` بيكلم الـWorker ده:

```sh
AI_PROVIDER=cloudflare        # أو auto: Cloudflare بييجي قبل Ollama
CLOUDFLARE_BASE_URL=https://<your-worker>.workers.dev/v1
CLOUDFLARE_API_TOKEN=<نفس قيمة API_TOKEN بتاعة الـWorker>
CLOUDFLARE_MODEL=@cf/meta/llama-3.1-8b-instruct
```

المزود مش بيتحسب متظبط إلا لو العنوان والتوكن والموديل موجودين كلهم.
وفي وضع Cloudflare (مختار أو متظبط) الـkeyless fallback (Kilo/
Pollinations) **مقفول افتراضيًا**؛ تشغيله محتاج
`KEYLESS_FALLBACK_ENABLED=1` صريحة.

## النشر بعدين (مش دلوقتي)

النشر محتاج حساب Cloudflare بحساب ولي أمر بالغ، وبعدين:

```sh
npx wrangler secret put API_TOKEN
npx wrangler secret put CONTROL_TOKEN
npx wrangler deploy
```

`MOCK_AI` في `wrangler.toml` مقفول (`"0"`) افتراضيًا، فالنسخة المنشورة
بتستخدم ربط Workers AI الحقيقي `env.AI`. التوكنات أسرار Worker بس،
عمرها ما تدخل الريبو أو العميل أو اللوجز.
