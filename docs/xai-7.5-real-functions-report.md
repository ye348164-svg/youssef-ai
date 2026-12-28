# X AI 7.5 — وظائف حقيقية

## مكتمل ومختبر
- تحكم صوتي خارج التطبيق بإذن وإشعار وإيقاف (من 7.4، محفوظ).
- فتح أي تطبيق مثبت والتفاعل المسموح: tap_text/type/send بعد تأكيد، وجديد observe_screen (labels+bounds قراءة فقط) وscroll.
- eFootball: فتح + observe_screen لفهم الشاشة وتصنيفها، Division workflow بتأكيد ووقوف قبل الماتش؛ لا دوسات آلية داخل اللعبة.
- Virtual Computer: framebuffer PNG حقيقي + إدخال ماوس/كتابة + PTY للمالك/المحلي + Xvfb capture + browser fetch حقيقي.
- Agent موحد بهاتف/كمبيوتر/افتراضي/eFootball مع runs محفوظة وأدلة.

## جزئي
- Virtual Phone: probe صريح؛ Android فعلي فقط على هوست KVM/SDK مع تفعيل صريح، غير متاح على الاستضافة المجانية الحالية.
- Browser افتراضي بلا layout rendering (لا Chromium)، X11 بلا حقن إدخال داخلي.

## غير منفذ عمدًا
- لعب eFootball مستقل أو أتمتة مباريات أونلاين: خطر حظر، independent_play=false دائمًا. coaching أوفلاين فقط.
