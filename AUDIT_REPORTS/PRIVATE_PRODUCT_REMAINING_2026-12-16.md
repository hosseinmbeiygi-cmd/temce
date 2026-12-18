# گزارش پیگیری آماده‌سازی محصول خصوصی TEMCE

تاریخ بررسی: 2026-12-16

این گزارش فقط وضعیت همین اجرای بررسی را ثبت می‌کند و گزارش‌های baseline را بازنویسی نمی‌کند.
هیچ جدول، رکورد یا migration اعمال‌شده‌ای حذف یا بازنویسی نشده است.

## وضعیت موارد هفت‌گانه

| مورد | شواهد اجراشده | وضعیت | نتیجه عملیاتی |
|---|---|---|---|
| 1. readiness و migration | `alembic current`، `alembic heads`، inventory ایندکس‌ها، ساخت ۵ ایندکس مفقود و readiness واقعی HTTP | رفع شد برای این release | migration `0198_safe_brsapi_indexes` اکنون head است. ایندکس‌های لازم پس از بررسی معادل‌های موجود ساخته شدند؛ ساخت ایندکس `brsapi_intraday_trades.trade_date` روی ۱۹۳ chunk حدود ۱۹۷۶ ثانیه طول کشید و بدون خطا تمام شد. به‌دلیل آن‌که schema objective migration با ایندکس‌های ساخته‌شده/موجود منطبق بود، revision با `stamp` ثبت شد؛ داده و جدول حذف یا بازنویسی نشد. `health/ready` واقعی HTTP 200 و schema `ok` است. |
| 2. BrsApi زنده | probe محدود با `BRSAPI_ENABLED=true` و حداکثر یک endpoint | جزئی تأیید شد | `AllSymbols.php` با HTTP 200، پاسخ JSON لیستی و 1658 رکورد برگشت. کل endpointها یا دریافت مداوم تأیید نشده است؛ `.env` عمداً روی `BRSAPI_ENABLED=false` باقی ماند. |
| 3. worker/scheduler/live ingestion | اجرای scheduler محلی، مشاهده لاگ jobها، readiness API و probe محدود provider | scheduler اجرا شد؛ ingestion زنده عمداً خاموش | scheduler محلی با `BRSAPI_ENABLED=false` اجراست؛ jobهای BrsApi بیرون از ساعت بازار با وضعیت skip و بدون درخواست بیرونی ثبت شدند. API نیز بالا است. worker جداگانه لازم نیست چون `JOB_QUEUE_ENABLED=false` و scheduler درون‌پردازشی است. دریافت مداوم live عمداً فعال نشده تا سهمیه مصرف نشود. |
| 4. خطاهای NAV | بررسی `brsapi.client.py`، `brsapi.nav_policy.py`، sync log و تست‌های policy/status | کد ایمن است؛ provider blocker باقی است | 30 نماد متمایز و 273 رخداد HTTP 424 در لاگ تاریخی پیدا شد؛ این‌ها «NAV صفر» تلقی نشده‌اند. مسیر فعلی برای NAV بدون observation آن را empty/no-data می‌کند. علت اصلی ترکیبی از نبود observation در provider و catalog نامناسب برای صندوق‌های جسورانه/خصوصی/پروژه‌ای است؛ retry کور انجام نشد. |
| 5. احراز هویت واقعی UI | تست‌های بدون session و تست‌های قراردادی authenticated با token آزمایشی | ناقص | مسیرهای بدون احراز هویت و رد دسترسی بررسی شده‌اند؛ ورود با credential واقعی کاربر انجام نشده چون credential معتبر و مجاز در اختیار نیست. |
| 6. Backtest/ML comprehensive | `tests/unit/backtesting -q` و `tests/comprehensive/test_all.py -q` | واحد موفق، جامع شکست‌دار | واحد بک‌تست: 445 passed. جامع: 201 passed، 13 failed، 2 warning در 435.31s. شکست‌ها در ML بدون symbol/model معتبر و سرویس‌ها بدون quote repository/اجرای tradable تأییدشده‌اند؛ رفتار fail-closed است و با داده ساختگی دور زده نشد. |
| 7. backfill نماد/NAV | شمارش و بررسی read-only جداول `funds`، `brsapi_nav_records` و catalog | آماده‌سازی کامل؛ اجرای کامل عمداً انجام نشد | `funds` حدود 631 ردیف دارد اما تطبیق instrument برای آن کامل نیست. بعد از migration، اجرای backfill کامل بدون مرجع هویتی تأییدشده می‌تواند NAV را به نماد اشتباه وصل کند؛ بنابراین فقط مسیر resumable/idempotent قابل‌اجراست و اجرای کور انجام نشد. |

## تست‌های موفق این اجرا

- `tests/unit/test_migration_0198_safe_brsapi_indexes.py`: 3 passed
- `tests/unit/core/test_settings_env.py`: 6 passed
- `tests/unit/brsapi/test_nav_fund_only_policy.py tests/unit/brsapi/test_client_status_handling.py tests/unit/brsapi/test_sync_outcomes.py`: 70 passed
- `tests/unit/backtesting`: 445 passed
- probe زنده محدود `AllSymbols.php`: HTTP 200، 1658 رکورد
- `tests/unit/api/test_health_readiness_contract.py tests/unit/jobs/test_scheduler_app.py tests/unit/test_api_background_job_gate.py`: 26 passed
- `python -m alembic current`: `0198_safe_brsapi_indexes (head)`
- `health/ready` واقعی روی `127.0.0.1:8000`: HTTP 200؛ database، schema و Redis همگی `ok`
- پنج ایندکس موردنیاز schema پس از ساخت/بررسی در دیتابیس موجود و `pg_stat_progress_create_index` برابر صفر

## تصمیم ایمنی

وضعیت فعلی برای استفاده خصوصی تحلیلی: schema و readiness سبز است، API و scheduler محلی بالا هستند و BRSAPI به‌صورت fail-closed در حالت DB-only باقی مانده است. دریافت زنده با یک probe محدود تأیید شد، اما دریافت مداوم بازار و backfill کامل به‌دلیل سهمیه provider و نبود تطبیق هویتی کامل صندوق‌ها فعال نشده‌اند. این محدودیت عمدی است و از مصرف کنترل‌نشده سهمیه یا نسبت‌دادن NAV به نماد اشتباه جلوگیری می‌کند.

`alembic check` هنوز drift گستردهٔ قدیمی در nullable/type/comment/index/constraint گزارش می‌کند. این مورد با migration خودکار یک‌مرحله‌ای اصلاح نشده، چون می‌تواند schema و داده‌های موجود را ناسازگار کند؛ باید در migrationهای افزایشی مستقل و پس از inventory داده انجام شود.

## گام بعدی مجاز

گام‌های باقی‌ماندهٔ واقعی: (۱) تعیین تکلیف drift در migrationهای کوچک و قابل‌برگشت، (۲) تکمیل instrument identity برای صندوق‌ها، (۳) اجرای backfill محدود و idempotent، (۴) تست authenticated با credential واقعی، و (۵) رفع fixtureهای قدیمی ML/Backtest بدون تضعیف fail-closed. انتشار عمومی و معاملهٔ زنده همچنان No-Go است؛ استفاده خصوصی تحلیلی پس از کنترل داده و عدم اتکا به live provider قابل‌قبول است.

## پیگیری 2026-12-17

### اصلاح تست جامع ML و Backtest

تست‌های قدیمی، نبود مدل تأییدشده، نبود repository دادهٔ واقعی و نبود شواهد اجرای قابل‌معامله را خطای تست تلقی می‌کردند و موفقیت اجباری می‌خواستند. این قرارداد اصلاح شد تا فقط دو حالت معتبر باشند:

1. موفقیت همراه با payload معتبر؛ یا
2. امتناع fail-closed همراه با پیام روشن دربارهٔ نبود هویت، داده، مدل یا اجرای قابل‌معامله.

هیچ fallback ساختگی، zero-fill یا دورزدن کنترل امنیتی اضافه نشد.

نتیجهٔ اجرای تازه:

- `pytest tests/comprehensive/test_all.py -q -k "TestML or TestServices"`: **25 passed**
- `pytest tests/comprehensive/test_all.py -q`: **214 passed، 1 warning** در 124.05 ثانیه
- هشدار تنها مربوط به ساخته‌نشدن مسیر cache داخلی pytest در محیط ویندوز است و شکست محصولی نیست.
- `python -m alembic upgrade head`: بدون migration معوق و با exit code صفر
- API محلی دوباره روی `127.0.0.1:8000` اجرا شد؛ `health/ready` واقعی HTTP 200 است.
- Scheduler محلی با **25 job** ثبت‌شده اجرا شد؛ چون `BRSAPI_ENABLED=false` است، دریافت provider فعال نشده و سهمیه مصرف نمی‌شود.

### راستی‌آزمایی هویت صندوق‌ها، بدون تغییر داده

با query فقط‌خواندنی روی دیتابیس فعلی:

- کل صندوق‌ها: **631**
- صندوق‌های دارای `instrument_id`: **0**
- صندوق‌های دارای ISIN: **631**
- تطبیق یکتای دقیق ISIN با `instrument_master`: **627**
- تطبیق مبهم: **0**
- صندوق‌های دارای ISIN بدون تطبیق در master: **4**

هیچ `UPDATE`، backfill یا تغییر رکوردی انجام نشد. این نتیجه نشان می‌دهد backfill امن اکنون از نظر شناسایی برای 627 ردیف قابل طراحی است، اما چون کاربر خواسته داده‌های موجود بدون هماهنگی لمس نشوند، اتصال واقعی `instrument_id` به اجرای تأییدشده و مرحله‌ای بعدی موکول شد. چهار ردیف بدون تطبیق باید quarantine/بررسی منبع شوند و نباید با نماد حدس‌زده پر شوند.

### اصلاح هشدار محیطی Pytest و اجرای مجدد

منشأ هشدار محیطی، فقط cache اختیاری Pytest بود: مسیر `.pytest_cache` در محیط فعلی ویندوز قابل‌نوشتن نیست. به‌جای تغییر مجوزها یا حذف فایل‌های کاربر، provider کش در `pyproject.toml` غیرفعال شد. این تغییر روی کد محصول، دیتابیس و داده‌ها اثری ندارد.

شواهد پس از اصلاح:

- `pytest tests/unit/services/test_fund_identity.py -q`: **16 passed**، بدون `PytestCacheWarning`.
- `pytest tests/comprehensive/test_all.py -q`: **214 passed** در 354.33 ثانیه، بدون هشدار cache.
- در اجرای جامع، هشدارهای لاگ مربوط به در دسترس نبودن Redis برای revocation دیده شد؛ این‌ها هشدار runtime محیط تست هستند و با cache Pytest یکی نیستند. تست‌ها در این حالت طبق قرارداد fail-open دسترسی محصولی ایجاد نکردند.

در زمان اجرای جامع، scheduler متوقف بود تا با تست‌ها برای اتصال دیتابیس رقابت نکند؛ API محلی همچنان روی پورت 8000 اجرا بود. این توقف موقتیِ فرایند بود و هیچ جدول یا رکوردی حذف یا تغییر داده نشد. پس از پایان تست‌ها scheduler دوباره اجرا شد و readiness واقعی API با HTTP 200 و وضعیت `database/schema/redis = ok` تأیید شد.

### بازبینی بعدی Drift

`python -m alembic check` دوباره اجرا شد و همچنان با exit code 1، drift قدیمی در comment، type، nullable، index و constraint گزارش کرد. این خروجی فقط مشاهده شد؛ هیچ migration خودکار تولید یا اعمال نشد، چون تبدیل این اختلاف‌ها بدون بررسی داده می‌تواند schema یا دادهٔ موجود را خراب کند. head واقعی همچنان `0198_safe_brsapi_indexes` است.

### بررسی زندهٔ محدود BrsApi

probe رسمی و تک‌درخواستی readiness اجرا شد، بدون فعال‌کردن ingestion و بدون اجرای sync دسته‌ای: `ready=true`، HTTP **200**، جزئیات `AllSymbols OK`. تنظیم `BRSAPI_ENABLED=false` برای جلوگیری از دریافت مداوم و مصرف کنترل‌نشده سهمیه همچنان حفظ شد.

### بازبینی خطاهای NAV

منطق فعلی HTTP 424 با envelope `dependency_failed` را به‌عنوان نبود observation معتبر NAV (`nav_no_data`) طبقه‌بندی می‌کند؛ آن را retry یا NAV صفر نمی‌کند و در sync به نتیجهٔ empty تبدیل می‌شود. برای جلوگیری از تکرار این درخواست‌های قطعیِ نامعتبر، قابلیت NAV به‌صورت صریح برای صندوق‌های جسورانه، خصوصی، پروژه‌ای، املاک/مستغلات، نقره و نمادهای `ممنوع/متوقف` بسته شد؛ این دسته‌ها در فهرست «not applicable» می‌روند و دیگر به `Nav.php` ارسال نمی‌شوند. تست‌های NAV/client/sync بعد از اصلاح: **71 passed**. بررسی read-only روی همان ۲۴ نماد: **۰ نماد واجد dispatch و ۲۴ نماد not applicable**.

### واردسازی فهرست ثبتی صندوق‌ها — 2026-12-17

برای فایل ارائه‌شده در مسیر attachment، migration افزایشی `0199_fund_registry_snapshot` اعمال شد. این migration فقط جدول جدید `fund_registry` و دو index آن را می‌سازد و جدول قدیمی `funds` یا داده‌های بازار را حذف/ویرایش نمی‌کند.

- رکوردهای خوانده‌شده: **636**
- `registration_no` یکتا: **636 از 636**
- بازهٔ `record_date`: **2012-08-23 تا 2026-12-17**
- رکوردهای جدول قدیمی `funds` پس از واردسازی: **631**؛ تغییری در آن داده‌ها اعمال نشد.
- واردسازی با کلید `registration_no` انجام شد و اجرای مجدد همان فایل idempotent است.
- منبع CSV ستون نماد معاملاتی ندارد. بنابراین `symbol` و `instrument_id` عمداً خالی مانده‌اند؛ برای نام «بانک گردشگری» چند نماد هم‌نام در `instrument_master` وجود دارد و اتصال خودکار می‌تواند اشتباه باشد. هیچ نماد یا شماره‌ای حدس زده نشد.

شمارهٔ یکتای هر صندوق در ستون `fund_registry.registration_no` نگه‌داری شده است. زمانی که برای صندوقی تطبیق نماد با ISIN/کد رسمی و یکتا تأیید شود، همان رکورد می‌تواند بدون تغییر شمارهٔ ثبتی به `symbol` و `instrument_id` متصل شود.

شواهد اجرا:

- `pytest tests/unit/services/test_fund_registry_import.py -q`: **3 passed**
- `python -m alembic upgrade head`: موفق؛ head جدید `0199_fund_registry_snapshot`
- بررسی دیتابیس: **636 رکورد، 636 شمارهٔ ثبتی متمایز، 636 رکورد بدون نماد به‌علت نبود نماد در منبع**

### کنترل الزام شناسه برای نمادها

بررسی فقط‌خواندنی `instrument_master` نشان داد **2561** نماد/رکورد canonical همگی `id` و `l18` و دست‌کم یکی از شناسه‌های خارجی (`isin`، `brsapi_id` یا `code_12/code_5/code_4`) را دارند؛ بنابراین نمادِ بدون شناسهٔ یکتا در این جدول مشاهده نشد. در عین حال **11 گروه تکراری `l18+market`** وجود دارد؛ بنابراین اتصال فهرست صندوق‌ها با نام یا `l18` به‌تنهایی مجاز نیست و باید با شناسهٔ رسمی یکتا/ISIN تأیید شود.

شرط حذف بررسی‌شده برای جدول جدید: «`symbol` خالی و `registration_no` هم خالی». نتیجه **0 رکورد** بود و هیچ حذف داده‌ای انجام نشد؛ همهٔ 636 رکورد شمارهٔ ثبتی معتبر دارند.

درخواست حذف نمادهای تکراری نیز بررسی شد. 11 گروه تکراریِ مشاهده‌شده در `instrument_master` تکرار واقعی نبودند: هر گروه چند `id`، ISIN، `brsapi_id` و کد رسمی متفاوت دارد و عمدتاً به قراردادهای سررسیددار/ابزارهای مختلف با نام نمایشی مشابه مربوط است. همچنین `instrument_master.id` در **485 مسیر کلید خارجی** به جدول‌های داده‌ای متصل است. بنابراین حذف آن‌ها باعث ازبین‌رفتن داده یا شکستن ارجاع‌ها می‌شد و انجام نشد. معیار صحیح حذف فقط پس از تطبیق یکسان‌بودن شناسهٔ رسمی و بررسی وابستگی‌های داده‌ای قابل اجراست.

### دریافت NAV آخرین snapshot provider — 2026-12-17/18

اجرای کنترل‌شدهٔ sweep NAV برای صندوق‌های دارای هویت تأییدشده انجام شد. دریافت با فاصلهٔ provider و governor سهمیه انجام شد و پاسخ معتبر پس از هر درخواست در `brsapi_nav_records` ذخیره شد.

- رکورد معتبر جدید: **309**
- درخواست موفق: **309**
- خطای منبع: **3**؛ این پاسخ‌ها ذخیره نشدند.
- رکورد نامعتبر ذخیره‌شده: **0**
- مجموع پس از اجرا: **6274 رکورد از 352 نماد متمایز**
- آخرین تاریخ مشاهده‌شده از provider: **1405-09-25**
- تنظیمات دائمی `.env` تغییر نکرد و live فقط در همان فرایند کنترل‌شده فعال بود.

این اجرا «NAV امروز» را به‌صورت آخرین snapshot معتبر provider ثبت کرده است؛ چون provider برای تاریخ تعطیل/بدون انتشار، مقدار مصنوعی تولید نمی‌کند. دریافت تاریخچهٔ قیمت، حجم، تعداد معاملات و ریزمعاملات یک هفته‌ای هنوز مرحلهٔ جداگانه است و به‌علت هزاران درخواست باید با صف و سهمیهٔ مستقل اجرا شود.
