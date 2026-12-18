# ممیزی پیگیری آمادگی TEMCE — ۱۴۰۵-۰۹-۱۳ / 2026-12-04

این سند گزارش تازه‌ی پیگیری است و گزارش‌های baseline مانند `REPORT.md` و
`FINDINGS-DETAIL.md` را بازنویسی نمی‌کند. وضعیت بر اساس کد و تست‌های موجود در
مخزن در تاریخ بالا ثبت شده است.

## رأی اجرایی

**استفاده‌ی خصوصی کنترل‌شده: مشروطاً قابل انجام**، به شرط فعال‌سازی صریح
`PRIVATE_MODE=true` فقط در محیط محلی/ایزوله و داشتن کاربر اولِ bootstrap شده با
نقش `admin`. این حالت احراز هویت و membership/tenant را حذف نمی‌کند؛ فقط gateهای
محصولی plan و quota را برای محیط خصوصی عبور می‌دهد.

**بتای عمومی SaaS: No-Go**. اتصال درگاه واقعی، تقویم رسمی کامل تهران، backup و
restore عملیاتی، migration روی محیط ایزوله و replay تاریخی منبع‌دار هنوز شواهد
کافی ندارند.

## تغییرات انجام‌شده در این پیگیری

1. رکورد Alert با `condition={}` دیگر threshold صفر تلقی نمی‌شود و delivery
   ناخواسته انجام نمی‌دهد؛ تست قرارداد این رفتار را پوشش می‌دهد.
2. `PRIVATE_MODE` به‌صورت صریح و پیش‌فرض خاموش اضافه شد. در این حالت:
   - احراز هویت پایه و tenant membership باقی می‌ماند؛
   - `require_capability` با دلیل `mode:private` اجازه می‌دهد؛
   - quota store برای مسیر محصولی فراخوانی نمی‌شود؛
   - `validate_production()` فعال‌بودن آن را در staging/production رد می‌کند.
3. grant دسترسی رایگان اکنون `user_id` اختیاری دارد. grantهای legacy با
   `user_id IS NULL` tenant-wide باقی می‌مانند، اما grant جدید به subject همان
   tenant محدود می‌شود. migration افزایشی جدید:
   `migrations/versions/0141_user_scoped_entitlement_grants.py`.
4. حذف free-access به `tenant_id` context احراز‌شده محدود شد و درخواست grant
   برای tenant دیگر رد می‌شود.
5. quota با مقدار صفر دیگر unlimited فرض نمی‌شود؛ در حالت عادی باید 429 بدهد.
6. grant/revoke رایگان در `audit_logs` با actor و metadata حداقلی ثبت می‌شود؛
   token و payload محرمانه ذخیره نمی‌شود.
7. `.env.example` و `docker-compose.yml` مسیر تنظیم `PRIVATE_MODE` را مستند و
   عبور می‌دهند؛ فایل `.env` واقعی و credentialها تغییر داده نشده‌اند.
8. برای jobهای حساس بازار، gate جدید `tehran_market_open_for_sync()` اضافه شد؛
   خطای timezone دیگر بازار را باز فرض نمی‌کند و registry، syncهای TSETMC و
   ارزیابی هشدارها در وضعیت نامعلوم fail-closed می‌شوند. تابع legacy
   `is_tehran_market_open()` برای سازگاری نگه داشته شده و نباید در job حساس
   استفاده شود.
9. restore اسکریپت backup اکنون بدون `TEMCE_RESTORE_TARGET=isolated` اجرا
   نمی‌شود و production/staging را صریحاً رد می‌کند. runbook مستقل در
   `docs/runbooks/BACKUP_RESTORE.md` اضافه شد؛ backup/restore واقعی همچنان
   به ابزار و DB تست ایزوله نیاز دارد.
10. دروازه‌ی تمامیت artifact مدل سخت‌گیرانه شد: متغیر legacy
    `ML_ALLOW_UNVERIFIED_MODELS` دیگر مسیر عبور نیست و artifact بدون
    `artifact_hash`/`checksum` همیشه با خطای `ML-007` رد می‌شود. تست tamper،
    نبود digest و فعال‌بودن flag همگی پوشش داده شدند.
11. مسیر enrollment اجباری MFA در نبود ticket یک‌بارمصرف اکنون fail-closed
    پاسخ می‌دهد و secret/URI را در پاسخ HTTP افشا نمی‌کند؛ تست قرارداد ticket
    خصوصی و پاسخ ناقص اضافه شد.
12. تست مرورگر جدول ادمین به قرارداد معنایی SQLAlchemy (count روی جدول عمومی
    معتبر) اصلاح شد و دیگر به rendering یک dialect خاص وابسته نیست؛ guard نام
    جدول و deny-list credentialها حفظ شده‌اند.
13. مسیر BrsApi برای intraday با `source_key` پایدار و migration افزایشی
    `0142_intraday_source_key.py` تکمیل شد؛ plan واقعی داده‌ی پاک‌شده بدون
    اتصال به DB، `268` فایل کندل و `11,342` فایل intraday را تأیید کرد.
14. خطاهای type/runtime در مسیرهای فعال market calculation، alert delivery،
    scheduler و worker sync اصلاح شد؛ handlerهای Codal و instruments اکنون از
    `BrsApiSyncService` واقعی استفاده می‌کنند و برای آن‌ها regression test اضافه
    شد.
15. `core/time/market_sessions.py` اکنون پیش‌گشایش تهران را دقیقاً
    `08:45–09:00` و غیرقابل‌معامله می‌داند؛ Alert Engine و refresh نیز از گیت
    fail-closed استفاده می‌کنند.
16. `market_holidays.json` به‌صورت صریح placeholder تأییدنشده است؛ تا زمانی که
    تقویم رسمیِ versioned با دامنه‌ی پوشش معتبر نصب نشود، گیت تصمیم تهران
    `UNKNOWN` و گیت sync بسته می‌ماند.
17. کنترل پس از بازار در `jobs/post_market_integrity.py` و اجرای JSON آن در
    `scripts/post_market_integrity.py` اضافه شد؛ کنترل تکراری، فاصله‌ی زمانی،
    OHLC، قیمت/حجم نامعتبر و جهش بدون اقدام شرکتی را فقط گزارش می‌کند و repair
    یا forward-fill انجام نمی‌دهد؛ `PostMarketIntegrityJob` نیز برای ساعت
    ۱۵:۰۰ تهران به scheduler اضافه شد.
18. قرارداد `DataGapGate` برای قطع/بازگشت/ترمیم اضافه شد و Alert Engine در
    صورت `data_gap_suspended` بدون entry به `insufficient_data` می‌رود.
19. migration افزایشی `0143_durable_data_gap_state.py`، خواندن آخرین وضعیت gap
    بین spellingهای نماد، writer چرخه‌ی `open → healing → healed` و ثبت شکست
    fallback اضافه شد؛ خطاهای نماددار `BrsApiSyncService` نیز gap `open` ثبت
    می‌کنند؛ هیچ backfill یا migration روی DB اجرا نشده است.
20. قرارداد health/readiness سخت‌تر شد: `/live` بدون وابستگی خارجی پاسخ می‌دهد؛
    `/ready` در خطای PostgreSQL یا Redis با `503` fail-closed می‌شود و فقط نوع
    استثنا را لاگ می‌کند، نه متن خام خطا یا جزئیات اتصال. این رفتار با چهار تست
    قرارداد پوشش داده شد.
21. paper trading از حالت anonymous خارج شد: همه‌ی routeهای حساب/معامله به
    کاربر احراز‌شده نیاز دارند، `auto-close` فقط admin است، و legacy trade/equity
    بدون مالک در مسیر کاربر نمایش داده نمی‌شود. migration افزایشی `0144` مالک
    را به equity history اضافه می‌کند.
22. مسیرهای اصلی backtest با auth و owner scope متصل شدند؛ repository روی
    `backtest_runs.created_by` فیلتر می‌کند و fallback حافظه نیز owner را نگه
    می‌دارد. سابقه‌ی compare با `user_id` و migration افزایشی `0145` ایزوله شد.
23. پوزیشن‌های آتی طلا در API به user scope متصل شدند؛ list/open/close/health
    دیگر جدول مشترک را بدون مالک نمی‌خوانند. migration افزایشی `0146` اضافه شد
    و legacy positionها backfill نشده‌اند.
24. نتایج اسکن اندیکاتورها نیز به مالک احراز‌شده متصل شدند: registry اسکنر به
    ازای کاربر جداست، درج نتیجه `user_id` و `strategy_type='indicator'` را ثبت
    می‌کند و endpoint نتایج فقط همان مالک را می‌خواند. migration افزایشی `0147`
    nullable است و رکوردهای legacy بدون مالک عمداً نمایش داده نمی‌شوند.
25. مسیر ML برای runهای آموزش و predictionها نیز owner-scoped شد: migration
    افزایشی `0148`، repository فیلتر مالک، registry آموزش جداگانه برای هر کاربر
    و fallback حافظهٔ prediction با کلید مالک اضافه شد. در ادامه migration
    افزایشی `0149` برای owner اختیاری `ml_models` و `ml_model_versions` اضافه
    شد؛ رکوردهای `NULL` public/system می‌مانند و مالکیت legacy حدس زده نمی‌شود.
26. گزارش بک‌تست دیگر با شناسهٔ خام repository مشترک را نمی‌خواند؛ `ReportService`
    owner احراز‌شده را به `BacktestRepository` منتقل می‌کند و route گزارش به‌صورت
    indirect همان scope را اعمال می‌کند. تست BOLA گزارش: `2 passed`.
27. مسیر Tabdeal تا زمان اضافه‌شدن credential و schema مالک‌محور، از سطح کاربر
    به سطح مدیر محدود شد. این مسیر در حال حاضر یک credential سمت سرور و جداول
    بدون `user_id` برای سفارش، معامله و snapshot حساب دارد؛ تست تصمیم mount
    (`test_tabdeal_admin_gate.py`) و تست تصمیم‌های روتر `10 passed` شدند.
28. artifactهای مدل برای آموزش و استنتاج user-scoped شدند: `ArtifactManager` و
    `ModelLoader` namespace هش‌شدهٔ owner دارند، loader حافظه‌ای به‌ازای owner
    جداست، و registry فقط به مسیر public یا namespace همان owner اجازهٔ بارگذاری
    می‌دهد. تست‌های artifact/loader/training/inference/ML در اجرای تازه `63 passed`
    شدند. مسیر read/filter و repository write/delete registry نیز برای owner احراز‌شده
    owner یا public را اعمال می‌کند؛ approval و drift و promotion هنوز قابلیت کامل
    SaaS نیستند.
29. آخرین اجرای متمرکز پس از owner-scope repository، شامل AllSymbols، client/sync،
    ML و Tabdeal، `115 passed` در `8.66s` داشت؛ این هنوز جایگزین integration با
    PostgreSQL/Redis یا browser E2E نیست.
30. مسیر اعطای دسترسی رایگان در برابر replay اکنون idempotent است: برای یک
    `operator + Idempotency-Key`، grantهای موجود دوباره درج یا audit نمی‌شوند؛
    بازپخش با payload متفاوت `409` می‌دهد. تست متمرکز entitlement `16 passed`
    و اجرای کامل unit پس از این اصلاح `8,138 passed` شد. آزمون replay همزمان روی
    PostgreSQL ایزوله هنوز اجرا نشده است.
31. برای بستن race همزمان، migration افزایشی `0150` و مدل
    `entitlement_operations` اضافه شد. این رکورد با کلید یکتای tenant/operator/key،
    fingerprint درخواست و وضعیت `pending/completed`، عملیات را قبل از grantها
    ثبت می‌کند؛ مسیر برخورد unique به rollback و replay رکورد برنده می‌رسد. تست
    مدل، migration و race شبیه‌سازی‌شده `8 passed` و اجرای کامل unit به
    `8,142 passed` رسید. اعمال migration و تست همزمان واقعی هنوز به DB ایزوله نیاز دارد.
32. در `TablesTab` پنل مدیریت، دکمه‌های عددی صفحه‌بندی قبلاً فقط نمایش داده می‌شدند
    و درخواست همیشه با `page=1` ارسال می‌شد. اکنون page در query key و URL وارد شده،
    انتخاب جدول صفحه را به ۱ برمی‌گرداند و دکمه‌های عددی state را تغییر می‌دهند.
    تست focused این مسیر `1 passed` و اجرای تازه frontend `89` فایل و `700` تست
    موفق داشت؛ build تولیدی نیز پس از اصلاح سبز شد.
33. در نمودار Freshness پنل مدیریت، چهار دکمهٔ بازهٔ زمانی قبلاً همگی برچسب بازهٔ
    فعال را نشان می‌دادند و تشخیص گزینه‌ها را مخدوش می‌کردند. اکنون هر کنترل برچسب
    مستقل `24h/48h/7d/30d` دارد. تست focused این مسیر `1 passed` و اجرای تازه
    frontend `90` فایل و `701` تست موفق داشت؛ lint و build نیز سبز ماندند.
34. دکمهٔ `Sync All` پنل مدیریت قبلاً درخواست‌ها را اجرا می‌کرد اما تعداد موفق و
    ناموفق را به اپراتور نشان نمی‌داد. اکنون نتیجهٔ aggregate با Toast گزارش می‌شود،
    وضعیت loading/disabled حفظ شده و freshness status invalidate می‌شود. تست focused
    این مسیر `1 passed` و اجرای تازه frontend `91` فایل و `702` تست موفق داشت.
35. در ممیزی محاسبات آپشن، ورودی‌های مثبت اما زیرحدّی که `sigma * sqrt(T)` را
    به صفر شناور تبدیل می‌کردند، در Greeks مرتبه‌بالا به `ZeroDivisionError` می‌رسیدند.
    دامنه اکنون برای scale غیرقابل‌حل مقدار خنثی finite برمی‌گرداند و مسیرهای charm/color
    نیز overflow زمانی را fail-safe می‌کنند. تست RED شش شکست را نشان داد؛ پس از اصلاح
    تست focused `26 passed` و کل suite آپشن `347 passed` شد؛ ruff و mypy نیز سبز هستند.
36. در ارزیابی روزانهٔ سیگنال، اگر OHLC یک کندل هم‌زمان لمس حدسود و حدضرر را نشان دهد،
    ترتیب واقعی حرکت درون کندل قابل استنتاج نیست. رفتار قبلی به‌صورت خوش‌بینانه حدسود را
    ثبت می‌کرد؛ اکنون هر دو جهت خرید و فروش در این ابهام با رویکرد fail-closed حدضرر را
    ثبت می‌کنند. تست RED دو شکست را آشکار کرد؛ تست focused ارزیابی سیگنال `8 passed` و
    کل suite jobها `280 passed` شد؛ ruff و mypy نیز سبز هستند.
37. در ممیزی چرخهٔ عمر سیگنال مشخص شد `MarketSignal` و `EnrichedSignal` فقط متن
    `confirmation_condition` داشتند. اکنون `bar_confirmed` و `bar_close_at`، برچسب
    `confirmation_status` و `is_actionable` اضافه شده‌اند؛ `confirmed` فقط با فلگ
    سمت سرور و timestamp بسته‌شدن ISO-8601 دارای timezone معتبر است. endpoint
    چندبازاری سیگنال directional تأییدنشده یا فاقد timestamp معتبر را به
    `pending_confirmation` تنزل می‌دهد و ledger قطعی آن را ذخیره نمی‌کند. تست
    lifecycle/API `83 passed`، suite کامل services `3,420 passed` و suite کامل jobs
    `280 passed` شد. وابستگی باقی‌مانده این است که هیچ producer زنده‌ای هنوز قرارداد
    معتبر timestamp بسته‌شدن کندل ندارد؛ بنابراین همهٔ خروجی‌های فعلی تا اتصال feed
    معتبر pending می‌مانند و سیگنال قطعی ضد-repaint قابل‌اعلام نیست.
38. اجرای کامل unit ابتدا یک شکست زمانی در تست tier-bucket داشت؛ اجرای مستقل فایل
    سبز بود و علت، refill بر مبنای زمان واقعی در اجرای طولانی suite تشخیص داده شد.
    clock فقط در fixture آزمون ثابت شد، رفتار production تغییر نکرد، فایل مربوطه
    `10 passed` و اجرای کامل بعدی `8,160 passed, 15 skipped, 215 deselected,
    21 warnings` در `282.89s` شد.

## ماتریس سطح دسترسی و resource

| سطح | وضعیت فعلی | شواهد/ملاحظه |
|---|---|---|
| auth و tenant context | تأییدشده در routeهای حساس | `test_router_auth_coverage.py`: پنج تست موفق؛ context از token + membership فعال ساخته می‌شود |
| alerts | auth و owner logic موجود؛ capability/quota مرکزی ناقص | اصلاح legacy condition تست شد؛ delivery provider واقعی همچنان credential می‌خواهد |
| paper trading | mount-level user guard و تست auth موجود | داده‌ی عملیاتی واقعی برای معامله ارسال نشده است |
| backtest | mount-level user guard؛ کنترل‌های look-ahead/cost تست واحد دارند | اجرای aggregate suite timeout شد؛ benchmark تاریخی versioned موجود نیست |
| ML | mount-level user guard؛ run/prediction، filesystem artifact و repository/read/filter DB registry owner-scoped؛ مسیر owner دیگر fail-closed | approval، drift و promotion هنوز قابلیت کامل SaaS نیستند |
| Tabdeal | فقط admin؛ تا زمان tenant-scope شدن credential و جداول حساب/سفارش/معامله | استفادهٔ خصوصی برای superuser ممکن است؛ دسترسی کاربر عادی عمداً بسته است |
| options | routeها auth می‌گیرند؛ catalog capability مستقل برای همه‌ی زیرماژول‌ها کامل نیست | تست‌های finite/edge موجودند؛ نرخ و قرارداد رسمی بازار باید منبع‌دار شوند |
| gold/commodities | routeهای شخصی auth دارند و تست‌های کیفیت/قیمت موجود است | منبع رسمی و freshness/SLA عمومی هنوز blocker است |
| screener | auth mount و محدودیت‌های محاسباتی موجود؛ نتایج اسکن اندیکاتور user-scoped شد | ماتریس capability/quota مستقل برای basic/advanced باید تکمیل شود |
| data/admin/calendar | admin یا user guard؛ calendar مسیر quota/capability دارد | تقویم کامل و رسمی سال‌های مورد نیاز در repo تأیید نشد |

## Entitlement، quota و billing

مسیر تصمیم سمت سرور در dependencyهای مرکزی وجود دارد و Redis برای quota از Lua
اتمی و operation id استفاده می‌کند. در این پیگیری، حالت quota صفر و حالت
`PRIVATE_MODE` تست شده‌اند. billing هنوز provider-neutral است؛ هیچ درگاه، credential،
webhook تأییدنشده یا entitlement پولی نمایشی اضافه نشده است.

مهاجرت‌های `0141` تا `0151` فقط به‌عنوان head ساخته و syntax آن‌ها بررسی شده
است؛ حالت صریح و غیرقابل‌اجرای `schema_only` نیز بازه‌ی `0140:0151` را به SQL
قابل بازبینی تبدیل کرد. `alembic heads` اکنون `0151` و `alembic current` محیط فعلی `0140` را نشان
می‌دهد. هیچ‌کدام روی دیتابیس فعلی اجرا نشده‌اند.

## بازار تهران و داده

منطق timezone و fail-closed تصمیم بازار تهران، provenance دوگانه‌ی تاریخ و عدم
backfill حدسی در snapshot قبلی تأیید شده‌اند. در این پیگیری، gateهای sync و
alert نیز به مسیر صریح fail-closed منتقل شدند، پیش‌گشایش از ۰۸:۴۵ شروع می‌شود،
و تقویم placeholder تأییدنشده دیگر مجوز تصمیم نیست. در smoke دیتابیس فعلی:

- `select_1=1` موفق؛
- `brsapi_symbol_snapshots` حدود 3,573,167 ردیف داشت؛
- `daily_ohlcv` و `trade_ticks` در محیط smoke صفر بودند؛
- رکوردی با snapshot-date مفقود گزارش نشد.

تقویم موجود فقط نمونه‌ی `1403-01-01` است و `verified=false` دارد؛ بنابراین
پوشش تعطیلات رسمی هنوز blocker است و سیگنال/همگام‌سازی حساس در نبود تقویم معتبر
به‌ترتیب `UNKNOWN`/بسته می‌ماند.

این اعداد سلامت کامل feed تاریخی یا صحت همه‌ی نمادها را ثابت نمی‌کنند.

## اجرای تست و ابزار

| حوزه | نتیجه‌ی تازه |
|---|---|
| Alert contract/service | `67 passed` |
| private mode، free grant، quota، model contract | `16 passed` |
| route auth coverage | `5 passed, 1 warning` |
| lint فایل‌های تغییرکرده | موفق |
| compile فایل‌های تغییرکرده | موفق |
| lint کد فعال | موفق؛ Ruff روی `apps core domain services brsapi jobs migrations models repositories schemas ml backtesting product_platform` سبز است |
| lint کل درخت محصول | موفق؛ `ruff check .` سبز است؛ snapshotهای baseline و پرونده‌های ممیزی آرشیوی در تنظیمات Ruff صریحاً خارج از gate محصول نگه داشته شده‌اند |
| type-check رسمی | موفق؛ دستور typecheck تعریف‌شده در Makefile (`mypy apps core domain services --explicit-package-bases --ignore-missing-imports`) روی `775` فایل، بدون خطا؛ فقط noteهای مربوط به بدنه‌ی توابع بدون annotation باقی است |
| migration graph/check | `alembic heads`=`0151`؛ `alembic current`=`0140` و `alembic check` به‌علت عقب‌بودن DB متوقف شد؛ offline upgrade کل زنجیره در migration قدیمی `0001` متوقف می‌شود؛ حالت صریح `schema_only` برای range `0149:0151` SQL بازبینی تولید کرد؛ migrationهای `0141` تا `0151` عمداً اجرا نشده‌اند |
| options/backtesting/gold/signal aggregate | suite focused آپشن/بک‌تست/سیگنال/ساعت بازار: `907 passed, 1 warning` پیش از اصلاح numerical-stability؛ پس از اصلاح، کل suite آپشن `347 passed` و تست finite Greeks `26 passed` |
| frontend tests | موفق؛ Vitest: `91` فایل و `702` تست سبز |
| frontend lint | موفق؛ `0` خطا و `129` هشدار کیفیتی باقی‌مانده |
| frontend production build | موفق؛ Next.js build، TypeScript و تولید `148` صفحه سبز |
| browser smoke | Chromium نصب و smoke اجرا شد؛ صفحه login با HTTP 200 و بدون `pageerror` بالا آمد، اما `/api/v1/auth/refresh` از proxy کد 500 گرفت و با نبود backend روی پورت 8000، مسیر health پایدار تأیید نشد |
| isolated runtime | اجرا نشد؛ Docker daemon در این محیط در دسترس نبود و پورت API `8000` listener نداشت |
| backup واقعی | اجرا نشد؛ `pg_dump`/Docker و credential عملیاتی فراهم نبود |
| backup safety guard | `4 passed`؛ restore بدون target ایزوله یا در production رد می‌شود |
| model artifact integrity | ۳۰ تست مرتبط موفق؛ artifact بدون digest حتی با flag legacy رد می‌شود |
| MFA enrollment و table-browser contract | MFA/Google `8 passed`؛ runtime-fixes `16 passed` |
| paper/backtest/gold/indicator ownership | focused service/API/migration run سبز؛ paper `46` تست، backtest owner/auth `5` تست، gold owner `3` تست، indicator scan owner/scope `5` تست |
| ML owner scope | `24 passed` در ML regression؛ migration/model/repository/endpoint و registry read/filter کاربرمحور تأیید شد؛ repository type-check نیز سبز است |
| backtest report owner scope | `2 passed`؛ گزارش IDدار فقط برای owner احراز‌شده ساخته می‌شود |
| Tabdeal admin gate | `10 passed` در تست گیت admin و تصمیم‌های mount؛ مسیر کاربر عادی بسته است |
| ML artifact namespace | `63 passed`؛ namespace هش‌شده، loader جداگانه، registry filter و رد مسیر artifact مالک دیگر تأیید شد |
| ممیزی BrsApi و stress متمرکز | قراردادهای importer/migration/sync: `43 passed`؛ دو stress suite: `2 passed` شامل ۵۰۰۰ screener و ۵۰۰۰ backtest با شناسه‌های واقعی نمادهای ثبت‌شدهٔ فارسی از cleaned dataset |
  | بازار تهران و گیت سیگنال | رگرسیون مشترک jobها و Alert Engine برابر `345 passed, 6 skipped`؛ ingestion در پیش‌گشایش `08:45–09:00` مجاز می‌ماند، اما تصمیم/هشدار تا `09:00` مسدود است؛ تقویم unverified همچنان fail-closed است |
| ارزیابی نتیجهٔ سیگنال | `8 passed` focused و `280 passed` در کل suite jobها؛ لمس هم‌زمان حدسود/حدضرر در OHLC اکنون محافظه‌کارانه به‌عنوان حدضرر ارزیابی می‌شود |
| چرخهٔ تأیید کندل و ضد-repaint | gate fail-closed پیاده شده؛ `confirmed` فقط با فلگ سروری و timestamp بسته‌شدن ISO-8601 دارای timezone پذیرفته می‌شود؛ اتصال producer معتبر برای صدور آن هنوز blocker عملیاتی است |
| اجرای کامل unit | اجرای نهایی `8,206 passed, 15 skipped, 215 deselected, 21 warnings` در `227.36s`؛ شامل loader کل جمعیت تاریخی stress، importer root/schema guard، مالکیت paper/backtest/compare/gold/ML، freshness، گیت بازار، تقویم unverified، تمامیت پس از بازار، backup opt-in، durable gap/sync gate، دفتر idempotency دسترسی رایگان، چرخهٔ pending/confirmed سیگنال، گیت tier و sanitization لاگ readiness |
| importer داده‌ی پاک‌شده | قرارداد importer/migration/sync سبز؛ plan واقعی `268` فایل کندل و `11,342` فایل intraday را تأیید کرد؛ اجرا روی DB انجام نشد |

بازبینی تکمیلی گیت هشدار در ۱۴۰۵-۰۹-۱۳: در مسیر `EvaluateAlertsJob`، خطای
timezone یا تقویم به‌عنوان بازار باز تفسیر نمی‌شود. تست جدید این وضعیت را با
تزریق خطای زمان و بدون ورود به دیتابیس اثبات می‌کند؛ suite متمرکز بازار/هشدار
`45 passed` و کل `tests/unit/jobs` برابر `289 passed` شد. تابع قدیمی
`is_tehran_market_open()` عمداً برای ingestion غیرحساس fail-open باقی مانده و
نباید در jobهای تصمیم‌ساز یا هشدار استفاده شود. تقویم رسمی versioned هنوز
فراهم نیست و به همین دلیل رأی انتشار عمومی همچنان No-Go است.

در همان بازبینی، خواندن kill-switch موتور Alert Engine نیز بررسی شد. خطای
خواندن وضعیت دیگر به `False` تبدیل نمی‌شود؛ اکنون موتور تحلیل می‌تواند پاسخ
تشخیصی بدهد، اما صدور ورود جدید را مسدود می‌کند. تست TDD ابتدا رفتار ناامن
`False` را آشکار کرد؛ سپس تست متمرکز با `25 passed` و suite کامل Alert Engine
با `51 passed, 6 skipped` سبز شد. این اصلاح هنوز جایگزین health/alerting
عملیاتی برای Redis مشترک در استقرار چندپردازه نیست.

در مسیر بک‌تست نیز شکاف لغو اصلاح شد: event لغو اکنون از سرویس به worker
thread و حلقه‌ی `BacktestSimulator` منتقل می‌شود؛ لغو بین دو کندل بررسی، handle
در `finally` آزاد و نتیجه با وضعیت `cancelled` ثبت می‌شود. تست اولیه‌ی TDD
انتقال ندادن event را آشکار کرد؛ سپس تست سرویس/همزمانی و شبیه‌ساز سبز شدند و
رگرسیون کامل backtesting برابر `430 passed` و مسیر سرویس `24 passed` شد. این
لغو cooperative است و برای strategy غیرهمکار، termination اجباری ادعا نمی‌کند.

در بررسی frontend، تست‌های Vitest و build تولیدی سبز شدند. smoke مرورگر نیز
اجرا شد، اما به‌دلیل در دسترس نبودن backend محلی، خطای API و timeout مسیر health
ثبت شد؛ بنابراین سلامت کامل console، اتصال live و تست E2E هنوز تأیید نشده است.
lint بدون خطا است، اما ۱۲۹ هشدار کیفیتی برای پالایش بعدی باقی مانده است.
خروجی خام smoke در [frontend_smoke_results.json](/D:/temce/artifacts/browser/frontend_smoke_results.json)
ثبت شده است.

## Go / No-Go و کارهای باقی‌مانده

برای استفاده‌ی خصوصی تحلیلی، مسیر محافظه‌کارانه این است: محیط محلی را با
  `PRIVATE_MODE=true` و credentialهای واقعی محلی اجرا کنید، migrationهای `0141` تا `0150` را فقط
پس از تعیین محیط staging مجاز اعمال کنید، سپس smoke احراز هویت/کاغذی را تکرار
کنید.

برای Go بتای SaaS هنوز این موارد لازم است:

- انتخاب provider واقعی و تست webhook signature/idempotency/replay؛
- اعمال migrationهای `0141` تا `0151` روی staging و negative test واقعی دو tenant؛
- تکمیل capability/quota matrix برای options، ML، backtest، screener، gold و
  delivery؛
- اتصال هر producer زنده به چرخهٔ `pending/confirmed` با timestamp معتبر بسته‌شدن کندل
  و قرارداد feed؛ تا آن زمان gate فعلی عمداً همهٔ خروجی‌های فاقد اثبات را pending نگه می‌دارد؛
- تکمیل lifecycle approval/drift/promotion و ثبت کامل وضعیت model registry؛
  read/filter و filesystem artifact اکنون owner-scoped هستند؛
- تقویم رسمی versioned تهران و تست تعطیلات؛
- restore drill روی دیتابیس ایزوله و runbook اپراتوری؛
- به‌روزکردن DB تست ایزوله تا head=`0151` و اجرای دوباره‌ی `alembic check`؛
- اجرای browser/E2E با API و PostgreSQL/Redis تست ایزوله‌ی فعال و بررسی console/network در مسیرهای اصلی؛
- اجرای تازه پس از اصلاحات owner-scope، AllSymbols، دفتر idempotency دسترسی رایگان،
  چرخهٔ pending/confirmed سیگنال و تست deterministic گیت tier، کل `tests/unit` را با
  `8,206 passed, 15 skipped, 215 deselected, 21 warnings` در `227.36s` سبز کرد.
  طول اجرای آن عمدتاً از سناریوهای سهمیه و burst با ساعت مجازی می‌آید و شکست نیست.
  اجرای متمرکز پس از probe با `115 passed` برای مسیرهای مالکیت/ML/AllSymbols و
  routeهای مرتبط سبز شد. این نتیجه همراه
  با frontend `702` تست، lint بدون خطا و build تولیدی سبز ثبت شده است؛
  benchmarkهای منبع‌دار بازار ایران همچنان لازم است.
- قراردادهای importer/migration/sync و loader fixture با تست‌های متمرکز سبز شدند
  و دو stress suite با `2 passed` در `35.57s` اجرا شدند؛ stressها اکنون از
  کل templateهای روزانه‌ی تاریخی پاک‌شده‌ی BrsApi استفاده می‌کنند، اما جایگزین replay
  رسمی چندبازاری بورس تهران/فرابورس/بورس کالا و زنجیره اختیار نیستند.
- تست آفلاین `tests/unit/brsapi/test_all_symbols_job_transport.py` از خود ورودی
  `BrsApiAllSymbolsJob.execute` عبور کرد و با transport شمارش‌پذیر محلی دقیقاً یک
  درخواست به مسیر AllSymbols، یک رکورد parse‌شده و بدون تماس بیرونی را تأیید کرد؛
  این شاهد، جایگزین اجرای live یا اثبات درج در PostgreSQL نیست.

تا آن زمان برچسب انتشار عمومی باید **No-Go** باقی بماند.

## الحاقیه‌ی پایداری عملیاتی

در کد فعلی نشانه‌هایی از idempotency ingestion، monitoring freshness، signal
snapshot و cancellation در برخی workerها وجود دارد؛ اما این ممیزی آن‌ها را به
یک قرارداد end-to-end و تست release-ready تبدیل‌شده تأیید نکرده است. موارد زیر
هنوز **ناقص/نیازمند فاز بعد** هستند:

- اتصال writer durable به worker واقعی historical catch-up و اجرای end-to-end آن در staging؛
- snapshot کامل point-in-time برای همه‌ی featureها، bid/ask، regime، نرخ و
  model checksum؛
- صف‌های مستقل و cancel/abort قابل مشاهده برای backtest/optimization/training؛
- override نسخه‌دار دامنه نوسان، کارمزد، halt و اعمال آن بر اساس تقویم رخداد؛
- journal کاربرمحور با schema مستقل برای یادداشت و feedback آموزشی؛
- اجرای واقعی backup زمان‌بندی‌شده، verify archive، retention و restore drill روی DB ایزوله؛
  jobهای backup و integrity اکنون زمان‌بندی شده‌اند اما به‌صورت پیش‌فرض/در این محیط اجرا نشده‌اند.

وجود implementation جزئی یا نام یک جدول/worker به‌تنهایی این قابلیت‌ها را
فعال و production-ready نمی‌کند؛ برای هر مورد باید contract test، داده‌ی تست
ایزوله و runbook عملیاتی اضافه شود.

## الحاقیه‌ی داده‌ی تاریخی TSETMC — 2026-12-04

`QuoteService.ingest_historical` که در snapshot قبلی placeholder بود، اکنون به
endpoint واقعی `TsetmcClient.get_closing_price_history` متصل است. ورودی بازه‌ی
تاریخ ISO بررسی می‌شود؛ instrument باید `ins_code` سمت سرور داشته باشد؛ پاسخ
فقط از آرایه‌ی واقعی `closingPriceHistory` خوانده می‌شود؛ تاریخ provider با
`parse_market_date` به‌صورت صریح به provenance میلادی/شمسی تبدیل می‌شود و مقدار
خام `dEven` نیز در `extra.provider_date` باقی می‌ماند. ردیف‌های خارج از بازه،
فاقد قیمت بسته‌شدن مثبت، مقدار عددی نامعتبر، حجم/ارزش نامعتبر یا OHLC ناسازگار
وارد pipeline نمی‌شوند.

نوشتن با کلید طبیعی `(symbol, date, timeframe)` و `bulk_save` انجام می‌شود؛
backend حافظه‌ای نیز اکنون همین semantics را دارد. تست‌های RED ابتدا پنج شکست
واقعی را روی placeholder نشان دادند و پس از اصلاح، تست سرویس/رپازیتوری `25
passed`، suite services/repositories `3,506 passed, 7 skipped, 34 deselected,
11 warnings`، Ruff و mypy سبز شدند. این اصلاح اتصال live یا اعمال migration را
اثبات نمی‌کند: DB جاری هنوز `0140` است و اجرای upsert روی PostgreSQL فقط پس از
اعمال migration موجود `0102`/head روی محیط ایزوله باید به‌صورت integration
تأیید شود.

## الحاقیه‌ی سازگاری SQLite در Watchlist — 2026-12-04

ممیزی runtime نشان داد کوئری enrichment در `WatchlistService` از PostgreSQL-only
`DISTINCT ON` استفاده می‌کند و در SQLite پس از دو خطای SQL به نتیجه‌ی خالی
fallback می‌کرد. این مسیر با queryهای dialect-aware اصلاح شد: PostgreSQL همان
رفتار `DISTINCT ON` را حفظ می‌کند و SQLite از `ROW_NUMBER()` با ترتیب
`fetched_at DESC, id DESC` استفاده می‌کند. مسیر enriched و snapshot-only هر دو
اصلاح شدند.

تست جدید با SQLite واقعی، انتخاب جدیدترین snapshot را تأیید کرد؛ تست‌های متمرکز
watchlist و ownership `13 passed` و suite کامل services `3,426 passed, 7
skipped, 34 deselected, 6 warnings` شد. Ruff و mypy نیز سبز هستند. این اصلاح
جایگزین تست PostgreSQL/Timescale واقعی در staging نیست.

## یافته‌ی legacy صندوق‌ها — 2026-12-04

در `FundService.__init__`، حتی با وجود `session`، repositoryهای NAV و holdings
به‌صورت `FundNavRepository()` و `FundHoldingRepository()` بدون session ساخته
می‌شوند؛ این دو repository فعلاً حافظه‌ای هستند. در مقابل، مسیر canonical
`/funds/v2` از `FundReadThroughService` و جداول persistent
`fund_nav_history`/`fund_holdings` استفاده می‌کند.

این مورد فعلاً به‌عنوان P2 باز ثبت شد و خودسرانه اصلاح نشد، چون نگاشت
`FundNAV.nav` به سه مقدار متفاوت NAV صدور، ابطال یا آماری در schema موجود
مشخص نیست و `FundHolding` نیز period/type لازم برای کلید persistent را ندارد.
تا تعریف این قرارداد، مسیر legacy نباید به‌عنوان persistence معتبر SaaS معرفی
شود؛ مسیر `funds/v2` مسیر معتبرتر و قابل ممیزی فعلی است.

## یافته‌ی scope مقایسهٔ مدل ML — 2026-12-04

در بازبینی مسیر `InferenceService.get_comparison` مشخص شد که خواندن مدل‌ها و
نسخه‌ها از `ml_models` و `ml_model_versions` بدون شرط مالک انجام می‌شد؛ این
موضوع می‌توانست metadata مدل tenant دیگر را در نمای مقایسه وارد کند. همچنین
fallback اجرای آموزشی درون‌پردازشی بدون `owner_id` از store سراسری استفاده
می‌کرد. ابتدا تست مالکیت قرمز اضافه شد و سپس هر دو query به ردیف‌های
عمومی/system یا `owner_id` احراز‌شده محدود شدند و fallback نیز owner-scoped شد.

شاهد تازه: تست متمرکز مالکیت مقایسه و loader، `18 passed`؛ رگرسیون کامل
`tests/unit/services`، `3,427 passed, 7 skipped, 34 deselected, 6 warnings`
در `43.18s`؛
Ruff و mypy برای فایل تغییرکرده سبز هستند. این اصلاح، lifecycle approval،
drift و promotion را کامل نمی‌کند؛ F-013 همچنان برای بتای SaaS باز است.

## guardrail انتقال مرحلهٔ artifact مدل — 2026-12-04

رجیستری درون‌پردازشی artifact پیش‌تر هر مقدار stage را می‌پذیرفت و می‌توانست
نسخهٔ `development` را مستقیماً `production` کند. با TDD، `promote` اکنون
stage را با enum مشترک اعتبارسنجی می‌کند و از گراف انتقال موجود در
`domain/ml/rules.py` پیروی می‌کند؛ بنابراین مسیر production باید از staging
عبور کند و rollback به staging رد می‌شود.

شاهد: `tests/unit/ml` برابر `86 passed, 2 skipped, 5 deselected`، Ruff و mypy
سبز. این فقط guardrail محلی است؛ برای تغییرات DB-backed باید از سرویس lifecycle
استفاده شود، چون رجیستری in-process به‌تنهایی approval و audit durable ندارد.

## رویدادهای durable چرخهٔ عمر ML — 2026-12-04

برای رفع شکاف ممیزی lifecycle، migration افزایشی `0151` و جدول
`ml_model_lifecycle_events` اضافه شد. مدل ORM شامل نسخهٔ مدل، مدل، مالک، actor،
نوع رویداد، مرحلهٔ قبلی/بعدی، دلیل، metrics محدود به JSON معتبر و drift score
است؛ مالک nullable مانده تا ردیف‌های عمومی/سیستمی در آینده قابل ثبت باشند، اما
سرویس mutation فعلی عمداً `owner_id` دقیق می‌خواهد و ردیف public/legacy را تغییر
نمی‌دهد.

`transition_model_version` ردیف نسخه را برای جلوگیری از race قفل می‌کند و برای
production یک approval مستقل ثبت می‌کند؛ تغییر مرحله و رویدادهای ممیزی در یک
unit of work ثبت و فقط flush می‌شوند و commit به caller واگذار شده تا rollback
هر دو را با هم انجام دهد. `rollback_model_version` فقط archived/deprecated را
به‌عنوان rollback صریح می‌پذیرد و آن هم approval مستقل می‌خواهد.
`record_model_drift` فقط observation ثبت می‌کند و تصمیم promote یا rollback
خودکار نمی‌گیرد. انتقال مستقیم development به production، self-approval، owner
نامعتبر، actor/reason تهی و metrics غیرقابل‌سریال‌سازی یا غیرمتناهی رد می‌شوند.

دو مسیر admin-only در `/ml/models/{version_id}/lifecycle` و
`/ml/models/{version_id}/rollback` به این سرویس متصل شده‌اند. approver از
درخواست آزاد پذیرفته نمی‌شود؛ عضویت فعال همان tenant، فعال‌بودن کاربر و نقش
admin/owner سمت سرور بررسی می‌شود و owner نسخه از token احراز‌شده می‌آید.
commit نیز فقط پس از موفقیت unit of work انجام می‌شود.

شواهد: تست TDD این قرارداد `10 passed`؛ مجموعهٔ ML/مالکیت
`104 passed, 2 skipped, 5 deselected`؛ رگرسیون endpoint/ML برابر
`472 passed, 15 deselected, 1 warning` و رگرسیون کامل services برابر
`3,427 passed, 7 skipped, 34 deselected, 6 warnings`؛ Ruff و mypy سبز هستند.
migration روی دیتابیس جاری اجرا نشده و scheduled job wiring، workflow کامل تأیید
انسانی، PostgreSQL integration واقعی، replay/concurrency
و اتصال drift monitor به تصمیم rollback هنوز پیش‌نیاز بتای SaaS هستند.

## اتصال عملیاتی مشاهدهٔ drift و قرارداد jobهای ML — 2026-12-04

سه job ثبت‌شدهٔ ML با امضای واقعی سرویس‌ها هم‌خوان نبودند: آموزش نام پارامترهای
قدیمی می‌فرستاد، inference آرگومان `instrument_id` را به متدی می‌داد که
`features` می‌خواهد، و evaluation متد ناموجود `TrainingService.evaluate` را
فراخوانی می‌کرد. این سه مسیر با حفظ fallback نام‌های قدیمی اصلاح شدند؛
evaluation اکنون فقط metricهای یک `training_run_id` موجود را می‌خواند و بدون
شناسهٔ اجرا fail-closed می‌شود.

`ModelDriftObservationJob` اکنون از رجیستری job قابل کشف است، `user_id` کانتکست
را مالک می‌گیرد، score را finite و عددی اعتبارسنجی یا از `DriftDetector` محاسبه
می‌کند، و observation را از مسیر `record_model_drift` در یک تراکنش ثبت می‌کند.
این job عمداً stage مدل را تغییر نمی‌دهد و rollback خودکار ندارد. چون قرارداد
انتخاب tenant/model/version و دادهٔ reference/new برای یک sweep سراسری هنوز در
مخزن تعریف نشده، آن را به‌صورت حدسی به scheduler وصل نکردیم؛ job برای اجرای
زمان‌بندی‌شدهٔ صریح آماده است اما tenant-wide monitoring هنوز وابستگی باز است.

شواهد تازه: چرخهٔ RED برای قرارداد jobها با `4 failed` به‌علت امضای اشتباه و
متد ناموجود شروع شد؛ پس از اصلاح، تست‌های قرارداد و drift `8 passed`، تست‌های
تکمیلی سرویس آموزش `22 passed`، Ruff سبز و mypy فایل ML job بدون خطا شد. پس از
ایزوله‌کردن lifecycle recorder، کل `tests/unit/jobs` برابر `288 passed` و
full `tests/unit` برابر `8,204 passed, 15 skipped, 215 deselected, 21 warnings`
در `282.89s` شد. این شواهد unit است و جای integration ایزولهٔ PostgreSQL/Redis
را نمی‌گیرد.

## ایزولاسیون lifecycle recorder در unit tests — 2026-12-04

مشخص شد `JobDispatcher` در تست‌های queue از recorder سراسری استفاده می‌کند و
در صورت وجود `DATABASE_URL` برنامه، تست unit به جدول `job_runs` واقعی وصل می‌شود؛
این موضوع با شناسهٔ ثابت `job-fixed-1` به duplicate key و اثر بیرونی منجر شد.
فایل `tests/unit/jobs/conftest.py` اکنون recorder را فقط در محدودهٔ unit jobها
با یک fake بی‌اثر جایگزین می‌کند. منطق production recorder تغییر نکرده و تست‌های
واقعی job همچنان sessionهای خودشان را با mock کنترل می‌کنند.

شاهد: تست retry ابتدا به recorder واقعی رسید؛ پس از ایزولاسیون، رگرسیون queue،
dispatcher و registry `44 passed` و کل `tests/unit/jobs` برابر `288 passed` در
`32.58s` شد. این فقط ایمنی unit suite را ثابت می‌کند و جایگزین integration تست
با PostgreSQL آزمایشی نیست.

قرارداد اجرای کنترل‌شده، پیش‌نیازها، payload، مسیر بررسی event و مرزهای فعلی
در `docs/runbooks/ml-drift-observation.md` ثبت شده است.

## اصلاح قرارداد jobهای بک‌تست — ۱۴۰۵-۰۹-۱۳

در ممیزی مسیر worker مشخص شد `BacktestExecutionJob` هنوز امضای قدیمی
`BacktestService.run` را با نام پارامترهای نامعتبر فراخوانی می‌کند و
`BacktestOptimizationJob` متد موجودنبودۀ `optimize` را صدا می‌زند. این دو مسیر
با تست قرمز بازتولید شدند. اکنون job اجرا به `run_backtest` با تاریخ ISO، نماد،
پارامتر استراتژی، سرمایه و منبع داده متصل است؛ job بهینه‌سازی grid و تاریخ را
اعتبارسنجی می‌کند و از wrapper جدید سرویس استفاده می‌کند که دادهٔ تاریخی
ذخیره‌شده را بار می‌کند و `WalkForwardOptimizer` واقعی را اجرا می‌کند.

شواهد: تست‌های متمرکز job و سرویس `24 passed`، کل `tests/unit/jobs` برابر
`293 passed`، Ruff سبز و mypy بدون خطا. اجرای optimizer روی دادهٔ واقعی و
PostgreSQL ایزوله انجام نشده و بخشی از بلوکر محیط است.

پس از این اصلاح، رگرسیون کامل `tests/unit/services` نیز با
`3431 passed, 7 skipped, 34 deselected, 6 warnings` در `43.66s` سبز شد. لاگ‌های
هشدار این اجرا از سناریوهای منفیِ قطع وابستگی‌ها در خود تست‌هاست و شکست تستی
ثبت نشد.

اسکریپت diagnostic دادهٔ زنده نیز اصلاح شد: روی Windows پیش از این هنگام چاپ
علامت Unicode با `cp1252` متوقف می‌شد. تنظیم UTF-8 و timeout bounded با تست
focused دوگانه و Ruff/compileall تأیید شد. اجرای واقعی endpointها به‌علت در
دسترس نبودن API محلی `0 OK / 44 FAIL` داد و عمداً به‌عنوان pass گزارش نمی‌شود.

رگرسیون کامل Python unit پس از اصلاحات نهایی نیز اجرا شد و با نتیجهٔ
`8205 passed, 15 skipped, 215 deselected, 21 warnings` در `239.55s` پایان یافت.
هشدارها از سناریوهای منفیِ عمدیِ قطع provider/Redis/DB، rate limit و startup
است. اسکن route/auth شامل `763` عملیات router و `8` مسیر سطح app بود و با پیام
`Router auth audit OK` پایان یافت. این شاهد جایگزین تست integration چندمستأجری
روی PostgreSQL جداگانه نیست.

اسکریپت ممیزی دسترسی زنده اکنون timeout هر endpoint را به‌صورت bounded از
پارامتر `--timeout` می‌گیرد. تست focused آن `2 passed`، Ruff و compileall سبز
شدند. اجرای واقعی با `--timeout 0.2` در زمان محدود پایان یافت و `0 OK / 44
FAIL` و `0` رکورد گزارش کرد؛ علت، اجرا نبودن API محلی بود و از این نتیجه هیچ
موفقیت یا شکست منطقی endpoint استنتاج نمی‌شود.
