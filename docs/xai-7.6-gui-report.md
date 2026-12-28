# X AI 7.6 — Chromium GUI + Android stability

## مكتمل ومختبر
- Virtual Computer: Chromium حقيقي داخل Xvfb في صورة Docker
  (chromium + xdotool)، شاشة X11 PNG، حقن ماوس/كيبورد/سكرول بـxdotool،
  endpoints: browser/start وbrowser/input، للمالك/المحلي فقط مع
  VIRTUAL_BROWSER_ENABLED + VIRTUAL_X11_ENABLED. تنقل GUI يرفض
  localhost والعناوين الخاصة وmetadata (كل IP محلول لازم يكون public).
- Virtual Phone: probe موسع (docker/podman, waydroid, binder,
  redroid/waydroid possible flags)؛ جهاز adb جاهز يُستخدم فعليًا
  للسكرين شوت والإدخال. لا KVM/SDK على الاستضافة المجانية الحالية،
  فلا ادعاء Android افتراضي شغال هناك.
- صوت خلفية Android 15: تفضيل on-device recognizer (API 33+)،
  EXTRA_PREFER_OFFLINE، إعادة بناء recognizer عند ERROR_CLIENT/BUSY،
  فحص إذن المايك قبل كل استماع. غير مختبر على جهاز فعلي هنا.
- فهم واجهات: observe_screen لم يعد يقطع JSON في المنتصف (يحذف
  labels كاملة + truncated flag + screen size + dedupe + enabled/
  scrollable/editable)، وtap_text يرفض التطابق الغامض بدل دوسة غلط.
- eFootball: confidence + خطوة بشرية عربية + coaching عربي،
  independent_play=false دائمًا، لا أتمتة مباريات أونلاين.

## اختبارات
- مستهدفة v76+v75: 15 ناجحة.
- كاملة بدون LAN البيئي: 1051 ناجحة، 5 متخطاة، 8 فاشلة أول مرة
  (توقعات إصدار قديمة + 2 ترتيب/تذبذب)؛ أُصلحت التوقعات وأُعيد
  تشغيل الفاشلة ونجحت 17/17. لم تُعد المجموعة الكاملة بعد الإصلاح.
- Chromium rendering الحقيقي غير مختبر هنا (لا binary محليًا)؛
  اختبار الإطلاق/الإدخال استخدم binaries تسجيل argv، والصورة
  تحتوي chromium فعليًا للنشر.

## قيود
لا جهاز Realme C67/Android 15 فعلي ولا emulator هنا، لا release
keystore (debug signing)، Cloudflare الحي ومفاتيح بالغ وSupabase
خارج الكود، Virtual Android يحتاج هوست KVM/binder. لا ادعاء 9.5/10
نهائي بلا تجربة جهاز ونشر Chromium على السيرفر.
