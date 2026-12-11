# تغییرات نسخه 0.6.4 — اصلاح ساخت APK

این نسخه، قابلیت‌های API و DataCore نسخه 0.6.3 را حفظ می‌کند و خطای واقعی کامپایل Kotlin را که در GitHub Actions مشاهده شد اصلاح می‌کند.

- مهاجرت `kotlinOptions.jvmTarget` به Kotlin typed `compilerOptions` DSL با JVM 17.
- Gradle 8.14.4 برای سازگاری با Kotlin Gradle Plugin جدیدتر.
- حذف Workflowهای موازی/قدیمی از بسته؛ فقط یک Workflow ساخت در مخزن جدید باقی می‌ماند.
- خاموش‌کردن Gradle Actions Cache در build برای جلوگیری از اختلال cache service.
- ارتقای اکشن‌های GitHub به نسل‌های Node 24.
- بررسی امضای APK و محاسبه SHA-256 پس از ساخت.
- به‌روزرسانی versionName به 0.6.4 و versionCode به 64.

توجه: این تغییرات هنوز APK را در محیط GitHub کامپایل نکرده‌اند؛ نتیجه Build واقعی باید از اجرای Actions تأیید شود.
