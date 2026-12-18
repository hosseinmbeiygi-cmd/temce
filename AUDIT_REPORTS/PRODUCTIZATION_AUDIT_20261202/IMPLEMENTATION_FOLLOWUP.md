# Implementation Follow-up — 2026-12-02

این فایل نتیجه‌ی اجرای بعد از snapshot ممیزی اولیه است. `REPORT.md` و
`FINDINGS-DETAIL.md` شواهد baseline را نگه می‌دارند و عمداً بازنویسی نشده‌اند.

## اجراشده

- لایه‌ی tenant/entitlement در `product_platform/` اضافه شد؛ JWT اکنون
  `tenant_id` دارد و membership فعال پیش از ساخت `TenantContext` بررسی می‌شود.
- مدل‌ها و migration `0134` برای tenant، membership، plan، entitlement،
  subscription، grant، API key، billing event و economic-calendar subscription
  اضافه شد.
- subscription تقویم اقتصادی از حافظه‌ی process به persistence با scope هم‌زمان
  tenant و user منتقل شد.
- Chat دیگر `user_id` ارسالی client را منبع هویت نمی‌پذیرد.
- `EntitlementSnapshot` اکنون quota plan را نگه می‌دارد.
- `RedisUsageStore` با Lua atomic، idempotency بر اساس `operation_id` و
  fail-closed در قطعی Redis اضافه شد.
- dependencyهای `require_capability` و `require_quota` آماده شدند و ساخت
  subscription تقویم اقتصادی از quota `alerts.basic` استفاده می‌کند.
- DE-03 برای بازار سهام تهران اعمال شد: `OPEN` اجازه‌ی عبور می‌دهد، `CLOSED`
  و `UNKNOWN` در Gate 10 مسدود می‌شوند؛ crypto و marketهای غیر TSE با ساعت تهران
  قضاوت نمی‌شوند.
- پچ اصلی `DE-03-market-status.patch` اعمال نشده است؛ منطق معادل با تست مستقل
  در فایل‌های واقعی پیاده شد.

## شواهد تازه

- تست‌های scoped محصول، tenancy، ownership، quota و DE-03: `126 passed`.
- تست‌های auth bootstrap پس از سازگارکردن test-double قدیمی: `3 passed`.
- router/auth coverage و platform migration/ownership: `27 passed, 1 warning`.
- Ruff و `py_compile` روی فایل‌های تغییرکرده: بدون خطا.
- تست‌های نهایی قرارداد quote/trade و import: `20 passed`.
- migration import: database upgraded successfully to `0140 (head)`؛ smoke واقعی
  PostgreSQL/Redis نیز موفق بود.
- تست loopback API برای health، OpenAPI و جست‌وجوی نماد موفق شد.
- دور راستی‌آزمایی نهایی مرتبط با این کار: `86 passed, 1 warning`؛ Ruff و
  `py_compile` نیز بدون خطا هستند.
- تست واقعی مسیر private-use شامل register، `auth/me`، login و
  `paper-trading/dashboard` موفق شد و کاربر تستی با حذف محدود به همان شناسه
  پاک‌سازی شد.
- یک خطای واقعی در bootstrap tenant پیدا و اصلاح شد: parentهای tenant و
  subscription اکنون پیش از childهای وابسته flush می‌شوند؛ رگرسیون آن در
  `tests/unit/services/test_registration_bootstrap.py` پوشش داده شد.
- مدل provenance تاریخ برای legacy rows nullable شد تا درج quote/trade قدیمی
  بدون provenance حدسی نشکند؛ تست top-lists و قرارداد ستون‌ها نیز سبز است.
- import isolation تست‌ها با package markerهای مسیرهای دارای نام تکراری بهتر
  شد؛ تست freshness نیز به تاریخ نسبی تبدیل شد تا با گذر زمان flaky نشود.
- اجرای unit suite بدون integration cache: `2896 passed, 8 skipped` تا اولین
  شکست؛ شکست باقی‌مانده در `tests/unit/services/test_alert_contract.py` به
  قرارداد legacy delivery مربوط است و blocker تغییرات productization نیست.
- کل unit suite در این ماشین برای `tests/unit/integrations/test_cache_service.py`
  به `fakeredis` نیاز دارد؛ پکیج در `requirements-dev.txt` تعریف شده ولی در
  محیط فعلی نصب نیست.

## ممیزی و اصلاح لایه‌ی داده — 2026-12-03

- در مسیر `ingestion.storage.StorageLayer` کنترل ورودی برای trade tick، market
  snapshot، orderbook و daily OHLCV اضافه شد؛ داده‌ی نامعتبر پیش از درج با
  `DataQualityError` رد می‌شود و worker آن payload را برای retry/بازپخش نگه
  می‌دارد.
- migrationهای `0136` و `0137` همین قرارداد را در PostgreSQL enforce می‌کنند:
  تاریخ و قیمت لازم، شمارنده‌های غیرمنفی، سمت معتبر اردربوک و ترتیب منطقی
  OHLC. مقدار `NULL` دیگر با رفتار سه‌ارزشی CHECK از کنترل فرار نمی‌کند.
- مدل و serializer صندوق اکنون از `snapshot_date` استفاده می‌کنند و برای
  رکوردهای legacy، تاریخ معتبر `gregorian_date` را به‌عنوان fallback می‌خوانند؛
  تاریخ ساخته یا حدس زده نمی‌شود.
- مسیر upsert صندوق با sessionهای async واقعی و test-doubleهای sync هر دو
  سازگار شد؛ نتیجه‌ی `merge/get` فقط در صورت awaitable بودن await می‌شود.
- ممیزی زنده: اتصال PostgreSQL و `SELECT 1` موفق، Redis `PING` موفق، تعداد
  واقعی صندوق‌ها پس از پاک‌سازی `631` و رکورد صندوق بدون تاریخ/منبع `0` است.
- دو رکورد صریحاً تستی و یک quarantine وابسته، با شرط‌های هویتی کامل و در یک
  تراکنش حذف شدند؛ هیچ رکورد واقعی بازار حذف نشد.
- ممیزی تجمیعی دقیق با خروجی ثبت‌شده در
  `full_exact_quality_aggregate_v2.txt` انجام شد: snapshots=`3,571,150`،
  historical_daily=`6,005,816`، quotes=`3,439,616` پیش از پاک‌سازی و
  trades=`14,851,701`.
- در snapshots و historical_daily هیچ نماد/تاریخ لازمِ غایب، قیمت منفی،
  بازه‌ی high/low معکوس، حجم/ارزش/شمارنده‌ی منفی دیده نشد. صفرهای گزارش‌شده در
  فیلدهای اختیاری قیمت، در داده‌ی قدیمی به‌عنوان مقدار در دسترس‌نبودن منبع
  استفاده شده‌اند و بدون منبع معتبر به قیمت دیگری تبدیل نشدند.
- در quotes دقیقاً ۵ ردیف با `symbol` و `date` خالی پیدا شد؛ هر پنج ردیف
  `data_source=tsetmc` و قیمت close=`38500` داشتند اما برای محصول قابل استفاده
  نبودند. آن‌ها با guard هویتی، ابتدا در `market_data_quality_events` ثبت و
  سپس حذف شدند؛ عدد فعلی quotes برابر `3,439,611` است.
- در trades هیچ نماد/تاریخ غایب، قیمت صفر/منفی یا حجم/ارزش منفی وجود نداشت.
  `side` برای این feed اختیاری است و هر `14,851,701` ردیف `NULL` بودن آن را
  نشان می‌دهد؛ مقدار ساختگی `buy/sell` اضافه نشد.
- `QuoteRepository.save/bulk_save` اکنون قبل از درج، هویت، تاریخ، مقادیر
  منفی و ترتیب OHLC را کنترل می‌کند. migration `0138` همین قرارداد را در
  PostgreSQL برای `quotes` و `trades` enforce می‌کند و روی دیتابیس واقعی با
  موفقیت تا `0138 (head)` اجرا شد.
- راستی‌آزمایی پس از migration نشان داد هر پنج constraint جدید `convalidated=true`
  است، `invalid_quote_identity` دقیقاً ۵ رویداد ثبت کرده و هیچ‌یک از پنج ID
  حذف‌شده در جدول quotes باقی نمانده است.
- migration `0140_market_date_provenance` دو ستون صریح `gregorian_date` و
  `shamsi_date` را برای quotes و trades اضافه کرد و mappingهای domain/repository
  به‌روزرسانی شدند. داده‌ی legacy عمداً backfill نشد، چون تبدیل حدسی تقویم جلالی
  به میلادی قابل قبول نیست.

## یافته‌های زیرساختی ممیزی کامل

- maintenance واقعی با `VACUUM (ANALYZE)` برای snapshots، historical_daily،
  quotes و trades انجام شد؛ `n_dead_tup` این چهار جدول در snapshot بعدی صفر
  بود و `last_analyze/last_vacuum` به‌روز شدند.
- `brsapi_intraday_trades` از نظر فیزیکی خالی است (`n_live_tup=0` و اندازه‌ی
  حدود 48KB)؛ vacuum آن به‌دلیل عدم پیشرفت لغو شد و این لغو، داده‌ای حذف نکرد.
- یک session طولانی `idle in transaction` با PID=`4152` شناسایی و terminate
  شد؛ تراکنش باز آن rollback شد و هیچ رکورد کسب‌وکاری حذف نشد. پس از آن، هیچ
  `idle in transaction` یا vacuum فعال باقی نماند.
- اسکن دقیق aggregate برای هر جدولِ بزرگ به‌صورت موازی اجرا نشد؛ اجرای اول
  خروجی کامل سه جدول را ثبت کرد و اجرای معاملات با لغو کنترل‌شده خاتمه یافت.
  اعداد و یافته‌های بالا فقط از خروجی ثبت‌شده و migration موفق استفاده می‌کنند؛
  برای جلوگیری از ادعای کاذب، خروجی ناقص جدول intraday به‌عنوان نتیجه‌ی شمارشی
  ارائه نشده است.

## مواردی که عمداً باز مانده‌اند

1. درگاه پرداخت واقعی، webhook inbox/reconciliation و invoice provider به انتخاب
   درگاه و قرارداد مالی نیاز دارد؛ provider ساختگی یا حدس‌زده به مخزن اضافه نشده.
2. همه‌ی resourceهای قدیمی هنوز tenant-aware نشده‌اند؛ اتصال فعلی روی auth، Chat
   و تقویم اقتصادی است و routeهای پرهزینه‌ی بعدی باید `require_quota` بگیرند.
3. تست‌های legacy مربوط به plain `users.refresh_token` و race-grace قدیمی با مدل
   hash-based `user_sessions` هم‌قرارداد نیستند؛ برای حفظ امنیت، plaintext token
   دوباره ذخیره نشد.
4. تعطیلات رسمی/تعطیلی‌های موردی بورس باید از منبع تقویم معتبر به
   `tehran_market_open_for_decision(..., holidays=...)` تزریق شوند؛ helper فعلی
   ساعت، weekend و تعطیلات تزریق‌شده را پوشش می‌دهد.
5. ستون‌های `quotes.date` و `trades.date` هنوز `VARCHAR(20)` هستند و داده‌های
   تاریخی TSETMC در آن‌ها با تقویم جلالی ذخیره شده است. قبل از تبدیل به `DATE`
   یا `TIMESTAMP` باید قرارداد provenance و timezone تهران تعیین و با backfill
   قابل بازگشت اجرا شود؛ در این مرحله فقط ورود رکورد بی‌هویت مسدود شده است.
6. backup واقعی در این محیط اجرا نشد: `pg_dump` نصب نیست، `DATABASE_URL` در
   process موجود نبود و Docker daemon نیز در دسترس نبود. اسکریپت backup اکنون
   parsing امن URL، جلوگیری از path traversal و `--verify` دارد، اما ساخت فایل
   backup به فراهم‌بودن ابزار/credential عملیاتی نیاز دارد.
7. تقویم تعطیلات قابل تزریق و loader JSON اضافه شده است؛ فایل فعلی فقط نمونه‌ی
   حداقلی دارد و برای Go واقعی باید با تقویم رسمی بورس تهران تکمیل/نسخه‌گذاری
   شود.
8. در startup، سهمیه‌ی روزانه‌ی BrsApi در اجرای تست برابر 10000/10000 بود؛
   سرویس به‌درستی fail-fast کرد. این مورد blocker کد برای private paper-trading
   نیست، اما برای ingestion زنده باید quota/provider عملیاتی تأمین شود.

## Go/No-Go فعلی

- **Private controlled use:** Go مشروط به اجرای migration `0140`، سلامت
  PostgreSQL/Redis، فعال‌بودن auth، استفاده‌ی paper-trading و داشتن backup
  عملیاتی خارج از این محیط.
- **Public SaaS beta:** No-Go تا زمان انتخاب و اتصال billing provider، tenant
  scoping resourceهای باقی‌مانده، Redis outage drill و اجرای CI کامل.
