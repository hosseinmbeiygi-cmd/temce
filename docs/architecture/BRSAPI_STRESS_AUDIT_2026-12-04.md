# گزارش ممیزی BrsApi و آزمون‌های Stress TEMCE

تاریخ اجرا: ۱۴۰۵-۰۹-۱۳ / 2026-12-04  
محدوده: فایل‌های محلی `data/brsapi`، منطق `SmartScreenerV2` و `BacktestSimulator`  
وضعیت اتصال به DB: در این مرحله هیچ تزریقی انجام نشد؛ محیط مقصد برای import به‌طور صریح test-isolated تعیین نشده بود.

## ممیزی فایل‌های BrsApi

ماژول مستقل `jobs/audit_brsapi_ingestion.py` پیش از هرگونه تعامل با DB، فایل‌ها را تشخیص، اعتبارسنجی و در صورت درخواست در درخت جداگانه پاک‌سازی می‌کند. payload ناشناخته یا JSON خراب کپی نمی‌شود. برای NAV هر دو مقدار `psubtran` و `predtran` باید عددی، محدود و بزرگ‌تر از صفر باشند؛ برای candlestick سازگاری OHLC و حجم بررسی می‌شود؛ برای intraday قیمت، زمان، حجم و value؛ و برای AllSymbols وجود `l18`، `isin` و سلامت مقادیر orderbook پنج‌سطحی بررسی می‌شود.

نتیجه روی snapshot واقعی:

| مورد | مقدار |
|---|---:|
| فایل‌های بررسی‌شده | 11,624 |
| حجم ورودی | حدود 711MB |
| رکوردهای بررسی‌شده | 6,136,873 |
| رکوردهای معتبر | 6,136,603 |
| رکوردهای ردشده | 270 |
| فایل‌های ردشده کامل | 0 |
| NAV در این snapshot | 0 فایل |
| AllSymbols در این snapshot | 0 فایل |
| candlestick | 268 فایل، 199,282 رکورد معتبر، 270 رکورد ردشده |
| intraday | 11,342 فایل، 5,937,321 رکورد معتبر |
| manifest | 14 فایل معتبر |

کپی پاک‌شده در `data/brsapi_cleaned` ساخته شد. ممیزی مجدد همین خروجی نتیجه‌ی `11,624` فایل معتبر، `6,136,603` رکورد معتبر و `0` رکورد ردشده داشت.

نمونه خطاهای واقعی candlestick: `invalid_open` و `ohlc_inconsistent`. این رکوردها از خروجی پاک‌شده حذف شدند و داده‌ی خام دست‌نخورده باقی ماند.

شواهد:

- [audit_brsapi_report.json](/D:/temce/audit_brsapi_report.json)
- [audit_brsapi_cleaned_report.json](/D:/temce/audit_brsapi_cleaned_report.json)
- [audit_brsapi_ingestion.py](/D:/temce/jobs/audit_brsapi_ingestion.py)

## مسیر تزریق امن

ماژول `jobs/import_cleaned_brsapi.py` به‌صورت test-first اضافه شد. این مسیر:

- به‌صورت پیش‌فرض فقط plan می‌سازد و هیچ اتصال یا mutation دیتابیسی ندارد؛
- کندل‌های پاک‌شده را با کلید یکتای
  `(symbol, date, time, candle_type)` و `bulk_upsert` وارد می‌کند؛
- در هر اجرا commit نمی‌کند و transaction را به caller واگذار می‌کند؛
- manifestها را نادیده می‌گیرد؛
- معاملات درون‌روز را با `source_key` پایدار بر اساس نماد، تاریخ شمسی و شماره
  ردیف وارد می‌کند؛ migration افزایشی `0142_intraday_source_key.py` ستون
  nullable و unique index را اضافه می‌کند و رکوردهای legacy را تغییر نمی‌دهد.
- مسیر اجرا همچنان فقط با target صریح `isolated` مجاز است و در محیطی که migration
  `0142` اعمال نشده باشد نباید اجرا شود.

plan روی snapshot پاک‌شده، بر اساس گزارش ممیزی، شامل ۲۶۸ فایل کندل و ۱۹۹٬۲۸۲
ردیف کندل، و ۱۱٬۳۴۲ فایل intraday و ۵٬۹۳۷٬۳۲۱ ردیف intraday است. تست‌های
قرارداد importer و migration موفق شدند. اجرای import روی دیتابیس انجام نشد،
چون محیط مقصد به‌عنوان test-isolated تعیین نشده است؛ این توقف عمدی و مطابق
سیاست ایمنی است.

## آزمون غربالگر ۵۰۰۰ سناریویی

آزمون `tests/stress/test_smart_screener_5000.py` با ورودی‌های deterministic و آفلاین
روی کل `261` template واقعی دارای حداقل ۶۰ کندل از
`data/brsapi_cleaned/tsetmc-fund-candlestick` اجرا شد.
سناریوها شامل تاریخچه کوتاه/کامل، حجم و ارزش واقعی، فیلتر حجم، و وضعیت‌های فعال و
`ممنوع-متوقف` بودند. نبود این dataset اکنون fail-closed است و به داده‌ی ساختگی
برنمی‌گردد.

نتیجه: `5,000 passed / 0 failed`؛ در اجرای نهایی مشترک با suite بک‌تست، هر دو
آزمون در مجموع `2 passed` در `35.57s` اجرا شدند.

در این مسیر، تست قرمز نشان داد نماد متوقف می‌توانست از `batch_analyze` عبور کند. اصلاح مرکزی در `services/smart_screener_v2.py` انجام شد تا وضعیت‌های توقف/تعلیق فارسی و انگلیسی از فرصت معاملاتی حذف شوند. suite موجود screener پس از اصلاح `23 passed` شد.

خروجی کامل:

- [screener_5000_results.json](/D:/temce/artifacts/stress/screener_5000_results.json)

## آزمون بک‌تست ۵۰۰۰ سناریویی

آزمون `tests/stress/test_backtest_engine_5000.py` روی `BacktestSimulator` واقعی و
۲۰ کندل آخر کل `268` template روزانه‌ی معتبر BrsApi اجرا شد. سناریوها با سه profile آزمونِ ارائه‌شده
در درخواست چرخش داده شدند: سهام `0.0125`، صندوق طلا `0.0015` و اختیار `0.00103`.
این نرخ‌ها در این گزارش «پروفایل آزمون ورودی کاربر» هستند و تأیید مقرراتی یا نرخ
رسمی بازار تلقی نمی‌شوند؛ خود snapshot موجود، داده‌ی تاریخی زنجیره اختیار یا
فیوچر بورس کالا ندارد.

برای هر سناریو این موارد کنترل شد:

- تعداد و جهت fillهای round-trip؛
- `final_capital = initial_capital + gross_pnl - commissions`؛
- محدود بودن win rate به `[0, 1]`؛
- نامنفی بودن max drawdown؛
- برابری تصمیم‌های prefix با همان ۱۲ کندل ابتدایی برای کنترل عدم وابستگی تصمیم به کندل‌های آینده.

نتیجه: `5,000 passed / 0 failed`؛ در اجرای نهایی مشترک با suite غربالگر، هر دو
آزمون در مجموع `2 passed` در `35.57s` اجرا شدند.

خروجی کامل:

- [backtest_5000_audit_results.json](/D:/temce/artifacts/stress/backtest_5000_audit_results.json)

این stress suite اکنون از کندل‌های تاریخی پاک‌شده‌ی BrsApi استفاده می‌کند، اما
هنوز replay کامل و مستقلِ بورس تهران، فرابورس، بورس کالا، زنجیره اختیار و فیوچر
نیست؛ تکرار ۵۰۰۰ سناریو روی templateهای روزانه، جایگزین benchmark رسمی چندبازاری
نمی‌شود.

## تست‌های جدید و اصلاحات

- تست‌های ممیزی داده: `3 passed`.
- قرارداد loader داده‌ی تاریخی پاک‌شده: `2 passed`؛ نبود fixture با `FileNotFoundError`
  fail-closed می‌شود و fallback synthetic وجود ندارد.
- تست سرویس بک‌تست با loader ایزوله: `15 passed`. تست قبلی به دیتابیس توسعه وابسته بود و وجود ۴۶۰ کندل باعث false failure می‌شد؛ اکنون unit test داده‌ی خالی را صریحاً mock می‌کند.
- قرارداد importer پاک‌شده، migration و sync replay: `43 passed` در اجرای
  رگرسیون متمرکز؛ مسیر import فقط با target صریح `isolated` مجاز است.
- ایزوله‌سازی نتایج اسکن اندیکاتورها: `5 passed`؛ registry اسکنر به‌ازای مالک
  جداست، درج نتیجه `user_id` و نوع `indicator` را ثبت می‌کند و خواندن نتایج
  با هویت کاربر فیلتر می‌شود. migration افزایشی `0147` فقط به‌صورت schema-only
  بررسی شده و رکوردهای legacy بدون مالک backfill نشده‌اند.
- ایزوله‌سازی ML: `24 passed` در تست‌های مدل، repository، registry و endpoint؛
  migration افزایشی `0148` برای runهای آموزش و predictionها تولید شد.
  migration افزایشی `0149` نیز owner اختیاری مدل registry را اضافه کرد و رکوردهای
  NULL را به‌عنوان public/system نگه داشت.
- گزارش بک‌تست: `2 passed`؛ `ReportService` شناسهٔ گزارش را با owner فعلی به
  `BacktestRepository` می‌دهد و مسیر cross-tenant با همان قرارداد 404/عدم‌یافتن
  بسته می‌ماند.
- Tabdeal: مسیر integration به دلیل credential و جداول بدون owner فعلاً فقط
  برای admin mount شده است؛ تست گیت و تصمیم‌های روتر `10 passed` شدند. این
  راهکار برای استفادهٔ خصوصی مناسب است و tenant isolation واقعی Tabdeal را
  برای SaaS عمومی جایگزین نمی‌کند.
- artifactهای ML: مسیر filesystem آموزش/استنتاج به namespace هش‌شدهٔ owner منتقل
  شد و بارگذاری registry برای مسیر مالک دیگر رد می‌شود؛ loaderهای حافظه‌ای نیز
  به‌ازای owner جدا هستند. رگرسیون مربوط `63 passed` شد. read/filter رکوردهای
  DB registry نیز owner/public شده و repository write/delete برای owner احراز‌شده
  scope دارد؛ lifecycle approval/drift/promotion هنوز کامل نیست.
- frontend: Vitest با `88` فایل و `699` تست سبز؛ `npm run lint` با `0` خطا و
  `137` هشدار؛ `npm run build` با TypeScript و تولید `148` صفحه سبز.
- browser smoke با Chromium اجرا شد؛ login با HTTP 200 و بدون `pageerror` پاسخ
  داد، اما نبود backend روی پورت 8000 باعث پاسخ 500 برای refresh و timeout health
  شد. این تست، E2E سالم با سرویس‌های واقعی محسوب نمی‌شود.
  خروجی: [frontend_smoke_results.json](/D:/temce/artifacts/browser/frontend_smoke_results.json).
- اصلاح حذف نمادهای متوقف از خروجی فرصت‌های screener.
- اصلاح گیت زمانی بازار تهران: پیش‌گشایش `08:45–09:00` از بازار قابل‌معامله جدا شد و
  پیش‌فرض Alert Engine/refresh اکنون fail-closed است؛ تست رگرسیون این مسیر اضافه شد.
- تقویم موجود فقط یک placeholder با `verified=false` است؛ گیت تصمیم در نبود
  تقویم رسمیِ versioned، `UNKNOWN` برمی‌گرداند و گیت sync بسته می‌ماند.
- lint کل درخت محصول، compile و `git diff --check`: موفق؛ Ruff snapshotهای
  baseline و audit آرشیوی را طبق تنظیمات مستندشده وارد gate محصول نمی‌کند.

## آزمون رگرسیون متمرکز پس از اصلاحات

پس از اصلاحات آخرین دور، قراردادهای ممیزی/importer/migration/sync، loader
fixture و schema-only probe با تست‌های متمرکز سبز شدند؛ اجرای نهایی مرتبط
`115 passed` برای مسیرهای owner-scope/ML/AllSymbols و routeهای مربوطه تأیید شد.
اجرای متمرکز stressها `2 passed` در `35.57s` بود. آخرین کل unit suite با
`8,137 passed, 15 skipped, 215 deselected, 21 warnings` در `282.49s` سبز شد.
طول اجرای آن عمدتاً از سناریوهای سهمیه و burst با ساعت مجازی می‌آید؛ این موضوع
به‌عنوان شکست یا توقف تست ثبت نشده است. این اجراها بدون شکست متمرکز بودند و
شواهد به همین محیط کاری محدود است.

این نتیجه، اجرای کامل کل تست‌های مخزن یا تأیید اتصال‌های خارجی را ادعا نمی‌کند.

## محدودیت‌ها و رأی انتشار

این تغییرات برای مرحله‌ی پاک‌سازی آفلاین و ارزیابی deterministic آماده‌اند، اما هنوز موارد زیر انجام نشده‌اند:

1. import به PostgreSQL اجرا نشده چون DB هدف به‌عنوان محیط تست ایزوله معرفی نشده است؛ اجرای آن باید پس از اعمال `0142` و `0143` با mapping/upsert مشخص و تأیید محیط انجام شود.
   `alembic check` روی DB فعلی نیز با `Target database is not up to date` متوقف شد؛ head=`0149` و current=`0140` ثبت شده است. اجرای offline کل زنجیره در `0001` به نبود bind/Timescale متوقف می‌شود. حالت صریح و غیرقابل‌اجرای `-x schema_only=1` برای بازه‌ی `0140:0149` با موفقیت SQLهای `0141` تا `0149` را برای بازبینی متنی تولید کرد؛ هیچ migrationای اجرا نشده است.
   Docker daemon نیز در این محیط در دسترس نبود؛ بنابراین API/PostgreSQL/Redis ایزوله برای E2E بالا نیامدند.
2. plan-only importer روی کل cleaned snapshot دوباره اجرا شد و دقیقاً `268` فایل
   candlestick/`199,282` ردیف و `11,342` فایل intraday/`5,937,321` ردیف را
   اعتبارسنجی کرد؛ مجموع `6,136,603` ردیف با گزارش audit پاک‌شده برابر است.
   این اجرا فقط خواندنی بود و هیچ DB write انجام نشد. در snapshot فعلی NAV و
   AllSymbols وجود ندارند؛ کیفیت آن دو حوزه از این داده‌ها قابل تأیید نیست.
3. تست‌های Vitest و build تولیدی frontend سبز هستند؛ browser smoke به علت نبود
   API محلی کامل، با خطای dependency اجرا شد و E2E سالم یا replay روی فید زنده
   ادعا نمی‌شود. اسکریپت smoke در
   `tests/browser/test_frontend_smoke.py` قابل تکرار است.
4. lint درخت محصول و type-check رسمی mypy روی `775` فایل سبز هستند؛ snapshotهای
   قدیمی و audit/de03 همچنان به‌عنوان شواهد آرشیوی حفظ شده‌اند و در lint محصولی
   وارد نمی‌شوند.
5. stressها داده‌ی تولیدشده دارند، نه replay تاریخی رسمی و versioned.
6. جداول و credentialهای Tabdeal هنوز tenant-scoped نیستند؛ دسترسی کاربران
   عادی عمداً بسته است و پیش از بتای عمومی باید namespace/credential isolation
   و migration افزایشی آن طراحی و آزموده شود.

رأی: **No-Go برای انتشار عمومی یا اعلام آمادگی کامل بازار واقعی.**  
وضعیت استفاده خصوصی: **مشروط**؛ خروجی پاک‌شده و دو stress suite آماده‌اند، اما import باید ابتدا در DB تست ایزوله انجام و سپس با شمارش/کلیدهای upsert و rollback drill تأیید شود.

