# TEMCE — راهنمای دریافت داده و پایگاه‌داده

این سند قرارداد عملیاتی دریافت، پالایش، ذخیره‌سازی و بازیابی داده در TEMCE
است. گزارش‌های baseline و migrationهای اعمال‌شده مرجع مستقل خود را حفظ می‌کنند؛
این فایل فقط مستندات تکمیلی است و هیچ جدول موجودی حذف یا بازنویسی نمی‌کند.

## ۱. معماری جریان داده

```text
BrsApi.ir ─────────────┐
TSETMC library ────────┼─> transport guard -> parser -> quality gate
TSETMC official/CDN ──┘                    -> provenance/raw receipt
                                             -> instrument_master identity
                                             -> domain tables/projections
                                             -> alerts/signals/UI/backtest
```

هیچ endpoint نباید مستقیماً از UI یا منطق سیگنال فراخوانی شود. هر دریافت باید
از adapter و parser مشترک عبور کند و منبع، زمان تهران، وضعیت پاسخ و hash پاسخ
خام را ثبت کند.

## ۲. مسیرهای دریافت

### BrsApi

برای AllSymbols، Symbol، History، Candlestick، Transaction، NAV، Shareholder،
Index، Option، IME، Codal و بازارهای Gold/Currency/Commodity/Crypto استفاده
می‌شود.

قرارداد فعلی کلید AIO:

| کنترل | مقدار |
|---|---:|
| سقف AIO روزانه | ۵۰۰۰ درخواست |
| سقف AIO پنجره‌ی ۵ دقیقه‌ای | ۱۰۰۰ درخواست |
| حداقل فاصله‌ی اعلام‌شده‌ی provider | ۵۰ میلی‌ثانیه |
| فاصله‌ی محافظ داخلی TEMCE | ۳۵۰ میلی‌ثانیه |
| بسته‌ی Market_CGCC | خارج از AIO |
| سهمیه‌ی هر API در Market_CGCC | ۱۵۰۰ درخواست مستقل |

سه endpoint متعلق به Market_CGCC باید در تنظیمات و ledger با نام دقیق خودشان
ثبت شوند. تا وقتی قرارداد/کد نام آن‌ها را قطعی نکرده، فقط endpointهایی که در
`brsapi/budget.py` صریحاً ثبت شده‌اند خارج از AIO محسوب می‌شوند و هیچ endpoint
دیگری رایگان فرض نمی‌شود.

سقف AIO بین worker، API و اسکریپت‌ها مشترک است. پاسخ ۳۰۲، ۴۲۹، خطای سهمیه،
redirect و payload نامعتبر باید fail-closed باشند. کلید API هرگز در log، UI یا
گزارش چاپ نمی‌شود.

### کتابخانه‌ی TSETMC

برای تاریخچه، نماد، کندل و سرویس‌هایی که کتابخانه پشتیبانی می‌کند استفاده
می‌شود. این مسیر سهمیه‌ی BrsApi را مصرف نمی‌کند. بااین‌حال محدودکننده‌ی محلی
مشترک دارد تا چند worker باعث فشار و مسدودی IP نشوند. `pytse-client` فقط
adapter کمکی است و خروجی آن باید همان validation و provenance داخلی را طی کند.

### سایت/endpoint اصلی TSETMC

برای market-watch، قیمت، order book و داده‌ی لحظه‌ای از CDN/endpoint رسمی
TSETMC استفاده می‌شود. این مسیر نیز در ledger BrsApi شمرده نمی‌شود.

کنترل مسیرهای مستقیم TSETMC:

- burst محلی ۵ درخواست و نرخ پایدار ۱ درخواست در ثانیه؛
- timeout و اندازه‌ی پاسخ محدود؛
- redirect دنبال نمی‌شود؛
- retry فوری و retry چندباره انجام نمی‌شود؛
- پس از خطای upstream، timeout یا قطع اتصال، cooldown ده‌دقیقه‌ای فعال می‌شود؛
- پس از پایان cooldown فقط یک تلاش جدید مجاز است.

این کنترل «سهمیه» نیست؛ حفاظت عملیاتی مستقل از AIO است.

## ۳. مرجع هویت و جداول

مرجع مرکزی هویت `instrument_master` است. هر داده‌ی نماد باید در صورت امکان
`instrument_id` داشته باشد و `l18` فقط به‌عنوان snapshot/provenance تاریخی
نگه‌داری شود.

شناسه‌های مورد انتظار شامل `l18`, `l30`, `l30_en`, `isin`, `code_12`, `code_5`,
`code_4`, `id`, بازار، تابلو، صنعت و زیرصنعت است.

گروه‌های داده:

| حوزه | داده‌ی ذخیره‌شونده |
|---|---|
| کاتالوگ | AllSymbols و identity/linkهای نماد |
| تابلو | قیمت، حجم، ارزش، حقیقی/حقوقی و order book |
| تاریخی | OHLC، معاملات روزانه و حقیقی/حقوقی |
| کندل | realtime، روزانه، adjusted و unadjusted |
| ریزمعاملات | زمان، قیمت، حجم، canceled و idempotency key |
| صندوق | NAV صدور/ابطال فقط برای fund/ETF |
| شاخص | بورس، فرابورس و منتخب با نوع شاخص |
| سهامداران | name، volume، percent، change و تاریخ snapshot |
| آپشن/IME | قرارداد، سررسید، قیمت، open interest و عمق بازار |
| طلا/ارز/کالا | مقدار، واحد، timestamp و history |
| provenance | raw payload، status، source و hash |

رکورد NAV که `psubtran` یا `predtran` معتبر ندارد وارد projection اصلی نمی‌شود.
side مفقود با مقدار ساختگی تکمیل نمی‌شود. تغییر schema فقط با migration جدید،
افزایشی و قابل rollback انجام می‌شود.

## ۴. کنترل کیفیت

قبل از ذخیره:

1. JSON و shape پاسخ اعتبارسنجی می‌شود؛
2. نماد به `instrument_master` متصل می‌شود؛
3. قیمت، حجم و ارزش منفی/نامعتبر رد می‌شود؛
4. تاریخ و زمان با timezone و تقویم تهران تفسیر می‌شود؛
5. unique key و upsert جلوی تکرار را می‌گیرد؛
6. stale، estimated، unavailable و real از هم جدا می‌مانند؛
7. داده‌ی ردشده برای ممیزی ثبت می‌شود اما وارد projection تحلیلی نمی‌شود؛
8. داده‌ی آینده، side ساختگی و legacy date حدسی پذیرفته نمی‌شود.

## ۵. زمان‌بندی تهران

- پیش‌گشایش ۰۸:۴۵ تا ۰۹:۰۰: سیگنال قطعی ممنوع؛
- بازار اصلی سهام معمولاً تا ۱۲:۳۰؛ session منبع مقدم است؛
- صندوق‌ها session مستقل دارند و بعضی تا ۱۸:۰۰ باز هستند؛
- نماد هشدارشده: فقط همان نماد و endpointهای لازم با فاصله‌ی تنظیم‌شده؛
- NAV همه‌ی صندوق‌ها: حداقل یک‌بار در پایان روز معاملاتی؛
- NAV صندوق هشدارشده: هر دو دقیقه در session همان صندوق؛
- شاخص‌ها: طبق job مستقل و نوع شاخص؛
- روز تعطیل یا وضعیت `UNKNOWN`: برای job حساس fail-closed.

## ۶. retry و ادامه‌پذیری

وضعیت job باید یکی از `started`, `raw_saved`, `stored`, `skipped_existing`,
`empty`, `invalid`, `provider_error`, `cooldown`, `quota_blocked`, `db_error`,
`completed`, `paused` باشد.

برای resume:

1. manifest/checkpoint آخر خوانده می‌شود؛
2. رکوردهای موجود دوباره درخواست نمی‌شوند؛
3. فقط نماد/روزهای ناموفق بعد از cooldown دوباره صف می‌شوند؛
4. `http_424` یا روز فاقد داده quarantine می‌شود؛
5. قطع DNS/شبکه باعث توقف ایمن و حفظ checkpoint می‌شود؛
6. resume هرگز بدون manifest از ابتدا اجرا نمی‌شود.

## ۷. تاریخچه‌ی ارز

`brsapi/services/history_fetch_service.py` و `scripts/fx_history_backfill.py`
مسیر فعلی تاریخچه‌ی ارز را از `Gold_Currency_Pro.php` پیاده می‌کنند و باید
با upsert قابل تکرار باشند. اجرای ادامه‌دار فقط پس از شناسایی manifest و
محیط مجاز انجام می‌شود.

در بازبینی فعلی checkpoint اختصاصی معتبر برای دانلود ارز پیدا نشد و
`BRSAPI_ENABLED` نیز عمداً خاموش است؛ بنابراین درخواست زنده یا فعال‌سازی
خودکار انجام نشده است. این مورد blocker محیطی است، نه ادعای تکمیل دانلود.

## ۸. امنیت و اجرای مجاز

- secret در environment/secret store و خارج از log است؛
- درخواست زنده فقط با feature flag، کلید معتبر و محیط مشخص مجاز است؛
- migration production، restore نامشخص، پرداخت و ارسال پیام واقعی اجرا نمی‌شود؛
- مسیر مستقیم legacy BrsApi مسدود است؛
- تست‌ها با fake transport یا محیط ایزوله اجرا می‌شوند.

## ۹. تست‌ها و فرمان‌های کنترل

```powershell
python -m pytest tests/unit/services/test_tsetmc_transport_governance.py -q
python -m pytest tests/unit/test_brsapi_budget_governor.py tests/unit/brsapi/test_provider_safe_caps.py tests/unit/brsapi/test_legacy_direct_guards.py -q
ruff check services/tsetmc_client.py providers/tsetmc/governance.py providers/base/http_client.py
```

آخرین اجرای ثبت‌شده برای transport شامل ۵ تست governance، ۱۶ تست مسیر
TSETMC/limiter و ۳۶ تست HTTP/معماری با exit code صفر بوده است. هشدار cache
pytest محیطی است و خطای محصول نیست. `z.py` در این بازبینی خارج از دامنه است.

## ۱۰. وضعیت انتشار

سقف‌های AIO و تفکیک Market_CGCC باید با نام دقیق سه endpoint و تست ledger
نهایی شوند. تا زمان تأیید آن نام‌ها، credential واقعی، migration/FK rehearsal،
بازیابی ایزوله و provider contract، TEMCE آماده‌ی انتشار عمومی اعلام نمی‌شود.
