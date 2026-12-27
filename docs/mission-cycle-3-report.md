# تقرير الدورة 3 — YOUSSEF AI

الفرع: `feature/mission-cycle-3` (محلي فقط، لم يُدفع إلى GitHub في هذه
الدورة، والفرع الافتراضي لم يتغير). الأساس: الدورة 2 (`f0f4864`).

التركيبة المعتمدة: **Oracle Always Free = العقل**، **Supabase = البيانات
والحسابات والملفات**. مشروع Supabase `youssef-ai`
(`https://igmzssxemvwjqtcvhuun.supabase.co`، eu-west-1، Healthy) اتعمل
بيد صاحب المشروع. مشروع «باريس بيتزا» المنفصل لم يُمس.

## الهوية والمالك

- الطبقة الأساسية بقت **base-3**: «اللي عملك هو يوسف (Youssef)، وهو
  صاحب المشروع»، ويجاوب بكده لما يتسأل، بالمصري وباختصار.
- معرفة المنشئ منفصلة عن التحقق: ادعاء «أنا يوسف» في الشات ما بيمنحش
  أي صلاحية. دور المالك من حساب موثّق يطابق `OWNER_EMAILS` أو
  `OWNER_USER_IDS` في بيئة السيرفر بس (`app/identity.py`)، ولو الحساب
  الحالي هو المالك الموثّق البرومبت بيضيف سطر مخاطبة باحترام كصاحب
  المشروع. الهوية ظاهرة في الواجهة وREADME و`GET /api/identity`.

## لوحة المالك

- `GET /api/admin/users` (بحث/ترتيب/pagination)،
  `/api/admin/users/{id}/conversations`،
  `/api/admin/conversations/{id}/messages` — للمالك الموثّق فقط،
  وأي مستخدم عادي أو مجهول بياخد 403.
- مصدر `source=supabase` بيقرأ مستخدمي ومحادثات Supabase بالمفتاح
  السري على السيرفر فقط؛ المفتاح ما بيظهرش للواجهة ولا اللوجز.
- كل دخول للوحة وعرض محادثة بيتسجل في audit log (مين/امتى/إيه،
  معرّفات بس من غير محتوى رسائل).
- تنبيه خصوصية واضح عند التسجيل وفي `docs/privacy.md`: إدارة الخدمة
  قد تطلع على المحادثات للتشغيل والأمان والدعم، وكل اطلاع بيتسجل.

## Supabase

- `app/supabase_client.py`: عميل REST حقيقي بـhttpx — Auth
  (تسجيل/دخول/تجديد/خروج/تحقق JWT)، PostgREST CRUD بجداول مسموحة
  وبـJWT المستخدم (RLS)، ذاكرة حفظ/بحث، Storage رفع/رابط موقّع/تنزيل.
- الإعداد من البيئة فقط: `SUPABASE_URL`،
  `SUPABASE_PUBLISHABLE_KEY` (أو anon)، `SUPABASE_SECRET_KEY`
  (أو service_role، سيرفر فقط)، `SUPABASE_STORAGE_BUCKET`.
  من غير إعداد: 503 صريح «مش مفعّل»، والحسابات المحلية شغالة زي ما هي.
- `GET /api/supabase/status` و`/api/health` بيقولوا مفعّل ولا لأ
  من غير أي مفاتيح.
- دخول بالإيميل في الوضع العام بيروح Supabase لما يكون مفعّل، وJWT
  بيتحول لحساب ظل محلي فعزل البيانات الحالي يفضل شغال. الواجهة فيها
  كارت حساب، حفظ جلسة، وتجديد تلقائي عند 401.
- `supabase/migrations/20261227000001_youssef_ai_core.sql`: جداول
  profiles/conversations/messages/memories/projects/agent_tasks/files
  مع RLS وسياسات `auth.uid()` وفهارس وtriggers، وباكت خاص
  `user-files` بسياسات مجلد لكل مستخدم. آمن لإعادة التشغيل.

## Oracle

- `deploy/oracle/`: compose ARM64 مع Caddy HTTPS، Caddyfile، وسكربت
  تجهيز Ubuntu (Docker + فايروول + `.env`). الصورة الأساسية
  `python:3.12-slim` لها بناء ARM64 وffmpeg من Debian ARM64.
- `docs/oracle-deploy.md` و`docs/supabase-setup.md` بالخطوات.
- **لم يُنشر شيء فعليًا** ولم يُتحقق على VM حقيقي؛ حساب Oracle
  والتحقق على صاحب المشروع.

## الاختبارات

- جديدة: `tests/test_supabase_identity_admin.py` (10 اختبارات: إعداد
  غائب 503، عدم ظهور المفاتيح، Auth/CRUD/Storage بمواصلات وهمية،
  أخطاء آمنة، SQL/RLS، هوية، ادعاء لا يمنح صلاحية، لوحة مالك
  ناجحة وعادي 403، audit من غير محتوى).
- المجموعة الكاملة: انظر أرقام التشغيل النهائي في رسالة التسليم.
  الفشل المعروف: 4 اختبارات `test_lan_over_socket` لبيئة التنفيذ
  (فاشلة قبل الدورة 1). لم يُحذف أو يُضعف أي اختبار؛ اختبار إصدار
  الطبقة الأساسية اتحدث لـbase-3 مع ترقية الإصدار نفسها.

## اللي لسه على صاحب المشروع

1. تشغيل migration SQL في Supabase SQL Editor.
2. نسخ المفتاحين من Supabase إلى `.env` السيرفر فقط، وضبط
   `OWNER_EMAILS` بإيميله، وروابط Auth redirect بعد الدومين.
3. حساب Oracle وإنشاء الـVM وفتح 80/443 في Security List.
4. مزود موديل/صوت ومفتاحه وتكلفته (لسه)، وبناء APK على بيئة Android.
