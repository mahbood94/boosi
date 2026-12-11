# راهنمای کامل ساخت APK بورسک 0.6.4 با یک مخزن GitHub جدید

این بسته برای یک مخزن کاملاً جدید و خالی طراحی شده است. Workflowهای قدیمی لازم نیستند و نباید از مخزن قبلی کپی شوند.

## ۱. ساخت مخزن جدید

۱. وارد `https://github.com/new` شوید.
۲. نام `Boursek-Android-Native` را وارد کنید.
۳. گزینه **Private** را انتخاب کنید.
۴. هنگام ساخت مخزن، گزینه‌های Add a README، .gitignore و License را فعال نکنید؛ این بسته آن‌ها را دارد.
۵. مخزن را بسازید.

## ۲. بارگذاری کامل پروژه

روش مطمئن: GitHub Desktop

۱. GitHub Desktop را باز کنید و از **File → Clone repository** مخزن تازه را Clone کنید.
۲. ZIP همین بسته را روی رایانه Extract کنید.
۳. تمام محتویات پوشه پروژه را در ریشه پوشه Cloneشده کپی کنید؛ خود پوشه بالادستی را داخل مخزن کپی نکنید.
۴. پوشه مخفی `.github` باید در ریشه مخزن دیده شود. ساختار مهم:

```text
Boursek-Android-Native/
  .github/workflows/build-apk.yml
  app/build.gradle.kts
  app/src/main/AndroidManifest.xml
  app/src/main/java/ir/boursek/mobile/
  app/src/main/python/
  tests/
  build.gradle.kts
  settings.gradle.kts
  gradle.properties
  README.md
```

۵. در GitHub Desktop یک Commit با پیام `Boursek Android Native 0.6.4` ایجاد کنید.
۶. روی **Push origin** بزنید.

**مهم:** این بسته فقط یک Workflow دارد: `.github/workflows/build-apk.yml`. Workflow قدیمی از مخزن قبلی را کپی نکنید.

## ۳. امضای پایدار — پیش از اولین نصب APK

این مرحله را جدی بگیرید. اگر keystore ثابت تنظیم نشود، هر GitHub Runner یک کلید Debug موقت دارد و APKهای دو Build متفاوت ممکن است روی هم نصب نشوند.

روی رایانه‌ای که JDK نصب است، PowerShell را باز و اجرا کنید:

```powershell
keytool -genkeypair -v -storetype PKCS12 -keystore boursek-signing.p12 -alias boursek -keyalg RSA -keysize 2048 -validity 10000
```

رمزها را در محل امن نگه دارید. فایل `.p12` را Commit یا داخل ZIP قرار ندهید. یک نسخه پشتیبان آفلاین امن از keystore نگه دارید؛ از دست‌دادن آن، امکان به‌روزرسانی نصب‌های قبلی با همان امضا را از بین می‌برد.

مقدار Base64 فایل را کپی کنید:

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes(".\boursek-signing.p12")) | Set-Clipboard
```

در GitHub به **Settings → Secrets and variables → Actions → New repository secret** بروید و این چهار Secret را دقیقاً بسازید:

| Secret | مقدار |
|---|---|
| `BOURSEK_KEYSTORE_BASE64` | مقدار Base64 فایل p12 |
| `BOURSEK_STORE_PASSWORD` | رمز keystore |
| `BOURSEK_KEY_ALIAS` | `boursek` |
| `BOURSEK_KEY_PASSWORD` | رمز کلید |

هیچ‌یک از کلیدهای API بورس را به Secrets یا مخزن اضافه نکنید. فقط کلید امضای APK در این چهار Secret قرار می‌گیرد.

## ۴. اجرای Workflow

۱. در مخزن GitHub وارد **Actions** شوید.
۲. در ستون سمت چپ **Boursek Android Native 0.6.4 - Build APK** را انتخاب کنید.
۳. روی **Run workflow** و سپس دکمه سبز Run workflow بزنید. اولین Push به شاخه main نیز آن را خودکار اجرا می‌کند.
۴. Workflow ابتدا سورس Python و ۴۴ آزمون پروژه را اجرا می‌کند. سپس Android SDK، Gradle، کامپایل و اعتبار امضای APK را انجام می‌دهد.
۵. پس از موفقیت کامل، در پایین صفحه Summary بخش **Artifacts** ظاهر می‌شود. فایل `Boursek-Android-Native-0.6.4-debug` را دانلود و Extract کنید.
۶. فایل `Boursek-Android-Native-0.6.4-debug.apk` را روی گوشی نصب کنید. فایل `.sha256` برای کنترل صحت دانلود است.

## ۵. نصب و اولین اجرا

۱. APK را به گوشی Android منتقل کنید.
۲. در صورت درخواست Android، اجازه نصب از همان برنامه Files/مرورگر را فعال کنید.
۳. برنامه را اجرا کنید.
۴. کلید BRS را فقط در صفحه تنظیمات خود برنامه وارد کنید.
۵. ابتدا دریافت دستی AllSymbols را امتحان کنید؛ سپس وضعیت و زمان داده‌ها را کنترل کنید و پایش را فعال کنید.

## ۶. اگر ساخت قرمز شد

۱. اجرای قرمز را در Actions باز کنید.
۲. Job **Test, build and verify APK** را باز کنید.
۳. اولین Step قرمز را باز کنید.
۴. متن کامل خطا را از اولین پیام `e:` یا `* What went wrong` تا انتهای خطا ذخیره و ارسال کنید.
۵. اگر Build به مرحله آپلود گزارش خطا رسید، Artifact گزارش‌ها را نیز دانلود کنید.

## ۷. محدودیت‌های صریح

- این Workflow APK نسخه Debug می‌سازد؛ برای انتشار عمومی و Google Play نیاز به مسیر Release و امضای مناسب جداگانه است.
- Build سبز به‌تنهایی دسترسی شبکه گوشی به BRS یا عملکرد پایش در پس‌زمینه را اثبات نمی‌کند؛ این موارد باید روی گوشی واقعی آزمایش شوند.
- حذف برنامه می‌تواند دیتابیس خصوصی آن را پاک کند؛ پیش از حذف یا نصب مجدد، از داخل برنامه پشتیبان بگیرید.
- هرگز دیتابیس واقعی، کلید API، فایل keystore، رمزها یا فایل پشتیبان را در GitHub قرار ندهید.
