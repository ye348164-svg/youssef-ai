# الخصوصية — X AI

اللي عمل X AI هو **يوسف (Youssef)**، وهو صاحب المشروع وإدارة الخدمة.

## تنبيه واضح للمستخدمين

إدارة خدمة X AI (صاحب المشروع والمشرفون اللي بيعينهم بنفسه) **قد تطلع
على حسابك ومحادثاتك وسجل استخدامك** لأغراض التشغيل والأمان والدعم.
ده بيحصل من لوحة إدارة (Owner Admin Dashboard) بتحقق سيرفر من الدور،
و**كل اطلاع وإجراء بيتسجل** في سجل تدقيق Audit Log (مين، دوره، امتى،
على مين، وليه عند عرض محتوى محادثة) من غير نسخ محتوى الرسائل أو كلمات
المرور في السجل. عرض محتوى أي محادثة محتاج سبب معلن قبل الفتح.

- مستخدم عادي ما يقدرش يشوف غير بياناته هو، وأي محاولة وصول للوحة
  الإدارة — حتى من الـAPI مباشرة — بتترفض وبتتسجل كتنبيه أمني للمالك.
- دور المالك ثابت من إعدادات السيرفر (`OWNER_EMAILS` الموثق من مزود
  الهوية / `OWNER_USER_IDS`) ومش بيتغير من اللوحة. المشرف بيعينه
  المالك بس وصلاحياته أقل: ما يقدرش يعين مشرفين ولا يقرأ سجل التدقيق
  ولا يعدل حساب المالك أو مشرف تاني.
- كلمات المرور محفوظة كـhashes بس ومش بتظهر للإدارة أبدًا.
- ما تشاركش في المحادثات أسرار ما تحبش إدارة الخدمة تشوفها.

نفس السياسة معلنة في التطبيق وعند إنشاء الحساب ومن `GET /api/privacy`.

## Privacy notice (English)

X AI service administration (the project owner, Youssef, and admins he
personally appoints) may access your account, conversations and usage
record for operation, security and support, through a server-verified
Owner Admin Dashboard. Every access and action is audit-logged
(who/role/when/target, plus a stated reason before viewing message
content), without copying message content or passwords into the log.
Regular users see only their own data; any dashboard access attempt,
including direct API calls, is refused and recorded as a security
alert for the owner. The owner role is fixed by server configuration
and cannot be changed from the panel; admins are owner-appointed with
strictly fewer permissions. Do not share secrets in chats that you do
not want service administration to see.
