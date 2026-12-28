# X AI 7.2 — تقرير الجودة (هدف 9/10)

## مقارنة 7.1 → 7.2
- APK SHA-256: 7.1 `bdbc067bce7752d6c8b0b5f3a9477b69cdf021cf97369aa2a0b109aee23adc1f` → 7.2 `92d4e8a2e5c1baa420de6b3a416a13050c07c4eeedac65f7e448dfec7f3f73e2` (202,059 بايت، versionCode 26، توقيع debug v2/v3).
- DEX: 297,972 بايت `1899de66…` → 338,568 بايت `55812f88ba50d7c8b7d80db52c6853fd954ee9dcc2a9c3a1e2ace69c0154abce`.
- الاختبارات الكاملة بعد آخر تعديل (بدون LAN البيئي): **914 ناجحة، 5 متخطاة، 0 فاشلة**.

## Android
Android 15/Realme C67: ثيم داكن بلا وميض، edge-to-edge insets، 48dp، تقليل حركة للأجهزة الضعيفة، IO pool محدود، كاش جلسة، عرض أحدث 80 رسالة، gzip ومهلات وحالة اتصال حقيقية وتقدم رفع وتصغير صور، autofill وإظهار كلمة سر وفحص جلسة هادئ، بحث محادثات وlong-press وإعادة محاولة، مرفق ينجو من قتل العملية، صوت بـaudio focus وكاش محدود، منع ضغط مزدوج في Owner/Agent/موافقات، منع replay أوامر تحكم بعد restart وpolling متكيف.

## Backend/Agent/أمان
إصلاح نفي الذاكرة الطويلة، Retry-After وcooldown توجيه وإلغاء سباق keyless، كشف انقطاع stream وسقف رد، Rate Limit للشات وretry، سقف تسجيل محاولات admin، cancel idempotent وretry ذري بلا تكرار، Owner actor من الصف المخزن، هروب بحث admin، fail-closed لتدقيق قراءة الرسائل.

## قيود صريحة
لا ادعاء 9/10 نهائي: لا تجربة Realme C67/Android 15 فعلي، SDK 35 غير مثبت (target 34)، لا release keystore، Cloudflare الحي ومفاتيح بالغ وSupabase خارج الكود. LAN socket مستبعد لبيئة التنفيذ.
