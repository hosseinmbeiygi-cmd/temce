# گزارش پیگیری پایداری عملیاتی — ۱۴۰۵/۰۹/۱۳

این فایل گزارش پیگیری جدید است و گزارش‌های baseline را بازنویسی نمی‌کند.

## مورد تکمیل‌شده: کنترل تمامیت پس از بازار

ماژول `jobs/post_market_integrity.py` یک audit فقط‌خواندنی و بدون repair ارائه
می‌کند. برای رکوردهای روزانه‌ی OHLCV موارد زیر را گزارش می‌کند:

- رکورد تکراری بر اساس نماد و تاریخ؛
- تاریخ نامعتبر و فاصله‌ی زمانی بزرگ‌تر از آستانه‌ی محافظه‌کارانه؛
- قیمت صفر/منفی، حجم منفی و ترتیب نامعتبر OHLC؛
- جهش قیمت نسبت به `previous_close` با دامنه‌ی بازار؛
- حذف نشدن جهش در روز اقدام شرکتی، مگر اینکه رکورد صریحاً آن را اعلام کند.

اسکریپت `scripts/post_market_integrity.py` فقط جدول
`brsapi_historical_daily` را می‌خواند، گزارش JSON می‌نویسد و در صورت وجود
ناهنجاری با exit code غیرصفر خارج می‌شود. هیچ `INSERT`، `UPDATE`، repair یا
forward-fill انجام نمی‌شود.

## شواهد تست

- تست‌های قرارداد checker: `3 passed`؛
- تست CLI و خروجی JSON: `2 passed`؛
- مجموع focused regression checker/CLI: `5 passed`؛
- focused regression جدید برای job/scheduler/durable gap/sync: `51 passed` در `8.02s`؛
- focused regression backup/scheduler: `17 passed`؛
- اجرای تازه‌ی کل `tests/unit`: `8,137 passed, 15 skipped, 215 deselected, 21 warnings`
  در `282.49s`؛ طول اجرای آن عمدتاً از سناریوهای سهمیه و burst با ساعت مجازی
  می‌آید و خلاصه‌ی اجرای تأییدشده در manifest ممیزی ثبت شد؛
- Ruff روی کل درخت: موفق؛ type-check رسمی Makefile با mypy روی `775` فایل نیز
  بدون خطا بود.

## سخت‌سازی health و readiness

قرارداد `/api/v1/health/live` فقط زنده‌بودن process را بررسی می‌کند و به
PostgreSQL/Redis وابسته نیست. قرارداد `/api/v1/health/ready` در قطع هرکدام از
این وابستگی‌ها با `503` و وضعیت `not_ready` fail-closed می‌شود. برای جلوگیری از
نشت جزئیات اتصال، readiness و `full_health` فقط نام نوع استثنا را لاگ می‌کنند؛
متن خام exception، token یا URL اتصال وارد log و پاسخ HTTP نمی‌شود. چهار تست
قرارداد این مسیرها را پوشش می‌دهند.

اجرای audit روی دیتابیس واقعی در این مرحله انجام نشده است، چون محیط مجاز و
ایزوله‌ی PostgreSQL برای این نشست فراهم نیست. بنابراین وضعیت داده‌ی فعلی
دیتابیس از این گزارش استنباط نمی‌شود.

## موارد هنوز ناقص

- ثبت پایدار gap اکنون با migration افزایشی `0143`، خواندن fail-closed در Alert
  Engine و lifecycle writer (`open → healing → healed`) قرارداد دارد؛ اتصال
  آن به worker واقعیِ historical catch-up و اجرای staging هنوز باقی است؛
- تقویم رسمی versioned تهران نصب نشده و gate حساس همچنان fail-closed است؛
- `PostMarketIntegrityJob` اکنون در scheduler برای ساعت ۱۵:۰۰ تهران و
  `PostMarketBackupJob` برای ۱۵:۳۰ ثبت شده‌اند؛ backup فقط با
  `TEMCE_BACKUP_ENABLED=true` فعال می‌شود و اجرای آن روی DB ایزوله/staging،
  verify archive و retention واقعی هنوز انجام نشده است؛
- restore drill، feed replay منبع‌دار و browser E2E با سرویس‌های ایزوله هنوز
  اجرا نشده‌اند.
- اجرای type-check با `mypy .` به‌دلیل اسکن پوشه‌های آرشیوی، virtualenv و
  snapshotهای خارج از scope، هزاران خطای نامرتبط تولید کرد و معیار رسمی نیست؛
  دستور تعریف‌شده‌ی Makefile اجرا شد و سبز بود.

## قرارداد جدید: تعلیق سیگنال هنگام شکاف داده

`services/data_gap_reconciliation.py` اکنون تشخیص فاصله‌ی اثبات‌شده بین آخرین
تیک معتبر و بازگشت منبع، و یک `DataGapGate` fail-closed دارد. قطع منبع، اتصال
مجدد یا دریافت یک تیک جدید به‌تنهایی قفل را باز نمی‌کند؛ فقط اعلام صریحِ
`mark_healed` تا مرز بازسازی‌شده اجازه‌ی ادامه می‌دهد. نبودن آخرین تیک نیز به
جای حدس‌زدن زمان، با وضعیت `unknown` مسدود می‌ماند.

قرارداد تصمیم Alert Engine نیز `data_gap_suspended` را به‌عنوان گیت قطعی
می‌شناسد و در این حالت `insufficient_data` و بدون entry برمی‌گرداند. تست‌های
چرخه‌ی قطع/بازگشت/ترمیم و تست تصمیم در مجموع `14 passed` شدند.

برای استفاده‌ی چند worker و پس از restart، وضعیت اکنون به جدول gap با
`status`/`resumed_at`/`healed_through` نسخه‌دار متصل شده است. migration `0143`
عمداً فقط ساخته و تست شده و روی DB اجرا نشده؛ بنابراین صحت end-to-end آن در
staging و اتصال به worker catch-up هنوز مجوز Go برای بتای عمومی ندارد.

خطاهای provider در `BrsApiSyncService` نیز، وقتی درخواست نماددار باشد، اکنون
یک رکورد `open` در `data_gaps` ثبت می‌کنند. اگر schema جدید در محیط موجود نباشد
ثبت gap به‌صورت best-effort شکست می‌خورد، اما خطای اصلی provider پنهان نمی‌شود
و sync همچنان ناموفق/fail-closed گزارش می‌شود.

تست‌های قرارداد durable gap، lifecycle writer، خواندن آخرین رکورد بین spellingهای
نماد، ثبت شکست fallback، اتصال collect به تصمیم و scheduler در focused run جدید
`51 passed` شدند؛ تغییرات
مربوط به status فقط در migration جدید `0143` هستند و هیچ backfill یا حدس تاریخی
انجام نشده است.

رویه‌ی staging، بررسی schema، چرخه‌ی `open/healing/healed` و آزمون restart در
[DATA_GAP_RECONCILIATION.md](/D:/temce/docs/runbooks/DATA_GAP_RECONCILIATION.md)
ثبت شده است.

`alembic heads` اکنون `0146 (head)` را نشان می‌دهد. اجرای offline زنجیره تا
`0146` در این محیط به علت ناسازگاری قدیمی migration `0001` با نبود bind/Timescale
در حالت offline متوقف شد؛ این نتیجه به‌عنوان failure ابزار migration ثبت شد و
هیچ migrationای اجرا نشد. قرارداد migrationهای افزایشی `0143` تا `0146` با
تست‌های SQL/مدل و reversible بودن تأیید شده است.

## تکمیل owner scope در مسیرهای معاملاتی

در این دور، routeهای paper trading به `get_current_user` منتقل شدند و route
`auto-close` به نقش admin محدود شد. trade و equity با `user_id` فیلتر می‌شوند؛
ردیف‌های legacy با مالک تهی در مسیر کاربر نمایش داده نمی‌شوند. migrationهای
`0144` برای equity، `0145` برای compare history و `0146` برای پوزیشن‌های آتی طلا
فقط افزایشی هستند و هیچ backfill حدسی انجام نشده است.

repository بک‌تست نیز owner را از `created_by` می‌گیرد و `get/list/result` را
برای همان مالک محدود می‌کند؛ fallback حافظه همین قاعده را رعایت می‌کند. focused
regressionهای این دور شامل paper API/service/migration، backtest repository/router
و gold position service/migration سبز شدند.
