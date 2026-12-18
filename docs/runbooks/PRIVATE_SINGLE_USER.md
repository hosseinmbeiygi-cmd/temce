# راه‌اندازی امن TEMCE برای استفادهٔ تک‌کاربره

این runbook برای محیط محلی یا ایزولهٔ یک کاربر است. این حالت برای تحلیل و
paper trading مناسب است و به‌معنی آماده‌بودن برای انتشار عمومی یا ارسال سفارش
واقعی نیست.

قالب قابل‌کپیِ بدون credential واقعی در
`docs/runbooks/PRIVATE_SINGLE_USER.env.example` قرار دارد. آن را به `.env`
تبدیل کنید و فقط placeholderهای زاویه‌دار را با مقادیر محلی جایگزین کنید.

## تنظیمات لازم

مقادیر را فقط در `.env` محلی یا secret store محیط قرار دهید؛ مقدار کلیدها را
در کد، گزارش یا log ننویسید:

```dotenv
ENV=development
PRIVATE_MODE=true
AUTH_DISABLED=false
REGISTRATION_OPEN=false
SECRET_KEY=<کلید تصادفی و ثابت برای امضای نشست‌ها>
BRSAPI_ENABLED=true
BRSAPI_API_KEY=<کلید واقعی حساب BrsApi>
# Conservative free-plan defaults used by the current application config.
# Change only after verifying the actual provider contract for this account.
BRSAPI_GLOBAL_DAILY_LIMIT=1500
BRSAPI_GLOBAL_5MIN_LIMIT=300
BRSAPI_FAIL_FAST_ON_DAILY_EXHAUSTED=true
BRSAPI_VERIFY_SSL=true
```

برای اجرای Compose محلی، این اسرار غیرقابل‌انتشار نیز باید فقط در `.env`
وجود داشته باشند؛ Compose آن‌ها را به سرویس‌های لازم تزریق می‌کند و imageها
خودشان `.env` را حمل نمی‌کنند:

```dotenv
DEV_POSTGRES_PASSWORD=<رمز محلی PostgreSQL>
DEV_REDIS_PASSWORD=<رمز محلی Redis>
DEV_JOB_QUEUE_TOKEN=<توکن تصادفی صف کار>
GOLD_API_TOKEN_SALT=<salt تصادفی توکن GoldDesk>
```

مقدار `SECRET_KEY` باید بین API، worker و scheduler یکسان و غیرقابل‌حدس باشد؛
از مقدار پیش‌فرض یا نمونه‌ای استفاده نکنید. این مقادیر در گزارش‌ها و خروجی
`docker compose config` منتشر نشوند.

`PRIVATE_MODE=true` فقط entitlement تجاری و مصرف quota محصول را عبور می‌دهد؛
احراز هویت، tenant context، deny صریح، ثبت audit و محدودیت‌های provider را
خاموش نمی‌کند. `AUTH_DISABLED` نباید برای این حالت فعال شود.

نام دیتابیس عمومی یا توسعه‌ای مثل `my_first_db` و `postgres` به‌صورت پیش‌فرض
در preflight رد می‌شود. اگر همین دیتابیس واقعاً متعلق به محیط خصوصی و ایزولهٔ
شماست و فعلاً امکان تغییر نام آن وجود ندارد، باید این تأیید صریح را فقط در
`.env` همان محیط اضافه کنید؛ مقدار نام باید دقیقاً با بخش پایانی
`DATABASE_URL` برابر باشد:

```dotenv
TEMCE_PRIVATE_DATABASE_NAME=my_first_db
TEMCE_PRIVATE_DATABASE_CONFIRMED=true
```

این گزینه فقط گیت پیکربندی را باز می‌کند و جایگزین جداسازی واقعی، backup یا
تأیید دسترسی دیتابیس نیست. برای دیتابیس تازه، ترجیح همچنان نام اختصاصی مانند
`tse_quant_private` است و نیازی به این تأیید ندارد.

برای ساخت اولین حساب، `REGISTRATION_OPEN=true` را فقط در محیط محلی و برای همان
ثبت اولیه فعال کنید؛ پس از ورود اولین حساب admin، آن را به `false` برگردانید و
preflight را دوباره اجرا کنید. ثبت‌نام باز در استفادهٔ تک‌کاربره قابل‌قبول نیست.

در اجرای Docker محلی، API عمداً scheduler داخلی را خاموش می‌کند و سرویس
`scheduler` جداگانه jobهای همگام‌سازی، integrity و post-market را اجرا می‌کند.
سرویس‌های API، worker، scheduler و ingestion همگی تنظیمات BrsApi را از محیط
می‌گیرند؛ مقدار پیش‌فرض `BRSAPI_ENABLED=false` است و برای دریافت زنده باید
اپراتور در محیط خصوصی آن را همراه کلید معتبر فعال کند.

## مرز استفاده از BrsApi

کلید فقط از `BRSAPI_API_KEY` خوانده می‌شود. همهٔ درخواست‌ها باید از
`BrsApiClient` عبور کنند تا cache، retry محدود، circuit breaker، نرخ‌گذار،
بودجهٔ روزانه و kill-switch اعمال شود. برای جلوگیری از مصرف بی‌دلیل:

- دادهٔ موجود در cache یا دیتابیس را بر درخواست زنده مقدم کنید.
- پس از خطای 302، 402، 429 یا `provider_blocked`، درخواست را تکرار نکنید؛
  governor باید در وضعیت توقف بماند.
- سقف ۱۰٬۰۰۰ مقدار پیکربندی است، نه تضمین قرارداد provider؛ مقدار واقعی پلن
  حساب باید با پنل provider تطبیق داده شود.
- مسیر Codal در رجیستری فعلی `/Codal/v2/Announcement.php` است. قبل از تغییر به
  `/Codal/Announcement.php` باید پاسخ و قرارداد provider با یک probe مجاز
  تأیید شود.

## کنترل داده و بازار تهران

دادهٔ خام را مستقیماً وارد تحلیل نکنید. ابتدا audit/clean اجرا شود و فقط
`data/brsapi_cleaned` برای import مجاز است. رکوردهای ناقص OHLC، NAV بدون ارزش
مالی و دادهٔ دارای provenance نامشخص باید رد شوند. jobهای حساس بازار در وضعیت
`UNKNOWN` یا تقویم تأییدنشده باید متوقف بمانند.

## معیار توقف فوری

استفاده را متوقف کنید و به DB-only mode بروید اگر هرکدام رخ داد:

- کلید provider خطای 401/403/402/302/429 داد؛
- governor یا Redis/file budget وضعیت قابل اعتماد ندارد؛
- دادهٔ بازار stale، نامتوالی یا فاقد provenance شد؛
- migration دیتابیس با `alembic check` ناسازگار است؛
- تقویم تهران یا وضعیت بازار `UNKNOWN` است؛
- نتیجهٔ سیگنال شواهد خارج‌نمونهٔ کافی برای آستانهٔ ۷۰٪ ندارد.

## پیش از استفادهٔ روزانه

1. گیت preflight فقط‌خواندنی را از ریشهٔ مخزن اجرا کنید:

   ```powershell
   make private-preflight
   ```

   در ویندوزهایی که `make` نصب نیست، معادل مستقیم آن را اجرا کنید:

   ```powershell
   python scripts/private_single_user_preflight.py --require-live-provider
   ```

   در صورت استفادهٔ عمدی از DB-only، گزینهٔ `--require-live-provider` را حذف
   کنید؛ هشدار DB-only همچنان باید در خروجی باقی بماند.
   این بررسی همچنین placeholder بودن `SECRET_KEY`، salt توکن GoldDesk و توکن
   صف worker را رد می‌کند.
2. health/readiness و وضعیت budget را بررسی کنید.
3. audit داده و freshness را بررسی کنید.
4. فقط سیگنال‌هایی را معتبر بدانید که snapshot سروری، کندل تأییدشده، برنامهٔ
   معامله و شواهد دقت لازم را دارند.
5. در پایان روز backup و integrity check را اجرا و نتیجه را نگه‌داری کنید.
6. تا زمان فراهم‌شدن محیط PostgreSQL/Redis ایزوله، migration یا restore واقعی
   را روی دیتابیس نامشخص اجرا نکنید.

## پیش‌نمایش migration بدون اجرا

برای بازبینی SQL migrationهای pending، فقط از renderer صریح schema-only استفاده
کنید؛ این دستور به دیتابیس متصل نمی‌شود و SQL خروجی نباید مستقیماً اجرا شود:

```powershell
python -m alembic -x schema_only=1 upgrade 0164:head --sql
```

در این مخزن، اجرای معمول `alembic upgrade ... --sql` ممکن است در migrationهای
قدیمی که inspector زنده را فراخوانی می‌کنند متوقف شود. این موضوع با
schema-only رفع می‌شود، اما همچنان جایگزین اجرای migration روی دیتابیس ایزوله
و تأییدشده نیست.

## وضعیت راستی‌آزمایی فعلی

در آخرین بررسی فقط‌خواندنی، `alembic current` روی `0164` و `alembic heads` روی
`0194_instrument_scope_columns` بود. preview صریح schema-only با موفقیت تا
head رسید و ۴۰۲۲ خط SQL تولید کرد، اما هیچ‌یک از آن خطوط اجرا نشده‌اند. پیش از هر اجرای
واقعی، اپراتور باید به‌ترتیب زیر در یک دیتابیس ایزوله اقدام کند:

1. `TEMCE_PRIVATE_DATABASE_NAME` و `TEMCE_PRIVATE_DATABASE_CONFIRMED=true` را
   فقط برای همان دیتابیس تنظیم و `make private-preflight` را اجرا کند.
2. backup قابل‌بازیابی همان محیط را تهیه و شناسه‌ی محیط/دیتابیس را ثبت کند.
3. preview را بازبینی و سپس migration را با فرمان مصوب محیط ایزوله اجرا کند؛
   اجرای آن روی دیتابیس فعلیِ تأییدنشده مجاز نیست. هدف `make migrate` اکنون از
   runner محافظت‌شده استفاده می‌کند و اگر preflight یا تأیید صریح شکست بخورد،
   پیش از اجرای Alembic متوقف می‌شود؛ اجرای مستقیم `alembic upgrade head` در
   محیط نامشخص انجام نشود.
4. `alembic check`، ممیزی schema و تست‌های tenant/data را پس از اجرا دوباره
   اجرا کند؛ در صورت شکست، سرویس را در DB-only نگه دارد.
