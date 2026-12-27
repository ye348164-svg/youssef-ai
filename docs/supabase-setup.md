# إعداد Supabase لـYOUSSEF AI

المشروع الجاهز: **youssef-ai** على
`https://igmzssxemvwjqtcvhuun.supabase.co` (منطقة eu-west-1، خطة مجانية،
حالة Healthy). مشروع «باريس بيتزا» المنفصل ما يتلعبش فيه.

Supabase هو طبقة البيانات والحسابات والملفات. عقل الـAgent بيشتغل على
سيرفرنا (Oracle) — Supabase مش بيشغّل كود الـAgent.

## اللي لسه على صاحب المشروع (خطوات في لوحة Supabase)

1. **تشغيل الـmigration**: افتح المشروع ← SQL Editor ← الصق محتوى
   `supabase/migrations/20261227000001_youssef_ai_core.sql` ← Run.
   ده بيعمل الجداول (profiles, conversations, messages, memories,
   projects, agent_tasks, files) مع RLS وسياسات كل مستخدم لوحده،
   وباكت ملفات خاص `user-files` بسياسات مجلد لكل مستخدم. الملف آمن
   لإعادة التشغيل.
2. **المفاتيح**: Project Settings ← API Keys. انسخ:
   - Publishable key ← `SUPABASE_PUBLISHABLE_KEY`
   - Secret key ← `SUPABASE_SECRET_KEY`
   وحطهم في `.env` على السيرفر بس. المفتاح السري عمره ما يروح
   للواجهة أو المستودع أو الشات.
3. **إعدادات الدخول**: Authentication ← URL Configuration: حط دومين
   السيرفر في Site URL وRedirect URLs (مثال `https://your-domain/**`).
   من Authentication ← Providers فعّل Email، وقرر تأكيد الإيميل
   (Confirm email) حسب رغبتك.
4. **المالك**: حط إيميل حسابك في `OWNER_EMAILS` في `.env` السيرفر،
   عشان لوحة المالك تفتح لحسابك الموثّق بس.

## متغيرات البيئة (سيرفر فقط)

```
SUPABASE_URL=https://igmzssxemvwjqtcvhuun.supabase.co
SUPABASE_PUBLISHABLE_KEY=...
SUPABASE_SECRET_KEY=...
SUPABASE_STORAGE_BUCKET=user-files
OWNER_EMAILS=your-email@example.com
```

من غير `SUPABASE_URL` والمفتاح المنشور، الربط بيظهر «مش مفعّل»
وAPI بيرجع 503 بصراحة، والحسابات المحلية بتشتغل زي ما هي.

## حدود الخطة المجانية

قاعدة بيانات 500MB، تخزين ملفات 1GB (ملف لحد 50MB)، والمشروع بيقف
بعد أسبوع من قلة الاستخدام. الاستخدام المنتظم أو ترقية الخطة بيحل
الوقوف.
