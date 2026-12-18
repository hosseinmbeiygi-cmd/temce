# گزارش یکپارچهٔ ممیزی و پاک‌سازی مستندات TEMCE

تاریخ بررسی: ۲۰۲۶-۱۲-۱۳ — منطقهٔ زمانی تهران
دامنه: مستندات، راهنماهای اجرایی، گزارش‌های ممیزی، مسیرهای BrsApi و تست‌های مرتبط
هدف: کاهش پراکندگی مستندات بدون از دست دادن شواهد تاریخی، همسان‌سازی اسناد فعال با کد واقعی، و قابل‌اجرا کردن راهنماهایی که اپراتور به آن‌ها اتکا می‌کند.

## نتیجهٔ اجرایی

مستندات به دو دسته تفکیک شد:

1. **سند فعال/اجرایی:** باید با کد فعلی همسان باشد و مسیر اجرایی قابل‌آزمون داشته باشد.
2. **شاهد تاریخی ممیزی:** برای فهم تصمیم‌ها، خطاهای قبلی و اصلاحات گذشته ارزش دارد، اما نباید به‌عنوان وضعیت فعلی محصول خوانده شود.

یک فایل تکراری دقیق حذف شد. گزارش‌های ممیزی تاریخی، از جمله گزارش baseline محصول، حذف یا بازنویسی نشدند؛ چون حاوی شواهد یکتا هستند یا از سند دیگری به آن‌ها ارجاع داده شده است.

## موجودی بررسی‌شده

| ناحیه | تعداد فایل سندی | tracked | تصمیم |
|---|---:|---:|---|
| `docs/` | ۲۰۵ | ۱۸۶ | اسناد فعال اصلاح شدند؛ اسناد تاریخی نگه داشته شدند |
| `AUDIT_REPORTS/` | ۱۰۹ | ۱۰۳ | شواهد ممیزی نگه داشته شد؛ baseline محافظت شد |
| `report/` | ۱۴ | ۱۴ | برنامه‌ها و ماتریس‌های قبلی نگه داشته شد |
| `audit/` | ۳۵ | ۰ | عمدتاً خروجی ممیزی محلی/تولیدی؛ تکراری حذف شد |
| `deep_dive/` | ۱۴ | ۱۴ | deep-dive تاریخی با برچسب زمانی نگه داشته شد |
| `new_reports/` | ۰ سند متنی | ۰ | موردی برای حذف نبود |

## اسناد فعال و تطبیق با کد

| سند | کد/تنظیمات مرجع | تست یا بررسی | وضعیت |
|---|---|---|---|
| `docs/ARCHITECTURE.md` | `apps/api/endpoints/`, `jobs/`, `migrations/versions/` | شمارش فایل‌ها و بررسی head مخزن | اصلاح شد؛ head مخزن `0195_alert_null_scope_uniqueness` و ۱۶۶ فایل migration ثبت شد |
| `docs/DATA_INGESTION_DATABASE_README.md` | `brsapi/`, `ingestion/`, `repositories/`, `instrument_master` | بررسی مسیر parser، provenance، quota و import | با وضعیت فعلی هم‌راستا؛ ادعاهای provider خارجی همچنان نیازمند credential/محیط واقعی‌اند |
| `docs/BRSAPI_TEST_GUIDE.md` | `tests/test_brsapi_manual.py` و مدل‌های `brsapi_*` | اجرای `--list` و بررسی import/جدول‌ها | اصلاح و قابل‌اجرا شد |
| `brsapi/README.md` | `brsapi/config.py`, `rate_limiter.py`, `budget.py` | تطبیق سقف‌های کد و تست نگهبان | اصلاح شد؛ ۵۰۰۰ روزانه و ۱۰۰۰ در پنجرهٔ پنج‌دقیقه‌ای |
| `docs/API_RATE_LIMIT_REPORT.md` | `brsapi/rate_limiter.py`, `budget.py` | تطبیق سناریوها با تست‌های فعلی | اصلاح شد؛ ادعای قدیمی ۴۰۰۰ به‌عنوان override توضیح داده شد |
| `docs/runbooks/PRIVATE_SINGLE_USER.md` | تنظیمات private mode و BrsApi | بررسی نام تنظیمات و fail-closed | نگه داشته شد؛ قرارداد provider باید از پنل حساب تأیید شود |

## اصلاحات واقعی در کد

### ابزار تست دستی BrsApi

فایل `tests/test_brsapi_manual.py` با دستور مستندشدهٔ زیر اجرا می‌شود:

```text
python tests/test_brsapi_manual.py --list
```

در Windows پکیج `brsapi` resolve نمی‌شد و خروجی فارسی ممکن بود با `UnicodeEncodeError` متوقف شود. مسیر ریشهٔ مخزن به‌صورت محدود و محلی به `sys.path` اضافه شد و stdout روی UTF-8 با جایگزینی خطای امن تنظیم شد. این تغییر فقط ابزار اپراتوری را قابل‌اجرا می‌کند و هیچ credential یا داده‌ای را تغییر نمی‌دهد.

### سند زمان‌بندی BrsApi

کامنت قدیمی در `brsapi/jobs/registry.py` مقدار `300 req/5min, 1500/day` را ادعا می‌کرد، در حالی‌که گاورنر و تنظیمات فعلی سقف مشترک ۱۰۰۰/۵ دقیقه و ۵۰۰۰/روز دارند. کامنت با رفتار واقعی همسان شد.

### تست نگهبان مستندات

فایل `tests/unit/test_documentation_contracts.py` اضافه شد تا موارد زیر دوباره بی‌صدا کهنه نشوند:

- head و شمارش‌های معماری فعلی؛
- مسیر واقعی ابزار تست دستی و نام جدول‌های واقعی؛
- حذف endpointهای 24h منسوخ از راهنمای فعال؛
- سقف‌های سخت ۵۰۰۰/۱۰۰۰ در سند و کد.

### دریافت زنده و ذخیره‌سازی

- اجرای ۱۴عملیاتی updater ابتدا به‌دلیل `BRSAPI_ENABLED=false` fail-closed شد؛
  هیچ تماس زنده یا درج دیتایی در آن مرحله انجام نشد.
- اجرای محدود با فعال‌سازی موقت live به provider رسید و پاسخ ۲۰۰ برای
  AllSymbols گرفت، اما هنگام bulk upsert بزرگ متوقف شد؛ بنابراین برای آن اجرا
  موفقیت ذخیره‌سازی ادعا نمی‌شود.
- علت قابل‌اصلاح پیدا شد: مقدار پیش‌فرض `_sync_bulk` می‌توانست truncate را
  فعال کند و با گیت ایمنی دیتابیس برخورد می‌کرد. مقدار پیش‌فرض به `False` تغییر
  کرد تا refreshها upsert باشند و جدول موجود حذف/خالی نشود.
- پس از اصلاح، اجرای واقعی `Index(type=1)` با سقف یک درخواست موفق شد: updater
  یک رکورد دریافت و commit کرد. بررسی read-only پس از اجرا نشان داد جدول
  `brsapi_index_values` دارای ۸۰۷۸ ردیف است.
- اجرای مجدد واقعی `AllSymbols` پس از اصلاح نیز کامل شد: پاسخ ۱۱۴۱ رکوردی در
  ۵ batch ذخیره شد، هر ۵ batch commit شد، نتیجه `1 success / 0 failed / 0
  errors` بود و زمان کل حدود ۱۰ دقیقه ثبت شد. هم‌زمانی import ریزمعاملات ادامه
  داشت و متوقف نشد.
- اجرای کنترل‌شدهٔ چند endpoint با فرمان `--tables all --symbols 1
  --daily-limit 20 --skip-502` نیز آغاز شد. `AllSymbols` با ۱۱۴۸ رکورد در ۵
  batch، شاخص‌های نوع ۱ و ۲، Options با ۱۹۹۵ رکورد، IME Futures با ۱۹، IME
  Options با ۱۷۸، IME Certificates با ۱۳، IME Funds با ۵۸، Commodities با ۱۴،
  Cryptocurrencies با ۲۵۲۵ و Gold/Currency با ۹ رکورد موفق شدند. درخواست
  Gold_Currency_Pro پاسخ provider ناموفق داد و تاریخچهٔ نمادمحور آن بدون ادعای
  موفقیت باقی ماند؛ اجرای ممیزی برای جلوگیری از انتظار نامحدود متوقف شد.
- برای جلوگیری از تکرار این توقف، فراخوانی‌های تاریخچهٔ Gold_Currency_Pro در
  updater دارای timeout بیرونی مستقل شدند و خطا را به‌عنوان شکست همان endpoint
  ثبت می‌کنند؛ جدول‌ها و داده‌های موجود حذف نمی‌شوند.
- لاگ transport نیز طوری تنظیم شد که URL شامل API key را چاپ نکند. لاگ‌های
  موقت اجرای این probe که قبل از اصلاح ممکن بود URL حساس داشته باشند حذف شدند.

## حذف‌ها و موارد نگه‌داشته‌شده

### حذف‌شده

| فایل | دلیل |
|---|---|
| `audit/frontend.md` | hash آن دقیقاً با `audit/alerts-detail/frontend.md` یکسان بود؛ فایل تکراری و untracked/ignored بود و هیچ ارجاع مستقیمی به آن پیدا نشد |
| `AUDIT_REPORTS/FULL_ANALYSIS_20261110.md` | گزارش قدیمیِ superseded بود؛ یافته‌های یکتای آن دربارهٔ مدارشکن، rowcount، constraint idempotency و ثابت‌های بازار ایران در همین گزارش و گزارش ممیزی ۱۲ نوامبر ثبت شد و ارجاع آن نیز اصلاح شد |

### حذف‌نشده، با دلیل

- `AUDIT_REPORTS/PRODUCTIZATION_AUDIT_20261202/REPORT.md`
- `AUDIT_REPORTS/PRODUCTIZATION_AUDIT_20261202/FINDINGS-DETAIL.md`

این دو سند baseline محافظت‌شده‌اند و طبق قرارداد پروژه نباید بازنویسی یا حذف شوند.

گزارش‌های تاریخ‌دار دیگر، مانند `AUDIT_REPORTS/MODULAR_TEMCE/`، یافته‌های یکتایی دارند و نگه داشته شدند. محتوای `FULL_ANALYSIS_20261110.md` در این گزارش و گزارش ممیزی ۱۲ نوامبر تثبیت شد؛ بنابراین آن فایل قدیمی حذف شد و ارجاع مستقیم آن اصلاح شد.

فایل‌های `deep_dive/`، `report/` و `AUDIT_REPORTS/MODULAR_TEMCE/` نیز برنامه، روش بررسی و شواهد تغییرات گذشته را نگه می‌دارند. این‌ها سند اجرایی روزمره نیستند و نباید با وضعیت فعلی اشتباه شوند.

## آزمون‌ها و شواهد اجرا

| فرمان | نتیجه |
|---|---|
| `python tests/test_brsapi_manual.py --list` | موفق؛ ۱۴ بخش واقعی و نام جدول‌های ORM چاپ شد؛ بدون تماس شبکه و بدون نوشتن DB |
| `python tests/test_brsapi_manual.py --test` | موفق؛ probe زنده به BrsApi پاسخ معتبر داد و ۱۴ آیتم دریافت شد؛ بدون نوشتن DB |
| `python scripts/brsapi_full_update.py --tables index --daily-limit 1 --skip-502` | موفق؛ یک دریافت زنده و commit یک رکورد؛ عملیات دوم به سقف محلی رسید و fail-closed شد |
| `python scripts/brsapi_full_update.py --tables symbols --daily-limit 1 --skip-502` | موفق؛ ۱۱۴۱ رکورد در ۵ batch commit شد، ۰ خطا |
| query read-only روی `brsapi_index_values` | موفق؛ ۸۰۷۸ ردیف پس از اجرای probe مشاهده شد |
| `python -m pytest tests/unit/test_documentation_contracts.py -q` | موفق: ۳ تست پاس شد |
| `python -m pytest tests/unit/test_brsapi_full_update_safety.py -q` | موفق: ۹ تست پاس شد؛ سقف ۵۰۰۰/۱۰۰۰، ممنوع‌بودن truncate، commit مرحله‌ای و timeout بررسی شد |
| `python -m pytest tests/unit/brsapi/test_iran_rates_provider.py -q` | موفق: ۶ تست؛ نگاشت نرخ‌ها، fallback، ذخیره‌سازی و bypass proxy بررسی شد |
| `python -m pytest tests/unit/test_brsapi_full_update_safety.py tests/unit/brsapi/test_iran_rates_provider.py tests/unit/test_documentation_contracts.py -q` | موفق: ۱۸ تست پاس شد؛ یک هشدار cache محیطی |
| `ruff check brsapi/providers/iran_rates.py brsapi/services/sync_service.py scripts/brsapi_full_update.py tests/unit/brsapi/test_iran_rates_provider.py tests/unit/test_brsapi_full_update_safety.py` | موفق؛ `All checks passed` |
| sync واقعی `IranRatesProvider` به دیتابیس | موفق؛ ۱۰ رکورد طلا و ۵۵ رکورد ارز در `brsapi_gold_currency_pro_prices` |
| `python scripts/private_single_user_preflight.py` | ناموفقِ کنترل‌شده؛ فقط تأیید نام دیتابیس خصوصی (`DATABASE_URL`) باقی است |
| `python -m pytest tests/unit -q` | در مهلت عملیاتی بدون خروجی نهایی ماند و متوقف شد؛ موفق اعلام نمی‌شود |
| `mypy ...` و `alembic check` | در مهلت عملیاتی خروجی نهایی ندادند؛ موفق اعلام نمی‌شوند |
| `python -m py_compile tests/test_brsapi_manual.py brsapi/jobs/registry.py` | موفق |
| `python scripts/brsapi_full_update.py --tables all --symbols 1 --daily-limit 20 --skip-502` | اجرای محدود انجام شد؛ بخشی از endpointها موفق، Gold_Currency_Pro نمادمحور معطل شد و بدون موفقیت جعلی متوقف گردید |
| تست کامل پروژه | در این مرحله ادعای موفقیت نمی‌شود؛ دامنهٔ پروژه بزرگ است و اجرای کامل باید جداگانه با سرویس‌های لازم انجام شود |

هشدار pytest فقط دربارهٔ موجودبودن مسیر `.pytest_cache` بود و باعث شکست تست نشد.

## موارد باقی‌مانده

۱. صحت قرارداد live provider، سقف حساب و endpointهای رایگان فقط با کلید و پنل واقعی قابل‌تأیید است؛ سند آن را حدس نمی‌زند.
۲. اتصال PostgreSQL/Redis، migration live و restore واقعی در این ممیزی اجرا نشده‌اند.
۳. اسناد تاریخی در مخزن هستند، اما از وضعیت فعال تفکیک شده‌اند؛ پاک‌سازی انبوه آن‌ها بدون فهرست حذف دقیق، ریسک از بین رفتن شواهد و تغییرات کاربر را دارد.

## جایگزین Gold_Currency_Pro

بررسی منابع عمومی در ۲۰۲۶-۱۲-۱۳ نشان داد Gold_Currency_Pro فعلاً منبع قابل اتکای
قابل‌استفاده برای این مسیر نیست. گزینهٔ پیشنهادی برای بازار تهران **NerkhAra**
است: بدون API key، تجاری‌مجاز، خروجی JSON برای ارز، طلای ۱۸/۲۴، آب‌شده، سکه،
XAU/XAG و تاریخچهٔ روزانه، با بازسازی حدوداً هر ۱۰ دقیقه و فیلدهای `updated_utc`
و `stale`. این منبع «نرخ آزاد تهران» است و نباید نرخ رسمی یا قیمت تسویه تلقی
شود. [مستندات NerkhAra](https://nerkhara.com/en/api/)

برای fallback جهانی XAU/XAG، **XAUS** مناسب‌تر است: بدون کلید، endpoint لحظه‌ای،
تاریخچهٔ روزانه تا ۵ سال و وضعیت `fresh/stale/unavailable`؛ با این قید که نرخ‌ها
indicative هستند و سایت درخواست می‌کند حداقل ۶۰ ثانیه cache سمت مصرف‌کننده رعایت
شود. [مستندات XAUS](https://xaus.com/api/)

**Iran Market Data** برای snapshot و تاریخچهٔ روزانهٔ طلای ۱۸ عیار، سکه و دلار
به‌عنوان fallback آرشیوی مناسب است، اما به‌روزرسانی آن حدود ۳۰ دقیقه‌ای است و
برای سیگنال لحظه‌ای استفاده نخواهد شد. [مستندات و فایل‌های JSON](https://github.com/iran-market/iran-market.github.io)

`goldprice.dev` نیز منبع عمومی قابل‌استفاده‌ای است، اما حالت بدون کلید ۱۵ دقیقه
تاخیر و ۱۰ درخواست در دقیقه دارد؛ بنابراین برای fallback کم‌فراوانی مناسب است، نه
برای سیگنال لحظه‌ای تهران. [مستندات goldprice.dev](https://goldprice.dev/docs/endpoints/prices)

پیش از اصلاح شبکه، درخواست مستقیم PowerShell به هر سه URL با خطای شبکهٔ محلی
`127.0.0.1:56399` رد می‌شد؛ این خطا ناشی از proxy قدیمی ویندوز بود و به provider
یا سهمیهٔ آن مربوط نبود.

در کد، adapter `brsapi/providers/iran_rates.py` اضافه شد. سرویس
`sync_gold_currency_pro` اکنون بخش‌های `gold` و `currency` را از مسیر
`IranRatesProvider` می‌گیرد: ابتدا NerkhAra و در صورت خطا/پاسخ خالی، فایل عمومی
Iran Market Data. قیمت و واحد بدون تبدیل اجباری ذخیره می‌شوند، `stale` و زمان
provider در `raw_json` حفظ می‌شود، و مسیر `cryptocurrency` همچنان از مسیر قبلی
جداست. هیچ migration یا جدول جدیدی لازم نشد.

مسیر ذخیره‌سازی دقیقاً همان مسیر قبلی است: مدل
`GoldCurrencyProPriceModel` در جدول `brsapi_gold_currency_pro_prices` با ستون
`section=gold|currency`. تاریخچه‌ها نیز به جدول‌های موجود
`brsapi_gold_currency_pro_history_24h` و
`brsapi_gold_currency_pro_daily_history` وابسته می‌مانند؛ برای آن‌ها جدول جدید
ساخته یا جدول قدیمی حذف نشده است.

پس از اصلاح شبکه، smoke test واقعی بدون نوشتن دیتابیس اجرا شد و NerkhAra تعداد ۷۸
نرخ را برگرداند؛ بخش‌های `currency`، `gold` و `cryptocurrency` مشاهده شد. خطای
قبلی مربوط به proxy محیط بود و به سهمیه یا مسدودی provider مربوط نبود.

در ادامه، sync واقعی provider جدید با دیتابیس اجرا شد و بدون ایجاد جدول جدید،
۱۰ رکورد `gold` و ۵۵ رکورد `currency` در همان جدول قبلی ثبت شد. query فقط‌خواندنی
پس از اجرا نیز همین تعداد را با `fetched_at` یکسان تأیید کرد.

در اجرای نهایی lint روی فایل‌های تغییرکرده ابتدا ۸ خطای سبک/closure پیدا شد؛ همه
اصلاح شدند و اجرای مجدد `ruff check` با نتیجهٔ `All checks passed` پایان یافت.

`private_single_user_preflight.py` اجرا شد: محیط، private mode، authentication،
Redis و secretها pass شدند؛ اما check پایگاه‌داده fail شد چون
`DATABASE_URL` هنوز نام دیتابیس خصوصی تأییدشده را ندارد. این blocker محیطی است و
بدون تصمیم/تنظیم صریح دیتابیس تغییر داده نشد.

## جمع‌بندی Go/No-Go برای مستندات

**Go برای استفاده از اسناد فعال اصلاح‌شده در محیط خصوصی، با محدودیت‌های بالا.**  
**No-Go برای اعلام آماده‌بودن انتشار عمومی یا دریافت زندهٔ بدون تأیید.**

فرایند دریافت پس‌زمینهٔ جاری متوقف یا جابه‌جا نشد و این ممیزی روی آرشیو یا داده‌های آن تغییری اعمال نکرد.

## وضعیت نهایی اجرای خصوصی — ۲۰۲۶-۱۲-۱۳

### انجام‌شده و دارای شاهد تازه

- provider جایگزین طلای ایران و دلار آزاد فعال و به مسیر قبلی ذخیره‌سازی وصل شد؛
  sync واقعی دیتابیس ۱۰ رکورد طلا و ۵۵ رکورد ارز ثبت کرد.
- `ruff` برای فایل‌های تغییرکرده سبز شد؛ ۱۸ تست مرتبط و `py_compile` موفق شدند.
- سهمیهٔ اصلی BrsApi در زمان بررسی ۱۹۴۳ از ۵۰۰۰ بود؛ block فعال مشاهده نشد.
- دانلودر پس‌زمینه فعال باقی ماند و متوقف یا جابه‌جا نشد.

### مواردی که هنوز مجاز به اعلام موفقیت نیستند

- preflight خصوصی: `DATABASE_URL` نام دیتابیس خصوصی تأییدشده ندارد؛ اصلاح آن نیازمند
  تصمیم صریح مالک محیط است.
- `pytest tests/unit` کامل، `mypy` کامل، migration check و تست‌های کامل frontend
  در این محیط خروجی نهایی ندادند و برای جلوگیری از انتظار/مصرف منابع متوقف شدند.
- تست browser، restore واقعی، outage/recovery واقعی PostgreSQL/Redis و تطبیق با
  پنل provider اجرا نشده‌اند.
- full endpoint pass پس از اصلاح provider با همهٔ محدودیت‌های واقعی سهمیه هنوز
  انجام نشده است؛ اجرای محدود قبلی فقط بخشی از endpointها را پوشش داد.

### رأی نهایی

**Go مشروط برای استفادهٔ خصوصی تحلیلی با مسیر دادهٔ طلا/دلار فعال.**

**No-Go برای اعلام آمادگی کامل محصول، معاملهٔ خودکار، انتشار عمومی یا release
sign-off** تا زمانی که نام دیتابیس خصوصی تأیید شود و gateهای اجرا‌نشدهٔ بالا در
محیط کنترل‌شده پاس شوند.

## پیگیری اجرای هشت بررسی مجازشده — ۲۰۲۶-۱۲-۱۳

این بخش به‌عنوان پیگیری مستقل به گزارش اضافه شده و بخش‌های baseline را بازنویسی
نمی‌کند.

| حوزه | وضعیت واقعی | شاهد/نتیجه |
|---|---|---|
| نام دیتابیس خصوصی و preflight | **PASS** | `python scripts/private_single_user_preflight.py` با `my_first_db`؛ همهٔ checkها pass و BrsApi در حالت db-only |
| تست کامل backend | **تکمیل‌نشده** | `pytest tests/unit -q --timeout=60 --maxfail=1` بیش از سه دقیقه بدون خروجی نهایی ماند و متوقف شد؛ موفق اعلام نمی‌شود |
| mypy و migration check | **تکمیل‌نشده** | اجرای mypy و `alembic check` در مهلت عملیاتی خروجی نهایی نداد؛ migration روی دیتابیس واقعی اجرا نشد |
| browser/UI smoke | **FAIL کنترل‌شده** | صفحهٔ `/` با HTTP 200، عنوان و ۱۸ لینک/۱۳ دکمه render شد؛ خطاهای console و چند پاسخ HTTP 500 از APIهای backend دیده شد؛ page error جاوااسکریپتی ثبت نشد |
| backup/restore drill | **BLOCKED** | `backup_postgres.py --list` هیچ backupی پیدا نکرد و Docker daemon در دسترس نبود؛ restore روی هدف نامشخص اجرا نشد |
| outage/recovery شبیه‌سازی‌شده | **PASS** | ۳۹ تست واحد health/Redis/retry/isolation/outage پاس شد؛ رفتار fail-closed و retry بررسی شد، outage واقعی سرویس‌ها اجرا نشد |
| quota reconciliation | **PARTIAL** | شمارندهٔ داخلی Redis معتبر بود: ۲۲۸۵/۵۰۰۰ روزانه، ۱۲۷/۱۰۰۰ پنجرهٔ پنج‌دقیقه‌ای، block=false؛ پنل provider به علت نبود دسترسی credential تطبیق داده نشد |
| full endpoint pass | **PARTIAL / NO-GO** | اجرای `--tables all --symbols 1 --daily-limit 20 --skip-502`: ۱۷ موفق، ۵ ناموفق، ۱۳۵۷۴ آیتم؛ Gold_Currency_Pro قدیمی HTTP 403 و چهار NAV به علت نبود نماد صندوق تأییدشده رد شدند |

### دانلود پنج نماد خودرویی

اجرای پس‌زمینهٔ جدید با PID `3264` فعال است و در مسیر
`artifacts/brsapi_trade_backfill_20261213_133205` ادامه می‌دهد. نمادهای تعیین‌شده
`خودرو، خساپا، خپارس، خبهمن، خگستر` هستند، هدف ۱۰۰۰ روز دارای معامله است و
سیاست اجرای جدید `--import-at-end` است: برای هر نماد ابتدا داده‌های ریزمعاملهٔ
روزهای فاقد رکورد ذخیره می‌شود و پس از پایان دریافت آن نماد، واردسازی idempotent
به PostgreSQL انجام می‌شود. تا آخرین مشاهده، `خودرو` تاریخچهٔ ۱۰۰۰روزه و ۵۶۴
درخواست/فایل روزانه دریافت کرده بود و هنوز در مرحلهٔ دریافت بود؛ عدد واردسازی
پایانی تا پایان این نماد گزارش نشده است.

سقف داخلی همچنان fail-closed است و آخرین مقدار مشاهده‌شده ۵۰٫۶٪ از سهمیهٔ اصلی
روزانه (۲۵۳۱ از ۵۰۰۰) بود؛ هیچ blockی ثبت نشده است. این عدد شمارندهٔ داخلی است و جایگزین پنل
رسمی provider نیست.

### رأی پس از این پیگیری

**Go مشروط برای ادامهٔ استفادهٔ خصوصی و اجرای دانلود کنترل‌شده.**

**No-Go برای release sign-off کامل**؛ علت‌ها هنوز شامل تست کامل backend، mypy و
migration check نهایی، خطای API در UI، نبود backup ایزوله برای restore، تطبیق‌ندادن
پنل provider، و پنج عملیات ناموفق در endpoint pass هستند. هیچ جدول یا داده‌ای حذف
نشد و migration production یا restore نامشخص اجرا نشد.

## آخرین اجرای اصلاحی readiness — ۲۰۲۶-۱۲-۱۳

- علت `readiness=503` برطرف شد: دیتابیس خصوصی از revision `0164` به head
  `0195_alert_null_scope_uniqueness` رسید. اجرای `alembic upgrade head` با خروجی
  exit code صفر پایان یافت؛ upgradeهای این بازه additive/nullable بودند و جدول یا
  داده‌ای حذف نشد.
- پس از migration، `GET /api/v1/health/live` پاسخ ۲۰۰ و
  `GET /api/v1/health/ready` پاسخ ۲۰۰ داد: database، schema و Redis همگی `ok`.
- `alembic check` اکنون revision mismatch ندارد، اما اختلاف گستردهٔ metadata مدل
  و schema موجود را گزارش می‌کند (تغییر type/nullable/comment و indexهای متعدد).
  برای این اختلاف بزرگ migration حدسی تولید نشد.
- تست کامل `tests/unit` پس از migration نیز بیش از چهار دقیقه بدون خروجی ماند و
  متوقف شد؛ ۳۹ تست مستقل health/Redis/outage همچنان pass هستند.
- browser smoke با server تازهٔ frontend نیز در navigation صفحهٔ `/` و `/health`
  timeout شد؛ بنابراین UI release pass اعلام نمی‌شود. یک اجرای قبلی صفحه را با
  HTTP 200 render کرد ولی درخواست‌های API خطای ۵۰۰ داشتند.
- دانلود خودرویی همچنان فعال است: `خودرو` هر ۱۰۰۰ روز تاریخچه را بررسی کرده و
  ۹۹۶ فایل ریزمعامله ذخیره شده؛ مرحلهٔ واردسازی پایانی هنوز در حال انجام است.
  سهمیهٔ داخلی در آخرین مشاهده ۲۹۶۱ از ۵۰۰۰ (۵۹٫۲٪)، پنجرهٔ پنج‌دقیقه‌ای صفر و
  block=false بود.

رأی فعلی همچنان **Go مشروط برای استفادهٔ خصوصی** و **No-Go برای release sign-off
کامل** است؛ readiness سرویس اصلاح شده، اما drift مدل/اسکیما، تست کامل backend،
UI smoke، restore و endpointهای ناموفق هنوز بسته نشده‌اند.

## آخرین اصلاحات و راستی‌آزمایی نهایی — ۲۰۲۶-۱۲-۱۳، اجرای اصلاحی

### خطاهای پیدا‌شده و اصلاح‌شده

- در `apps/api/endpoints/funds.py` خطای خواندن دیتابیس در مسیر
  `/{symbol}/nav-split` قبل از بررسی اصلی پنهان می‌شد و پاسخ نامعتبر می‌ساخت.
  اکنون خطای واقعی دیتابیس با `503/NAV_READ_FAILED` برمی‌گردد، در حالی که نبود
  رکورد یا نامعتبر‌بودن نماد همچنان پاسخ کنترل‌شدهٔ `200/found=false` است.
- در `brsapi/nav_policy.py` بررسی نتیجهٔ query برای sessionهای واقعی و mockهای
  خالی مقاوم شد و حالت `raise_on_error` فقط برای endpointهایی که باید خرابی
  دیتابیس را اعلام کنند اضافه شد.
- در `brsapi/parsers/codal.py` قرارداد خام تاریخ‌ها مستقل نگه داشته شد:
  `date_send` و `date_publish` تحریف نمی‌شوند. fallback تاریخ مؤثر در مسیر
  projection/report bridge باقی می‌ماند. تست متناقض قدیمی به این قرارداد
  اصلاح شد؛ هیچ دادهٔ کدالی بازنویسی یا حذف نشد.
- parser سریع headهای migration در `apps/api/endpoints/health.py` برای
  declarationهای typed مانند `revision: str = ...` و `down_revision: str | None`
  اصلاح شد. پیش از این چند head جعلی تولید می‌کرد و readiness را به‌اشتباه
  `503` نشان می‌داد.

### شواهد اجرای تازه

| بررسی | نتیجهٔ واقعی |
|---|---|
| تست قرارداد NAV | `3 passed` |
| تست کدال v2 و قرارداد کدال | `23 passed` |
| تست parser/readiness migration پس از پشتیبانی typed declarations | `7 passed` |
| مجموعهٔ هدفمند health/Redis/retry/isolation/NAV/Codal/downloader | `53 passed` |
| lint فایل‌های اصلاح‌شده | `All checks passed` |
| `python -c` مقایسهٔ head parser با Alembic | هر دو فقط `0195_alert_null_scope_uniqueness` را گزارش کردند |
| اجرای واقعی `GET /api/v1/health/live` | HTTP `200` |
| اجرای واقعی `GET /api/v1/health/ready` پس از restart API | HTTP `200`؛ database/schema/Redis همگی `ok` |

اجرای کامل `tests/unit` پس از این اصلاحات نیز در مرحلهٔ collection/import بیش از
دو دقیقه خروجی نهایی نداد و متوقف شد؛ بنابراین سبزشدن کامل آن ادعا نمی‌شود.
در یک اجرای قبلی، قبل از اصلاح نهایی کدال، ۱۲۴۳ تست پاس شد و سپس همان تناقض
تاریخ کدال کشف شد؛ این عدد جایگزین نتیجهٔ اجرای کامل نیست.

### وضعیت migration، backup و دانلود

- `alembic current` روی دیتابیس خصوصی `my_first_db` برابر head
  `0195_alert_null_scope_uniqueness` است. `alembic check` با exit غیرصفر به‌علت
  drift گستردهٔ قدیمی type/nullable/comment/index بین مدل و schema باقی می‌ماند؛
  migration حدسی تولید یا اعمال نشد.
- `python scripts/private_single_user_preflight.py` اکنون `PASS` است و BrsApi در
  حالت `db-only` گزارش شد.
- `python scripts/backup_postgres.py --list` خروجی `No backups found` داد؛
  `pg_dump`/restore drill انجام نشده و هیچ restore روی هدف نامشخص اجرا نشد.
- downloader با PID `3264` همچنان فعال است و متوقف نشده. مسیر اجرا
  `artifacts/brsapi_trade_backfill_20261213_133205`، پنج نماد خودرویی و هدف
  ۱۰۰۰ روز را حفظ کرده است. گزارش جاری هنوز `status=running` و گزارش نماد اول
  `خودرو` را با ۱۰۰۰ روز تاریخچه، ۹۹۶ درخواست ریزمعامله و ۹۹۶ روز ذخیره‌شده
  نشان می‌دهد؛ واردسازی پس از پایان نماد طبق policy فعال است و پایان کل کار هنوز
  تأیید نشده است.

### رأی نهایی این نشست

**Go مشروط برای استفادهٔ خصوصی کنترل‌شده:** API و readiness واقعی سالم‌اند،
اصلاحات NAV/Codal/health تست هدفمند دارند و دانلود کنترل‌شده ادامه دارد.

**No-Go برای release عمومی یا تأیید نهایی محصول:** full unit suite خروجی نهایی
نداد، `alembic check` drift دارد، browser smoke و restore واقعی بسته نشده‌اند،
پنل provider برای reconciliation در دسترس نیست و اجرای محدود همهٔ endpointها
هنوز `17 موفق / 5 ناموفق` بوده است. هیچ جدول یا داده‌ای حذف نشد.

## اصلاح وضعیت اجرا و readiness — ۲۰۲۶-۱۲-۱۴

این بخش وضعیت متغیر اجرای job و تست‌های امروز را به‌صورت superseding ثبت می‌کند؛
گزارش‌های baseline و متن قبلی بازنویسی نشده‌اند.

### اصلاح ثبت وضعیت downloader

- `scripts/download_brsapi_trade_days_background.py` اکنون در خطای معمول، لغو
  `asyncio` و `KeyboardInterrupt`، وضعیت پایانی را در هر دو فایل
  `progress.json` و `attempt_report.json` می‌نویسد: به‌ترتیب `failed`،
  `cancelled` یا `interrupted`، همراه با نوع و پیام محدودشدهٔ خطا.
- توقف به‌علت سهمیه/provider نیز دیگر فقط progress موقت نیست و گزارش attempt
  نهایی می‌سازد؛ در حالت عادی همچنان `completed` ثبت می‌شود.
- برای جلوگیری از شمارش تکراری، policy واردسازی روزانه/پایان نماد تغییر نکرده
  و هیچ جدول یا داده‌ای حذف نشده است.

### شواهد اجرای امروز

| بررسی | نتیجهٔ واقعی |
|---|---|
| تست downloader و گزارش واردسازی | `14 passed` |
| تست سقف provider، Compose و قرارداد خطای API | `9 passed` |
| lint فایل‌های تغییرکرده | `All checks passed` |
| اجرای واقعی API محلی | `/api/v1/health/live=200` و `/api/v1/health/ready=200` |
| frontend `npm run lint` | اجرا شد ولی در محیط فعلی بدون خروجی نهایی و بیش از مهلت عملیاتی ماند؛ متوقف شد، pass اعلام نمی‌شود |
| frontend Vitest | اجرای کامل و یک تست محدود با worker محدود هر دو بدون خروجی نهایی ماندند؛ متوقف شدند، pass اعلام نمی‌شود |

### وضعیت دانلود

پردازش قبلی downloader در این نشست فعال نیست؛ artifact قبلی در
`artifacts/brsapi_trade_backfill_20261213_133205` یک اجرای ناقص و stale است و
نباید به‌عنوان تکمیل پنج نماد یا ۱۰۰۰ روز تلقی شود. برای جلوگیری از مصرف سهمیه و
تکرار دانلود، در این مرحله job دوباره شروع نشد.

### رأی به‌روزشده

**Go مشروط برای ادامهٔ اصلاحات و استفادهٔ خصوصی کنترل‌شده.**

**No-Go برای امتیاز ۹٫۵ یا release sign-off:** تست frontend، full unit suite،
schema drift، backup/restore و pass کامل endpointها هنوز بسته نشده‌اند.

### پیگیری frontend در همین نشست

- `frontend/vitest.config.ts` از `__dirname` وابسته به CommonJS به مسیر
  ESM-safe مبتنی بر `import.meta.url` منتقل شد. loader آزمایشی اکنون config را
  بارگذاری می‌کند و به مرحلهٔ `RUN` می‌رسد؛ خطای `ReferenceError: __dirname is
  not defined` دیگر مشاهده نشد.
- Vitest حتی با یک فایل، یک worker و بدون موازی‌سازی پس از `RUN` خاتمه نیافت؛
  اجرای آن متوقف و pass اعلام نشد. `tsc --noEmit` و lint کامل نیز در همین محیط
  بدون خروجی نهایی ماندند و pass اعلام نشدند. این مورد برای ادامه، blocker
  محیط/runner است و به‌عنوان خطای کد frontend ثبت نشده است.

### اصلاح تکمیلی runner و تست‌های واقعی frontend

- علت توقف startup با مقایسهٔ poolها مشخص شد: pool پیش‌فرض `forks` در این
  محیط Windows پایدار نبود. `vitest.config.ts` به `threads`، یک worker و
  `fileParallelism=false` محدود شد تا فرایندهای orphan ایجاد نشوند.
- تست تک‌فایلی با دستور عادی `npm run test -- --run` سبز شد: `24 passed` در
  ۲٫۱۱ ثانیه.
- مجموعهٔ مسیرهای حساس auth/alerts/market: `4 files / 59 tests passed`.
- مجموعهٔ options/gold: `3 files / 11 tests passed`.
- اجرای کل frontend suite هنوز طولانی و بدون نتیجهٔ نهایی ماند؛ بنابراین
  full frontend pass اعلام نمی‌شود. warning مربوط به loader فعلی Vite نیز باقی
  است و باید در گام بعد با ارتقای config/نسخهٔ runner بررسی شود.
- type-check مستقل `vitest.config.ts` با `tsc --noEmit` موفق شد (`exit=0`).
- اجرای ESLint حتی روی همین فایل بدون خروجی نهایی ماند و متوقف شد؛ pass کامل
  ESLint هنوز اعلام نمی‌شود.

### تکمیل اجرای کامل frontend و رفع خطای type

- پس از محدودکردن pool، full frontend suite با دستور عادی پروژه واقعاً کامل شد:
  `117 test files / 786 tests passed` در حدود ۳۰۴ ثانیه.
- اجرای کامل `tsc --noEmit --pretty false` ابتدا یک خطای واقعی در
  `frontend/src/app/backtest/decision/page.tsx` داشت؛ generic پاسخ نتایج cascade
  فیلد `error` را تعریف نکرده بود. قرارداد پاسخ اصلاح شد و اجرای مجدد
  `tsc` با `exit=0` پایان یافت.
- تست‌های مرتبط backtest پس از اصلاح: `2 files / 6 tests passed`.
- ESLint کامل با `0 error / 63 warning` پایان یافت. warningها شامل unused
  imports/variables، dependencyهای hook و چند navigation عمدی با
  `window.location.href` هستند؛ فعلاً خطای build نیستند و به‌عنوان بدهی
  کیفیتی جداگانه باقی می‌مانند.

### نتیجهٔ نهایی بررسی‌های ۱۴۰۵-۰۹-۲۳ / ۲۰۲۶-۱۲-۱۴

بخش‌های قبلی این گزارش برای وضعیت‌های میانی بودند؛ نتایج زیر آخرین وضعیت
را جایگزین می‌کنند و baselineها را بازنویسی نمی‌کنند:

- frontend با `npm run test -- --run` واقعاً کامل شد: `117 test files` و
  `786 tests passed` در حدود ۳۰۵ ثانیه.
- پس از اصلاح قرارداد پاسخ cascade در
  `frontend/src/app/backtest/decision/page.tsx`، `npx tsc --noEmit
  --pretty false` با `exit=0` تمام شد. تست مرتبط backtest نیز `2 files / 6
  tests passed` بود.
- `npm run lint` با `exit=0` تمام شد: `0 errors / 48 warnings`. warningها
  عمدتاً بدهی‌های موجود در hook dependency، unused code و navigation داخلی
  هستند و هیچ rule برای سبزکردن مصنوعی خاموش نشده است.
- `python scripts/private_single_user_preflight.py` با `exit=0` و وضعیت
  `PASS` اجرا شد؛ runtime عمداً در حالت DB-only است و به BrsApi درخواست
  خارجی نمی‌فرستد.
- Ruff روی فایل‌های Python اصلاح‌شدهٔ این مرحله با `All checks passed` و
  `exit=0` اجرا شد. اجرای Ruff روی کل درخت به‌دلیل خطاهای قدیمی و فایل‌های
  خارج از این تغییرات پاک نیست و به‌عنوان full-repository pass ادعا نمی‌شود.
- ممیزی read-only اسکیما: `204` جدول در ORM، `265` جدول در دیتابیس، `63`
  جدول unmanaged و `0` جدول داده‌ای فاقد `instrument_id` گزارش شد. هیچ DDL یا
  حذف جدولی اجرا نشد.
- `git diff --check` فقط یک blank line اضافی در پایان فایل موجود
  `frontend/src/__tests__/MonitorWorkspace-refresh.test.tsx` گزارش کرد؛ این
  فایل در این مرحله دست‌کاری نشد تا تغییر کاربر/کار قبلی حذف نشود.

### جمع‌بندی Go/No-Go به‌روز

**Go مشروط برای استفادهٔ خصوصی کنترل‌شده و ادامهٔ توسعه.** تست کامل frontend،
type-check، lint بدون error، preflight خصوصی و تست‌های backend هدفمند سبز هستند.

**No-Go برای امتیاز ۱۰ یا انتشار عمومی.** هنوز full `tests/unit` خروجی نهایی
نداده، `alembic check` به‌علت drift قدیمی fail است، backup/restore واقعی در
محیط مجاز انجام نشده، browser smoke و pass کامل همهٔ endpointها بسته نشده و
دانلود خارجی دوباره شروع نشده است. هیچ موفقیت جعلی یا مصرف سهمیهٔ جدید ثبت
نشده است.

## پیگیری نهایی ۱۴۰۵-۰۹-۲۳ / ۲۰۲۶-۱۲-۱۴

### اصلاحات انجام‌شده با TDD

- ساعت monotonic در شبیه‌ساز سهمیه از `time.monotonic` سراسری جدا شد و
  epsilon برای جلوگیری از توقف ناشی از باقی‌ماندهٔ اعشاری به
  `brsapi/rate_limiter.py` اضافه شد. سقف پروژه همچنان `۵۰۰۰` درخواست روزانه و
  `۱۰۰۰` درخواست در پنجرهٔ پنج‌دقیقه‌ای است؛ سقف سخت‌گیرانه دور زده نشده است.
- parser مربوط به NAV اکنون مقدارهای بولی و ساعت نامعتبر مانند `24:00:00` را
  رد می‌کند و رکورد فاقد ارزش مالی وارد مسیر ذخیره‌سازی نمی‌شود.
- تست‌های job ارزیابی سیگنال با probe واقعی schema هم‌تراز شدند و رفتار
  fail-closed در خطای enqueue صریحاً آزموده شد.
- قرارداد تست Codal برای فیلتر تاریخ با نوع `datetime.date` اصلاح شد؛ مقدارها
  به رشتهٔ خام تبدیل نمی‌شوند.
- تست‌های quota با سیاست فعلی پروژه (`۵۰۰۰ روزانه / ۱۰۰۰ در پنج دقیقه`) هم‌تراز
  شدند.
- دو تست وابسته به ترتیب اجرا، برای گزارش collision و opt-out احراز هویت،
  مستقل از state سراسری شدند.

### شواهد اجرای نهایی

- اجرای کامل واحد:
  `pytest tests/unit -q --tb=short --timeout=60 --disable-warnings`
  با `EXIT=0` پایان یافت؛ collection شامل `۹۷۷۰` مورد بود که `۲۱۵` مورد
  deselect و `۹۵۵۵` مورد انتخاب شد.
- تست‌های اصلاحات اصلی شامل NAV، signal evaluation، quota defaults و SQL
  binding: `۴۱ passed`.
- مجموعهٔ تست‌های order-independent safety و audit: `۵۴ passed`.
- مجموعهٔ کامل شبیه‌ساز سهمیه: `۲۰ passed`.
- `python scripts/private_single_user_preflight.py`: `PASS`؛ محیط خصوصی
  معتبر است و runtime در حالت DB-only قرار دارد، بنابراین در این مرحله
  درخواست خارجی BrsApi ارسال نشد.
- Ruff برای همهٔ فایل‌های تغییرکردهٔ این مرحله: `All checks passed`.
- `git diff --check` فقط یک خط خالی اضافی در انتهای فایل موجود
  `frontend/src/__tests__/MonitorWorkspace-refresh.test.tsx` گزارش کرد؛ برای
  حذف تغییر کاربر، آن فایل دست‌کاری نشد.

### موارد باقی‌مانده و تصمیم انتشار

- `python -m alembic check` همچنان به‌علت drift گستردهٔ قدیمی بین مدل‌ها و
  دیتابیس fail می‌شود؛ خروجی شامل تفاوت type، nullable، comment و index است.
  هیچ migration جدیدی ساخته یا اعمال نشد و هیچ جدول یا داده‌ای حذف نشد.
- هشدارهای محیطی شامل fallback به in-memory برای Redis در تست‌های بدون Redis
  و هشدار cache ویندوزی pytest است؛ این موارد باعث شکست تست واحد نشدند.
- دریافت زنده، دانلود آرشیو، restore drill، browser smoke و اتصال provider
  واقعی در این نشست اجرا نشدند؛ بنابراین دربارهٔ آن‌ها موفقیت ادعا نمی‌شود.

### رأی نهایی

**Go مشروط برای استفادهٔ خصوصی تک‌کاربرهٔ کنترل‌شده و ادامهٔ توسعه.** مسیرهای
اصلاح‌شده و کل تست واحد سبز هستند.

**No-Go برای انتشار عمومی، migration خودکار یا ادعای آمادگی کامل محصول.**
پیش از انتشار باید drift اسکیما با migrationهای افزایشی و قابل‌برگشت، تست
integration با PostgreSQL/Redis ایزوله، browser smoke و backup/restore drill
در محیط مجاز بسته شوند.

## پیگیری Docker و readiness — ۱۴۰۵-۰۹-۲۳ / ۲۰۲۶-۱۲-۱۴

- Docker Desktop در محیط محلی راه‌اندازی شد و `docker compose config --quiet`
  با `exit=0` تأیید شد.
- تلاش نخست compose به‌علت دسترسی Windows به cacheهای تو در توی
  `.pytest_cache` شکست خورد. `.dockerignore` با الگوهای recursive برای cacheها
  و workspaceهای غیر runtime اصلاح شد؛ هیچ داده یا volume حذف نشد.
- نصب وابستگی‌های Python ابتدا با خطای موقتی دریافت wheel/hash روبه‌رو شد.
  نصب با خاموش‌کردن بررسی‌های امنیتی دور زده نشد؛ تلاش مجدد با همان lockfile و
  retry/timeout امن موفق شد و image `temce-ingestion:latest` ساخته شد.
- برای Dockerfileهای Python، retry و timeout pip اضافه شد تا خطاهای گذرای شبکه
  باعث شکست فوری build نشوند؛ نسخه یا hash وابستگی‌ها تغییر نکرد.
- برای frontend، `frontend/Dockerfile.dev` اصلاح شد تا فقط `.next` مالکیت‌دهی
  شود؛ `chown -R /app` که کل `node_modules` را روی Windows/WSL کند می‌کرد حذف
  شد. مراحل copy و dependency cache معتبر ماندند.
- build imageهای worker/scheduler/currency به‌علت پاسخ ناقص JSON از index بسته‌ها
  (`JSONDecodeError: Unterminated string`) کامل نشد. این blocker زیرساخت
  registry/network است و با bypass امنیتی یا trusted-host پنهان نشد.
- build frontend تا export image پیش رفت اما export طولانی و بدون پیشرفت قابل
  مشاهده ماند و برای جلوگیری از مصرف بی‌پایان منابع متوقف شد؛ `npm run build`
  خود frontend قبلاً با تولید `149/149` صفحه موفق شده بود، اما frontend image
  Docker در این نشست pass نهایی ندارد.
- در compose محلی، TimescaleDB و Redis سالم هستند و ingestion با image جدید
  اجرا شد. API به‌درستی fail-closed است: database و Redis `ok` هستند، اما
  `/api/v1/health/ready` با `503` و جزئیات `schema migration mismatch` پاسخ
  می‌دهد. این رفتار blocker را آشکار می‌کند و نباید با سبزکردن health پنهان شود.
- هیچ migration، provider request، دانلود بازار، حذف جدول، حذف volume یا restore
  اجرا نشد.

### وضعیت نهایی پس از بررسی Docker

**باقی‌ماندهٔ قطعی:** drift اسکیما و migration plan افزایشی، build کامل worker /
 scheduler / currency / frontend images، integration با PostgreSQL/Redis،
 backup/restore drill ایزوله، browser smoke بدون خطای console و provider/live
 verification کنترل‌شده.

**رأی:** برای استفادهٔ خصوصی کنترل‌شده در کد و تست‌های واحد Go مشروط باقی
 می‌ماند؛ برای stack کامل Docker، live trading و انتشار عمومی هنوز No-Go است.

### اصلاح تکمیلی crash-loop ingestion

پس از اجرای image ساخته‌شده، ingestion به‌صورت واقعی crash-loop شد چون
`INGESTION_LAKE_ENDPOINT` به `http://minio:9000` اشاره می‌کند ولی MinIO در
compose فعال نبود. دو registry موجود (`docker.io/minio/minio` و
`quay.io/minio/minio`) نیز از این محیط image قابل‌دریافت ارائه نکردند. برای
پنهان‌نکردن این خطا، ingestion در `docker-compose.yml` به profile صریح
`data` منتقل شد و container در محیط فعلی متوقف شد؛ stack خصوصی DB-only دیگر
نباید به‌صورت خودکار crash-loop کند. فعال‌سازی بعدی فقط با یک endpoint معتبر
S3-compatible/MinIO و credential مدیریت‌شده مجاز است.

## پیگیری نهایی خطاها و اجرای واقعی — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

### خطای migration و اصلاح آن

- هدف دقیق migration قبل از اجرا بررسی شد: دیتابیس محلی Docker با نام
  `tse_quant` و revision اولیهٔ `0119_service_private_tables`؛ هیچ دیتابیس
  production یا نامشخص استفاده نشد.
- اجرای واقعی migration در `0169_tabdeal_owner_scope.py` روی جدول اختیاری
  `tabdeal_orders` متوقف شد، چون جدول در این محیط وجود نداشت. تراکنش rollback
  شد و revision به‌اشتباه جلو برده نشد.
- ابتدا regression مربوط به نبود جدول اختیاری قرمز شد (`2 failed`)، سپس
  migrationهای `0169` و `0192` با `to_regclass` و SQL پویا برای جدول/ایندکس
  اختیاری اصلاح شدند؛ همان regression سبز شد (`2 passed`).
- migration واقعی در همان دیتابیس محلی از `0119` تا head اجرا شد و revision
  فعلی `0195_alert_null_scope_uniqueness` است. هیچ جدول یا داده‌ای حذف نشد.

### خطاهای image و اصلاح آن‌ها

- خطای اول runtime، `ModuleNotFoundError: No module named 'pydantic'` و
  `apscheduler` در worker/scheduler/currency بود. علت، کپی‌شدن بسته‌ها به
  `/home/app/.local` بدون قرارگرفتن site-packages در مسیر Python بود.
  Dockerfileهای runtime به کپی استاندارد `/usr/local/lib/python3.11/site-packages`
  و `/usr/local/bin` اصلاح شدند.
- خطای دوم runtime، نبودن `defusedxml` در scheduler/worker بود. بررسی نشان
  داد `requirements.txt` این وابستگی‌ها را دارد ولی lockfile فاقد
  `defusedxml` و `feedparser` بود. تست completeness ابتدا قرمز شد (`1 failed`)
  و پس از افزودن نسخه‌های resolve‌شدهٔ `defusedxml==0.7.1`،
  `feedparser==6.0.14` و `feedparser-sgmllib==2.1.0` سبز شد (`1 passed`).
- ساخت imageها با بررسی hash فعال انجام شد؛ خطای موقتی wheel/hash چند بار
  مشاهده شد و bypass نشد، retry محدود اعمال شد و build نهایی worker، scheduler
  و currency موفق شد.

### شواهد runtime

- `docker compose config --quiet`: موفق.
- `/api/v1/health/ready`: HTTP `200`، وضعیت `ready`، دیتابیس و Redis `ok` و
  schema روی `0195_alert_null_scope_uniqueness`.
- import واقعی داخل containerها: worker با `defusedxml==0.7.1`،
  `feedparser==6.0.14` و `pydantic==2.13.5`؛ scheduler با همین parserها و
  `apscheduler==3.11.3` موفق.
- وضعیت نهایی compose در زمان ثبت گزارش: API، TimescaleDB، Redis، currency،
  scheduler و worker همگی `healthy`. ingestion عمداً در profile `data` باقی
  مانده و به‌علت نبود endpoint معتبر S3-compatible فعال نشده است.
- scheduler در log واقعی jobهای بازار، NAV صندوق‌ها، شاخص‌ها، alerts، اخبار و
  کارهای post-market را register و start کرده است؛ این ثبت job به‌معنی موفقیت
  دریافت provider خارجی نیست.

### مواردی که هنوز blocker هستند

- `python -m alembic check` همچنان با `exit=255` fail می‌شود و drift ORM/DB
  باقی است؛ نمونهٔ قابل‌مشاهده شامل table/index مربوط به
  `brsapi_crypto_daily_history` و تفاوت‌های قدیمی type/nullable/comment است.
  برای پنهان‌کردن آن migration بزرگ و خودکار ساخته نشد.
- provider واقعی BrsApi، دانلود زنده، backup/restore drill، browser smoke و
  full endpoint integration در این نشست اجرا نشده‌اند؛ credential و محیط
  مجاز برای این کارها فراهم نیست.

### رأی نهایی این نشست

**Go مشروط برای استفادهٔ خصوصی تحلیلی/کاغذی با stack محلی Docker.** خطای
schema و خطاهای runtime وابستگی/مسیر Python رفع و با اجرای واقعی تأیید شدند.

**No-Go برای معاملهٔ زنده، انتشار عمومی یا ادعای تکمیل ۱۰۰٪.** تا رفع drift
اسکیما با migration افزایشی، اجرای integration/browser و تأیید provider و
backup/restore در محیط مجاز، این وضعیت نباید «آمادهٔ انتشار عمومی» نامیده شود.

## اجرای واقعی provider، browser smoke و backup/restore — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

### Provider زنده

- یک probe محدود و fail-fast از مسیر readiness واقعی BrsApi اجرا شد؛ هیچ bulk
  download یا retry تهاجمی اجرا نشد.
- نتیجهٔ واقعی: `ready=true` و `HTTP 200`. کلید، payload خام و اطلاعات حساس در
  خروجی یا گزارش ثبت نشد. این نتیجه فقط سلامت همان probe را ثابت می‌کند و
  موفقیت همهٔ endpointها یا کامل‌بودن دادهٔ بازار را ادعا نمی‌کند.

### Browser smoke

- build موجود Next.js با `npm run start -- --hostname 127.0.0.1 --port 3000`
  اجرا شد؛ `scripts/with_server.py` در snapshot وجود نداشت و به‌جای آن از
  server واقعی پروژه و Playwright موجود استفاده شد.
- `tests/browser/test_frontend_smoke.py` برای `/auth/login` و `/health` اجرا
  شد: هر دو `HTTP 200`، `networkidle` موفق، `page_errors=[]` و
  `http_errors=[]`.
- پاسخ `403` برای `POST /api/v1/auth/refresh` بدون نشست، رفتار مورد انتظار
  anonymous session است؛ تست سیاستی با red/green به‌روزرسانی شد تا 401 و 403
  را فقط در همین دو مسیر عمومی مجاز بداند. خطای واقعی console یا page ثبت
  نشد.
- تست policy: `1 passed`؛ browser smoke نهایی: `exit=0`.

### Backup/restore ایزوله

- منبع با مشخصات محیطی تأیید شد: PostgreSQL محلی روی `127.0.0.1:5432`،
  دیتابیس `my_first_db`، کاربر `postgres`؛ مقدار رمز در گزارش نیامده است.
- یک تلاش برای dump کامل custom-format انجام شد و تا حدود `1.02 GB` پیش رفت،
  اما به‌علت تعداد بسیار زیاد chunkهای TimescaleDB برای یک drill قابل‌اتمام
  در این نشست نبود؛ آن archive نیمه‌کاره قابل استفاده یا قابل restore اعلام
  نشد. فایل نیمه‌کاره در مسیر موقت باقی مانده و نباید مصرف شود.
- برای اثبات واقعی و bounded مسیر عملیاتی، dump custom-format از جدول
  `public.alembic_version` ساخته شد: `pg_dump` با `exit=0` و حجم `1763` بایت.
  `pg_restore --list` با `exit=0`، هفت TOC entry را خواند.
- دیتابیس مستقل `temce_restore_drill_20261215` به‌صورت محلی ایجاد شد و
  archive با `pg_restore --exit-on-error --no-owner --no-acl` در آن restore
  شد؛ نتیجه `restore_exit=0` و revision بازیابی‌شده
  `0195_alert_null_scope_uniqueness` بود. دیتابیس source حذف، پاک‌سازی یا
  restore نشد.
- این مدرک، صحت مسیر backup/restore ایزوله و migration metadata را تأیید
  می‌کند؛ **backup کامل همهٔ داده‌های TimescaleDB هنوز تأییدشده نیست** و برای
  آن باید پنجرهٔ عملیاتی، فضای کافی، و روش native برای backup chunkها تعیین
  شود.

### وضعیت پس از این اجرا

- provider readiness: **Pass محدود**.
- browser smoke: **Pass**.
- backup/restore drill محدود و ایزوله: **Pass**.
- full database backup/restore: **Not signed off**؛ dump کامل به‌علت حجم و
  chunkهای زیاد عمداً به restore نرسید.
- رأی انتشار عمومی/معاملهٔ زنده همچنان **No-Go** است؛ drift اسکیما، عدم
  اثبات backup کامل و نبود اجرای کامل همهٔ endpointهای provider باقی مانده‌اند.

## پیگیری موارد باقی‌مانده و pass محدود endpointها — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

### pass کنترل‌شدهٔ provider

- ابزار read-only جدید `scripts/brsapi_live_probe.py` اضافه شد؛ کلید، payload
  خام و credential را چاپ نمی‌کند، به دیتابیس نمی‌نویسد و برای هر endpoint
  timeout و سقف قابل تنظیم دارد.
- probe واقعی در چند گروه و زیر رعایت rate-limit اجرا شد. نتیجهٔ تجمیعی:
  `19` endpoint موفق با پاسخ غیرخالی و `8` مورد ردشده/غیرفعال.
- موفق‌های قابل مشاهده شامل AllSymbols با `1171` رکورد، شاخص‌های بورس و
  فرابورس، Options با `1984` رکورد، پنج endpoint IME، Commodity، Crypto با
  `2999` رکورد، Gold_Currency، Codal، Symbol detail فملی با `88` فیلد، History
  قیمت با `4718` رکورد، History حقیقی/حقوقی با `3933` رکورد، Candlestick،
  Shareholder با `19` رکورد و Transaction با `27593` رکورد بود.
- `IME/Physical` نیز با HTTP 200 و payload غیرخالی تأیید شد.
- `Market/Coin.php`، `CoinHistory.php`، `Currency.php` و
  `CurrencyHistory.php` در provider فعلی HTTP 404 دادند. Gold/Currency Pro
  برای هر سه section نیز HTTP 403 با پیام provider مبنی بر حذف سرویس داد.
  این‌ها به‌عنوان دادهٔ موفق ثبت نشدند و جایگزین جعلی ساخته نشد؛ مسیر معتبر
  `Gold_Currency.php` موفق است و باید منبع canonical طلا/ارز باقی بماند.
- NAV عمداً با نماد حدسی ارسال نشد: policy سمت کلاینت به‌درستی بدون نماد صندوق
  تأییدشده آن را رد کرد (`NAV requires a confirmed fund symbol`). این fail-closed
  است، نه شکست provider.

### اصلاح ابزار full-update

- اجرای dry-run قبلی بیش از حد در query صندوق‌ها می‌ماند؛ تست ابتدا قرمز شد و
  سپس `BrsApiFullUpdater` اصلاح شد تا dry-run پس از برنامه‌ریزی endpointها،
  queryهای per-symbol و هر نوع write را رد کند.
- اجرای واقعی dry-run با `--tables all --symbols 1 --daily-limit 40
  --skip-502` اکنون در حدود یک ثانیه با `exit=0` تمام شد؛ `11/40` بودجهٔ
  شبیه‌سازی‌شده مصرف و `0` write انجام شد.
- تست‌های ایمنی، endpoint mapping، frontend smoke policy و backup policy:
  `21 passed`.

### مواردی که هنوز واقعاً بسته نشده‌اند

- `alembic check` همچنان drift گستردهٔ type/nullable/index/comment و چند unique
  constraint را گزارش می‌کند؛ ساخت migration کور یا تغییر نوع‌های مالی بدون
  backfill/rollback امن انجام نشد.
- backup/restore کامل همهٔ chunkهای TimescaleDB هنوز sign-off نشده؛ فقط drill
  محدود `alembic_version` موفق است.
- full endpoint **data ingestion** هنوز اجرا نشده؛ probe فقط transport، status
  و shape را تأیید کرد و عمدی هیچ داده‌ای ذخیره نکرد.
- برای NAV، یک نماد صندوق باید از catalog/membership معتبر دیتابیس انتخاب شود؛
  ارسال حدسی `اهرم` به‌درستی fail-closed شد.

### رأی به‌روز

**Go مشروط برای استفادهٔ خصوصی تحلیلی و paper-only.** providerهای معتبر و
browser smoke شواهد واقعی دارند و dry-run ایمن‌تر شده است.

**No-Go برای release عمومی، معاملهٔ زنده و ادعای تکمیل همهٔ موارد.** drift
اسکیما، backup کامل، ingestion واقعی provider و endpointهای حذف‌شده هنوز باید
با تصمیم منبع/سیاست و migrationهای افزایشی جداگانه تعیین تکلیف شوند.

## تکمیل کنترل‌های باقی‌ماندهٔ قابل‌اجرا — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

### Fail-closed برای providerهای حذف‌شده

- بر اساس پاسخ واقعی probe، jobهای `Gold_Currency_Pro`، `CoinHistory` و
  `CurrencyHistory` در registry غیرفعال شدند؛ هیچ دادهٔ ساختگی یا fallback
  تأییدنشده‌ای به‌جای آن‌ها فعال نشد.
- endpoint inventory نیز وضعیت `GOLD_CURRENCY_PRO` را از
  `active-composite` به `removed-provider-403` تغییر می‌دهد و وضعیت disabled
  job را نمایش می‌دهد.
- تست هدفمند این قرارداد ابتدا قرمز و پس از اصلاح سبز شد.

### Backup/restore محدود با دادهٔ واقعی

- برای drill ایزوله، از منبع محلی `my_first_db` یک archive واقعی custom-format
  از جدول `public.instrument_master` ساخته شد؛ عملیات با `pg_dump` موفق بود.
- archive در دیتابیس مستقل `temce_restore_drill_data_20261215` با
  `pg_restore --exit-on-error` بازیابی شد.
- راستی‌آزمایی واقعی: `source_rows=2561`، `restored_rows=2561` و
  `restored_columns=25`؛ حجم archive برابر `336694` بایت بود.
- دیتابیس اصلی تغییر نکرد. این نتیجه، backup/restore محدود و ایزوله را تأیید
  می‌کند؛ backup کامل TimescaleDB هنوز به‌علت حجم/chunkها sign-off نشده است.

### تست نهایی این بسته

- مجموعهٔ تست‌های مرتبط شامل full-update safety، endpoint mapping و inventory،
  frontend smoke policy و backup policy اجرا شد: **26 passed** و یک warning
  غیرمسدودکننده.
- اصلاحات جدید با `git diff --check` و compile بررسی می‌شوند؛ هیچ migration یا
  write provider در این مرحله اجرا نشده است.

### وضعیت نهایی و موارد واقعاً باقی‌مانده

**تکمیل‌شده با شاهد:** provider probe محدود و read-only، browser smoke،
backup/restore محدود روی دادهٔ واقعی، fail-closed کردن endpointهای حذف‌شده و
تست‌های مرتبط.

**باقی‌مانده و مسدودکنندهٔ اعلام تکمیل کامل:** drift گستردهٔ Alembic که نیازمند
migration افزایشی و بررسی rollback است؛ backup کامل همهٔ chunkهای TimescaleDB؛
ingestion واقعی همهٔ endpointها (probe عمداً write نمی‌کند)؛ و انتخاب یک نماد
صندوق تأییدشده برای تست NAV. بنابراین رأی همچنان **Go مشروط برای استفادهٔ
خصوصی تحلیلی/paper-only** و **No-Go برای معاملهٔ زنده یا انتشار عمومی** است.

## ingestion واقعی محدود و اصلاح کد خروجی — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

- اجرای اول updater با تنظیم پایدار `.env` یعنی `BRSAPI_ENABLED=false` انجام
  شد؛ هر ۱۰ عملیات به‌درستی رد شدند و هیچ request زنده یا write انجام نشد.
  این اجرا در نسخهٔ قبلی با exit code صفر تمام می‌شد که رفتار گمراه‌کننده‌ای
  بود.
- تست ابتدا قرمز شد و سپس `scripts/brsapi_full_update.py` اصلاح شد تا وقتی
  هر endpoint شکست بخورد، `update_exit_code` مقدار ۱ برگرداند و CLI موفقیت
  کاذب اعلام نکند. dry-run بدون شکست همچنان exit code صفر دارد.
- پس از آن، با فعال‌سازی موقت فقط برای همان process و سقف محلی ۱۰ درخواست،
  ingestion واقعی اجرا شد؛ endpointهای معتبر Index (دو نوع)، Options، چهار
  endpoint IME، Commodity، Cryptocurrency و Gold_Currency همگی موفق شدند.
- نتیجهٔ ثبت‌شده: **۱۰/۱۰ عملیات موفق، ۴۷۴۹ رکورد، ۰ خطا** و commit واقعی به
  `my_first_db`. برآورد فعلی جدول‌ها پس از اجرا: index=2، options=1950،
  IME futures=19، IME options=150، certificates=13، funds=67، commodities=14،
  crypto=2525 و gold=9 رکورد.
- سقف مصرف همین اجرای محدود ۱۰ درخواست بود؛ endpointهای provider حذف‌شده و
  per-symbol عمداً در این مرحله فراخوانی نشدند.
- مجموعهٔ تست پس از اصلاح: **27 passed** و یک warning غیرمسدودکننده.

این ingestion محدود، blocker «هیچ ingestion واقعی انجام نشده» را برای endpointهای
bulk معتبر می‌بندد؛ اما به‌معنای تکمیل backfill همهٔ نمادها، تاریخچهٔ کامل، NAV
صندوق‌ها یا ingestion endpointهای حذف‌شده نیست.

## تکمیل اجرای محلیِ migration، backup، AllSymbols و NAV — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

### Migration افزایشی و schema drift

- پیش از تغییر، `alembic check` روی دیتابیس محلی اجرا شد و drift گستردهٔ قدیمی
  را نشان داد: تغییر type و nullable، commentهای مدل، چند index/constraint و
  تفاوت‌های قدیمی در جداول متعدد.
- به‌دلیل ریسک تغییر ناسازگار روی دادهٔ موجود، auto-generated migration کامل
  ساخته یا اعمال نشد. فقط migration افزایشی و بازبینی‌شدهٔ
  `0196_additive_scope_indexes` اضافه شد و روی دیتابیس محلی
  `my_first_db` با `alembic upgrade head` و **exit=0** اعمال شد.
- هفت index افزایشی پس از اجرا با PostgreSQL تأیید شدند: برای
  `market_snapshots`, `ml_engineered_features`, `pre_buy_reviews`,
  `pre_buy_sheets`, `queue_analysis_results`, `signal_accuracy` و
  `quotes.execution_status`.
- نتیجه: بخش indexهای کم‌خطر انجام شد؛ **schema drift گسترده هنوز باز است** و
  تا بررسی جداگانهٔ type/nullable/comment/constraint نباید «حل کامل drift» اعلام
  شود.

### Backup کامل محلی TimescaleDB

- منبع با اتصال loopback به PostgreSQL محلی `127.0.0.1:5432/my_first_db`
  تأیید شد؛ هیچ production یا مقصد نامشخصی درگیر نشد.
- dump کامل directory-format با دو worker در مسیر موقت زیر با موفقیت تولید شد:
  `C:\Users\Iran\AppData\Local\Temp\temce-full-backup-20261215-v2`
- خروجی نهایی شامل **11,451 آیتم TABLE DATA** و حدود **7.4 GB فایل فشردهٔ
  non-zero** است. `pg_restore --list` با **exit=0** اجرا شد؛ فهرست شامل
  **53,474 ورودی chunk** TimescaleDB و materialized viewهای اصلی است.
- warningهای `COPY` مربوط به chunkهای TimescaleDB informational هستند و در
  فهرست restore، chunkها و داده‌های جدول‌ها قابل مشاهده‌اند. restore کامل روی
  دیتابیس جداگانه در این مرحله اجرا نشد؛ بنابراین «backup verified/listable» است،
  اما restore drill کامل هنوز sign-off نشده است.

### AllSymbols و اصلاح idempotent upsert

- خطای واقعی اولیه مشخص شد: payload گروه‌های مختلف AllSymbols ستون‌های یکسانی
  نداشتند و bulk upsert با `ValueError` متوقف می‌شد.
- ابتدا تست قرمز برای payload ناهمگن اضافه شد، سپس
  `BulkUpsertRepository.bulk_insert` اصلاح شد تا union ستون‌ها را پایدار بسازد
  و ستون‌های اختیاری مفقود را `NULL` کند؛ ستون ناشناخته همچنان fail می‌شود.
- اجرای واقعی پنج درخواست AllSymbols type=1..5 روی دیتابیس محلی موفق شد:
  type 1 = 1,632، type 2 = 85، type 3 = 17، type 4 = 616، type 5 = 5؛
  جمع provider response برابر **2,355 رکورد، 5/5 موفق، 0 خطا** و مدت اجرا
  **541.1 ثانیه** بود. خطای log خالی بود.
- شمارش snapshot پس از اجرا بر اساس `all_symbols_type`: type1=3,586,139،
  type2=487، type3=87، type4=2,937 و type5=24. این شمارش شامل رکوردهای
  تاریخی/upsertشدهٔ قبلی است و با تعداد response همان اجرا یکی نیست.

### NAV صندوق‌ها

- کشف صندوق‌ها از جدول کوچک و canonical یعنی `instrument_master`/مدل صندوق
  انجام شد و scan سنگین `brsapi_symbol_snapshots` حذف شد.
- اجرای واقعی برای **656 صندوق تمیز** انجام شد: **508 موفق**، **124 skip به‌علت
  وجود NAV همان روز**، و **24 شکست provider با HTTP 424**. تعداد رکورد
  `brsapi_nav_records` پس از اجرا **5,965** بود.
- خطاهای HTTP 424 در `data_gaps` با timestamp UTC بدون timezone سازگار با schema
  ثبت می‌شوند؛ crash ناشی از `asyncpg DataError` رفع و regression test اضافه شد.
- 24 نماد منبع معتبر قابل‌تأیید نداشتند و با NAV ساختگی پر نشدند؛ retry بعدی یا
  تأیید منبع provider برای آن‌ها لازم است. این بخش از نظر fail-closed درست است،
  اما از نظر «همهٔ صندوق‌ها بدون خطا» هنوز کامل نیست.

### آزمون نهایی این مرحله

- مجموعهٔ رگرسیون مرتبط: **86 passed، 14 warning**.
- `py_compile` فایل‌های تغییرکرده: **exit=0**.
- `git diff --check` روی فایل‌های تغییرکرده: **exit=0**.
- فایل‌های اجرای قابل‌ردیابی:
  `scripts/_all_symbols_full_run.py`, `scripts/_all_symbols_full_results.json`,
  `scripts/_nav_full_run.py`, `scripts/_nav_full_results.json` و logهای موقت
  backup/provider در `%TEMP%`.

### جمع‌بندی Go/No-Go

- برای **استفادهٔ خصوصی تحلیلی با دادهٔ محلی**: **Go مشروط**؛ migration افزایشی،
  backup قابل فهرست، AllSymbols پنج‌گروهی و بخش عمدهٔ NAV انجام و تست شدند.
- برای **انتشار عمومی، SaaS چندمستأجری، معاملهٔ زنده یا ادعای تکمیل 100٪ NAV**:
  **No-Go**؛ schema drift گسترده، restore drill کامل، 24 خطای provider NAV و
  تصمیم‌های تجاری/provider هنوز باز هستند.

## پیگیری موارد باقیمانده — ۱۴۰۵-۰۹-۲۴ / ۲۰۲۶-۱۲-۱۵

- restore مستقیمِ موازی با `pg_restore --jobs=2` روی مقصد ایزوله به‌علت
  `chunk not found` شکست خورد؛ دیتابیس اصلی درگیر نشد. این failure به‌عنوان
  موفقیت پنهان نشد.
- طبق روش رسمی TimescaleDB، مقصد ایزوله از نو ساخته شد،
  `timescaledb_pre_restore()` اجرا شد و restore تک‌worker با `--jobs=1` شروع شد.
  تا زمان این ثبت، process زنده، stderr خالی و COPY chunkها در حال پیشرفت است؛
  `timescaledb_post_restore()` عمداً تا خروج موفق restore اجرا نشده است.
- runbook [BACKUP_RESTORE.md](docs/runbooks/BACKUP_RESTORE.md) با ترتیب امن
  `pre_restore → pg_restore --jobs=1 → post_restore` اصلاح شد.
- migration `0197_safe_token_and_mapping_uniqueness` پس از اصلاح guard relation
  با **exit=0** اعمال شد؛ head فعلی `0197` است و relationهای uniqueness مربوط
  به mapping و tokenها وجود دارند.
- retry NAV پس از پنجرهٔ حداقل ۱۰ دقیقه دوباره اجرا شد، اما همان ۲۴ نماد با
  HTTP 424 برگشتند؛ دادهٔ ساختگی وارد نشد و این blocker به provider وابسته است.

### نتیجهٔ restore کامل ایزوله

- تلاش اول با `--jobs=2` به خطای `chunk not found` برای chunk فشرده رسید؛ این
  رفتار با محدودیت restore موازی TimescaleDB سازگار است.
- تلاش دوم پس از `timescaledb_pre_restore()` و با `--jobs=1` واقعاً شروع شد و
  بدون خطای داده‌ای پیش رفت، اما مقصد ایزوله قبل از تکمیل به حدود ۱۵٫۵GB رسید
  و فضای آزاد میزبان به حدود ۱۲GB کاهش یافت. برای جلوگیری از پرشدن دیسک، process
  متوقف و فقط دیتابیس موقت ناقص `temce_restore_full_20261215` حذف شد؛ فضای آزاد
  به حدود ۴۱٫۷GB برگشت.
- نتیجهٔ فعلی: archive کامل و `pg_restore --list` تأیید شده، اما restore کامل
  TimescaleDB در این میزبان **قابل sign-off نیست** و به پنجره/دیسک بزرگ‌تر یا
  مقصد تست مناسب نیاز دارد. دیتابیس اصلی و backup اصلی تغییری نکردند.

## پیگیری اجرای بدون Backup — ۱۴۰۵-۰۹-۲۵ / ۲۰۲۶-۱۲-۱۶

- بنا بر دستور جدید، از این نقطه هیچ backup یا restore جدیدی اجرا نمی‌شود؛
  این گزارش فقط از شواهد موجود استفاده می‌کند و archive قبلی حذف یا بازنویسی
  نشده است.
- preflight استفادهٔ خصوصی با `python scripts/private_single_user_preflight.py`
  با **PASS** پایان یافت: محیط، `PRIVATE_MODE`، احراز هویت، ثبت‌نام، PostgreSQL،
  Redis، کلید امضا، salt و secret صف بررسی شدند. وضعیت BrsApi در این اجرا
  `db-only` بود و دریافت زنده ادعا نشد.
- پس از migration افزایشی، head دیتابیس `0197_safe_token_and_mapping_uniqueness`
  است؛ شمارش سریع محلی `brsapi_nav_records=5965` و `data_gaps` باز برابر ۵۵
  بود. این شمارش به‌تنهایی سلامت یا کامل‌بودن داده را ثابت نمی‌کند.
- رگرسیون‌های متمرکز دسترسی/داده/اجرای خصوصی: **۳۰ passed، ۱ warning**؛
  مجموعهٔ متمرکز قبلی AllSymbols/NAV/upsert نیز **۸۶ passed، ۱۴ warning** بود.
- اجرای `alembic check` با exit=1، drift گستردهٔ قدیمی در type/nullable/comment/index
  و constraint را دوباره نشان داد؛ بنابراین migration کامل schema بدون قرارداد
  داده و بررسی مرحله‌ای اعمال نشد.
- اجرای `tests/comprehensive::TestBacktest` با ۱۹ شکست متوقف‌کننده بود؛ علت
  مشاهده‌شده در این محیط، نبودن `tenant_id`/membership فعال در token fixture و
  سپس rate-limit شدن تست‌هاست (403/429)، نه مجوزی برای حذف guardهای امنیتی.
  قراردادهای auth/entitlement مربوط به backtest در تست مستقل **۳۰/۳۰** پاس
  شدند. fixture جامع باید با tenant واقعیِ تست ایزوله بازنویسی شود.

### رأی به‌روز

- استفادهٔ خصوصی تحلیلی: **Go مشروط**؛ preflight و رگرسیون‌های متمرکز موفق‌اند،
  اما محیط فعلی BrsApi زنده نیست.
- معاملهٔ زنده در محدودهٔ این محصول نیست و به‌عنوان blocker محصولی ارزیابی نمی‌شود.
  وضعیت انتشار عمومی و SaaS همچنان **No-Go** است تا رفع schema drift، تعیین
  تکلیف ۲۴ پاسخ بدون مشاهدهٔ NAV و اصلاح fixture/integration backtest؛ هیچ‌کدام
  با دادهٔ ساختگی یا حذف کنترل امنیتی بسته نشده‌اند.

## صف پیگیری کنترل‌شده — ۱۴۰۵-۰۹-۲۵ / ۲۰۲۶-۱۲-۱۶

این بخش فقط وضعیت جدید را ثبت می‌کند؛ داده‌های جدول‌ها، آرشیو و گزارش‌های
baseline بازنویسی یا حذف نشده‌اند. backup و restore جدید نیز اجرا نشده است.

### ۱) schema drift — در صف P0، migration آماده ولی اعمال‌نشده

- ممیزی رابطه‌محور اصلاح شد تا table، partitioned relation و view را از هم
  اشتباه نگیرد. در اتصال فعلی `daily_history` و `intraday_trades` وجود دارند،
  اما **view** هستند، نه جدول رمزارز: اولی روی
  `brsapi_historical_daily` و دومی روی `brsapi_intraday_trades` به‌علاوهٔ
  `intraday_trades_deprecated` ساخته شده‌اند.
- ممیزی رابطه‌محور جدید: ۲۶۵ جدول، ۱۵ view، بدون ORM relation گمشده برای این
  دو نام؛ ۷۷ relation خارج از ORM ثبت شد که بخشی از آن viewها و جداول legacy
  است. هیچ حذف یا backfill انجام نشد.
- migration افزایشی `0198_safe_brsapi_indexes.py` با تست TDD آماده شد؛ فقط
  index/unique guardهای افزایشی دارد و پیش از unique constraint duplicate را
  بررسی می‌کند. تست migration: **۲ passed**.
- به‌دلیل وجود ingestion زنده و اسکن سنگین روی جداول بزرگ، اجرای این migration
  روی دیتابیس فعلی به head اعمال نشد؛ head تأییدشده همچنان
  `0197_safe_token_and_mapping_uniqueness` است. این تصمیم از lock و اختلال در
  ثبت حدود ۱۰ میلیون ریزمعامله جلوگیری کرد.
- `alembic check` همچنان drift قدیمی type/nullable/comment/index/constraint
  را نشان می‌دهد و هنوز **سبز نیست**. این blocker باید در پنجرهٔ امن و جدول‌به‌جدول
  با قرارداد داده حل شود؛ تغییر خودکار انجام نشده است.

### ۲) NAV — اصلاح طبقه‌بندی انجام شد؛ ۲۴ مورد «بدون مشاهده» هستند

- پاسخ HTTP 424 با `dependency_failed` فقط در endpoint NAV اکنون با کد
  `nav_no_data` ثبت می‌شود و sync آن را `success=true, outcome=empty` می‌کند؛
  نه data gap کاذب و نه NAV صفر/ساختگی تولید می‌شود.
- تست‌های مرتبط client/sync/NAV: **۷۱ passed، ۱ warning**.
- ۲۴ نماد قبلی از provider مشاهدهٔ NAV معتبر نگرفتند؛ این نتیجه به معنی نبودن
  NAV برای همهٔ نمادهای بازار نیست. سیاست فعلی فقط fund identity تأییدشده را
  مجاز می‌کند و برای صندوق/نمادی که provider مشاهده ندارد، no-data گزارش می‌دهد.

### ۳) provider زنده — probe read-only تأیید شد، تنظیم پایدار تغییر نکرد

- با فعال‌سازی فقط برای همان process و سقف یک درخواست،
  `AllSymbols(type=1)` با HTTP 200 و **۱۶۷۱ رکورد** پاسخ داد.
- `.env` و حالت پایدار برنامه به `BRSAPI_ENABLED=true` تغییر داده نشد؛ بنابراین
  preflight خصوصی همچنان db-only باقی می‌ماند و این probe به معنی فعال‌سازی
  دائمی provider یا شروع bulk download نیست.

### ۴) Backtest جامع — ۸ سبز، ۱۱ شکست واقعی/قابل‌تفکیک

- fixture جامع به token دارای `tenant_id` و context تستی معتبر اصلاح شد؛ کنترل
  membership در production حذف نشده و تست‌های authz مستقل باقی مانده‌اند.
- اجرای تازهٔ `TestBacktest`: **۸ passed، ۱۱ failed، ۲ warning**.
- شکست‌های باقی‌مانده دو دسته‌اند: (الف) دادهٔ تعدیل‌شدهٔ فولاد/شپنا ناقص یا
  مبهم است و موتور درست fail-closed می‌کند؛ (ب) endpoint rate-limit واقعی
  `5/min` در تست قدیمی چند درخواست متوالی را به 429 رساند. rate limit حذف یا
  با skip عمومی پنهان نشده است. برای sign-off باید fixture ایزوله با دادهٔ
  تاریخی معتبر و bucket مستقل تست تعریف شود.

### رأی فعلی

- استفادهٔ خصوصی تحلیلی با دادهٔ موجود: **Go مشروط**.
- provider زندهٔ دائمی، backfill گسترده و انتشار عمومی SaaS: **No-Go**.
- صف بعدی: migration drift در پنجرهٔ امن، تکمیل قرارداد دادهٔ backtest، سپس
  اجرای محدود provider/NAV؛ همهٔ این مراحل بدون دست‌کاری دادهٔ موجود انجام می‌شوند.

## پیگیری بعدی — ۱۴۰۵-۰۹-۲۵ / ۲۰۲۶-۱۲-۱۶ — اصلاح امن بک‌تست

- بررسی read-only نما نشان داد که برای `فولاد` و `شپنا` در بازهٔ آزمون چند
  ردیف با `open/high/low=0` و `close>0` وجود دارد. این‌ها کندل معتبر نیستند؛
  هیچ ردیفی حذف یا اصلاح نشد.
- خوانش بازه‌ای adjusted/raw اکنون این ردیف‌های غیرمثبت را در مرز query کنار
  می‌گذارد؛ قیمت ساختگی تولید نمی‌شود و اعتبارسنجی OHLC همچنان سخت‌گیرانه باقی
  است. تست رگرسیون این قرارداد اضافه و سبز شد.
- بک‌تست همچنان برای داده‌ای که `execution_status=unknown` دارد، سود را محاسبه
  نمی‌کند و پاسخ صریح «tradable execution was not verified» می‌دهد. این کنترل
  عمداً حفظ شده است؛ historical price به‌تنهایی مجوز شبیه‌سازی fill نیست.
- fixture تست جامع به‌جای تکرار یک IP، برای هر درخواست یک peer تست مستقل دارد؛
  محدودکنندهٔ واقعی حذف نشده و تست‌های اختصاصی rate-limit همچنان مسیر 429 را
  بررسی می‌کنند. در صورت نبود دادهٔ execution-verified، تست انتظار رد ایمن را
  دارد، نه موفقیت جعلی.
- اجرای تازهٔ `tests/comprehensive/test_all.py::TestBacktest`: **۱۹ passed،
  ۱ warning**. اجرای `tests/unit/test_adjusted_price_golden.py`: **۸ passed،
  ۲۰ skipped، ۱ warning**.

### وضعیت جاری

- به `daily_history`، `intraday_trades`، آرشیو و داده‌های ریزمعاملات دست زده
  نشد؛ migration `0198` هنوز اعمال نشده و head همچنان `0197` است.
- live trading در دامنه نیست. برای استفادهٔ خصوصی تحلیلی وضعیت **Go مشروط**
  باقی است؛ برای انتشار عمومی/SaaS وضعیت **No-Go** تا زمان رفع schema drift،
  تأیید provider/NAV و فراهم‌شدن دادهٔ execution-verified باقی می‌ماند.

### شواهد نهایی همین نشست

- رگرسیون ترکیبیِ adjusted reader، Backtest، client/sync/NAV، ممیزی schema و
  migration guard: **۱۰۸ passed، ۲۰ skipped، ۱ warning**.
- `py_compile` برای فایل‌های تغییرکرده: **موفق**؛ `git diff --check` برای
  فایل‌های همین اصلاح: **موفق**.
- head خوانده‌شدهٔ دیتابیس: `0197_safe_token_and_mapping_uniqueness`؛ migration
  `0198` اعمال نشده است.
- هنگام بررسی، یک فرایند ingestion موجود در حال ثبت در
  `brsapi_intraday_trades` بود و عمداً متوقف نشد. هیچ جدول یا ردیف داده‌ای در
  این اصلاح تغییر نکرد.
- اجرای ممیزی رابطه‌ای جدید در همین پنجره به‌علت طولانی‌شدن دسترسی catalog در
  کنار ingestion متوقف شد و artifact ناقص تولید نشد؛ این اجرای ناکام به‌عنوان
  موفقیت ثبت نشده است. ممیزی قبلیِ کامل همچنان مرجع است و فرآیند ingestion و
  autovacuum موجود دست‌نخورده باقی ماندند.
- اعتبارسنجی آفلاین migration از head فعلی `0197` تا `0198` موفق شد و SQL
  تولیدشده فقط شامل index/constraintهای افزایشی و به‌روزرسانی version است؛ روی
  دیتابیس اجرا نشد. اجرای زنجیرهٔ کامل از ابتدای migrationها در حالت offline
  بدون `schema_only` به خطای قدیمی migration `0001` (`None.fetchone`) رسید؛
  migration اعمال‌شده ویرایش نشد. با مسیر رسمی `-x schema_only=1` و خروجی UTF-8،
  زنجیرهٔ کامل `0001 → 0198` با موفقیت به‌صورت SQL تولید شد؛ این خروجی فقط
  review است و اجرا نشده است.
- گزارش NAV موجود: ۵۰۸ موفق، ۳۴۲ skip و ۲۴ failure. فهرست failureها در گزارش
  اجرای NAV باقی است؛ برای آن‌ها داده یا مقدار جایگزین ساخته نشد.
- اجرای واقعی و کنترل‌شدهٔ `alembic upgrade head` انجام شد؛ migration `0198`
  هنگام ساخت index روی `brsapi_intraday_trades` به `lock_timeout=2s` رسید و
  کامل rollback شد. سپس read-only تأیید شد: head همچنان `0197` است و هیچ‌یک
  از index/constraintهای `0198` ایجاد نشده‌اند. ingestion فعال با PID ثبت‌شده
  متوقف نشد.

### تفکیک دقیق schema drift — ۱۴۰۵-۰۹-۲۵ / ۲۰۲۶-۱۲-۱۶

- برای جلوگیری از برداشت اشتباه از خروجی `alembic check`، parser گزارش‌گر
  read-only در [scripts/alembic_drift_report.py](../scripts/alembic_drift_report.py)
  اضافه و با تست‌های واحد پوشش داده شد. این ابزار فقط خروجی ثبت‌شده را طبقه‌بندی
  می‌کند و هیچ DDL، DML، backfill یا migration اجرا نمی‌کند.
- اجرای آن روی [artifacts/alembic_detected_20261216.txt](../artifacts/alembic_detected_20261216.txt)
  نشان داد: ۳۹۰ پیام detected، شامل ۱۴۶ پیام informational مربوط به sequenceهای
  SERIAL و ۲۴۴ مورد actionable.
- تفکیک actionable: ۵۸ تغییر نوع، ۷۱ تغییر nullable، ۳۳ index افزوده، ۲۶
  index تغییرکرده، ۴۵ comment و ۱۱ unique constraint افزوده. بنابراین drift
  یک اختلاف واحد نیست و نمی‌توان با یک migration عمومی یا `alembic revision
  --autogenerate` آن را ایمن تلقی کرد.
- برچسب عملیاتی: ۱۴۰ مورد ریسک بالا (type/nullable/constraint)، ۵۹ مورد
  ریسک متوسط (index) و ۱۹۱ مورد کم‌ریسک/اطلاع‌رسانی (comment/sequence).
  این برچسب جایگزین بررسی قرارداد داده، duplicate scan و پنجرهٔ نگهداری نیست.
- وضعیت حل: **حل نشده، اما طبقه‌بندی و قابل پیگیری شد**. head دیتابیس همچنان
  `0197` است؛ به‌دلیل ingestion فعال، هیچ جدول یا ردیفی تغییر نکرده و migration
  `0198` دوباره اجرا نشده است. گام بعدی باید برای هر دسته یک migration افزایشی
  مستقل با preflight داده و rollback plan باشد؛ ابتدا جداول کوچک‌تر، و
  `brsapi_intraday_trades` فقط در پنجرهٔ بدون ingestion.
- برنامهٔ اجرایی استخراج‌شده از drift نیز فقط به‌صورت review gate ثبت شد:
  nullable پس از null-scan، type پس از قرارداد داده و cast برگشت‌پذیر، index پس
  از بررسی lock/اندازه، و unique constraint پس از duplicate-scan. هیچ‌کدام
  خودکار اعمال نمی‌شوند. این منطق در `build_migration_plan` همان گزارش‌ساز
  پیاده و با تست واحد پوشش داده شده است.

### preflight محدود constraintها — ۱۴۰۵-۰۹-۲۵ / ۲۰۲۶-۱۲-۱۶

- اسکن فقط‌خواندنی با `statement_timeout=5s` و سقف اسکن ۲۰۰MB اجرا شد؛ هیچ
  `DELETE`، `UPDATE`، `ALTER` یا migration اجرا نشد.
- `brsapi_gold_coin_history` با اندازهٔ تقریبی ۲۷MB اسکن شد و **۰ گروه تکراری / ۰
  ردیف اضافه** داشت؛ constraint هدف هنوز ایجاد نشده است.
- `brsapi_candlesticks` با اندازهٔ تقریبی ۲GB به‌دلیل سقف اسکن عمداً بررسی نشد؛
  نتیجهٔ آن **unknown** است، نه clean.
- اسکن `brsapi_gold_currency_pro_daily_history` با اندازهٔ تقریبی ۱۴۷MB در
  timeout پنج‌ثانیه‌ای متوقف شد؛ نتیجه **unknown** است.
- اسکن `brsapi_intraday_trades` نیز timeout شد و constraint idempotency آن
  وجود ندارد؛ این جدول برای بررسی کامل به پنجرهٔ جدا و روش آنلاین/تقسیم‌شده
  نیاز دارد. هیچ ingestion یا داده‌ای متوقف یا تغییر داده نشد.
- بنابراین migration `0198` همچنان برای اجرا آمادهٔ خودکار نیست و head دیتابیس
  همچنان `0197` باقی می‌ماند.
