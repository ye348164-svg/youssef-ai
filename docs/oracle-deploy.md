# النشر على Oracle Cloud Always Free

العقل على سيرفر Oracle (Ampere A1 ARM64، Always Free)، والبيانات على
Supabase. الملفات دي **جاهزية نشر** — لم يُنشر شيء فعليًا بعد، وحساب
Oracle وتحقق الهوية/البطاقة على صاحب المشروع.

## الخطوات

1. اعمل حساب Oracle Cloud واختار منطقة أساسية قريبة من مصر
   (تغييرها بعدين صعب). اعمل VM من نوع Ampere A1 ضمن حدود Always
   Free الحالية (2 OCPU / 12GB إجمالًا) بصورة Ubuntu.
2. في Oracle Console: الشبكة ← Security List / NSG: اسمح بدخول
   TCP 80 و443 (و22 للإدارة من IP بتاعك بس).
3. على الـVM: انسخ المشروع، وبعدين:
   `bash deploy/oracle/setup-oracle.sh`
   (بيثبت Docker، بيفتح فايروول الجهاز، وبيعمل `.env` لو مش موجود.)
4. املأ `.env`: `DOMAIN` (دومين بيشاور على الـVM)، مفاتيح Supabase،
   `OWNER_EMAILS`، ومزود الموديل. الملف صلاحياته 600 ومش بيترفع Git.
5. شغّل:
   `docker compose -f deploy/oracle/docker-compose.oracle.yml up -d --build`
   الصورة `python:3.12-slim` لها بناء ARM64 رسمي، وffmpeg من حزم
   Debian ARM64 — مفيش اعتماد x86.
6. اتحقق: `curl -s http://127.0.0.1:8000/api/health` وبعدين افتح
   الدومين (Caddy بيجيب شهادة HTTPS تلقائيًا).

## تشغيل وصيانة

- البيانات المحلية (SQLite + workspaces) على volume اسمه
  `youssef-data`؛ حسابات وبيانات Supabase بره السيرفر أصلًا.
- نسخة احتياطية: `docker run --rm -v youssef-data:/data -v $PWD:/backup alpine tar czf /backup/youssef-data.tgz -C /data .`
- سيرفر Always Free الخامل جدًا 7 أيام ممكن يتشال؛ الاستخدام
  المنتظم وفحص الصحة بيخلوه نشط. ما تعملش حركة وهمية مخالفة
  لشروط Oracle.
- تحديث: `git pull` ثم إعادة `docker compose ... up -d --build`.
