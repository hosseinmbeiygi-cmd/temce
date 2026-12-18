# TEMCE — معماری محصول و نقشه‌ی آماده‌سازی SaaS

تاریخ: ۱۴۰۵-۰۹-۱۲ / 2026-12-03  
وضعیت: ممیزی و اصلاحات P0 انجام شده؛ انتشار عمومی هنوز مشروط است.

## 1) نتیجه‌ی اجرایی

TEMCE از نظر کد یک monolith لایه‌ای با workerهای جدا و یک هسته‌ی مشترک داده
است. این ساختار برای استفاده‌ی خصوصی مناسب است و برای SaaS عمومی لازم نیست
در قدم اول به microservice تبدیل شود. مرزهای اصلی باید با قراردادهای API،
tenant scope، entitlement و job queue محکم شوند؛ جداکردن سرویس‌ها بعداً و فقط
در نقاط پرترافیک انجام شود.

مسیر پیشنهادی:

1. اکنون: private-first، داده‌ی تهران، paper trading و دسترسی رایگان کنترل‌شده.
2. بتای محدود: tenant isolation کامل، quota و audit، backup/restore drill و
   billing webhook واقعی.
3. SaaS عمومی: فروش مستقل هر ماژول از طریق plan/add-on، بدون کپی‌کردن منطق
   دسترسی در endpointها.

## 2) ساختار فعلی و مرزهای معماری

```text
apps/api/endpoints       HTTP/WebSocket و اعتبارسنجی درخواست
services/                use-caseها، quota، entitlement، orchestration
domain/                  قوانین قابل تست بازار، alert، option، backtest، ML
repositories/            دسترسی پایدار به PostgreSQL/Redis
models/                  ORM و migration contract
ingestion/ + jobs/       دریافت، کیفیت داده، زمان‌بندی و صف
apps/ml_worker/           آموزش/پیش‌بینی جدا از API
frontend/                رابط کاربر و داشبوردها
```

قانون وابستگی: endpoint نباید مستقیماً SQL یا provider را صدا بزند؛ service
باید از repository و domain rule استفاده کند؛ ingestion قبل از ذخیره quality
gate را اجرا کند؛ jobها idempotent و قابل retry باشند.

نقاط مرزی موجود که باید حفظ شوند:

- identity: `services/user_service.py` و `apps/api/endpoints/auth.py`
- tenant/billing: `models/product_platform.py` و `apps/api/endpoints/entitlements.py`
- داده‌ی بازار: `ingestion/storage/`, `repositories/quote_repository.py`,
  `repositories/trade_repository.py`
- زمان تهران: `jobs/market_hours.py` و `core/time/market_dates.py`
- asynchronous work: `jobs/definitions/` و workerهای `apps/`

## 3) وضعیت ده ماژول محصول

| ماژول | شواهد کد موجود | وضعیت | کار بعدی |
|---|---|---|---|
| ingestion/storage | `ingestion/`, `StorageLayer`, quality migrations | P0 قابل استفاده خصوصی | provider health، replay و backfill قابل بازگشت |
| UI/UX | `frontend/` و routeهای متعدد API | P1 | یک shell واحد، loading/error state، RTL و تست browser |
| alerts | `domain/alerts/`, `services/alert_service.py`, alert jobs | P0 هسته موجود | اتصال همه‌ی routeها به entitlement و delivery audit |
| options | `domain/options/`, `services/options_*`, endpoints | P1 | قرارداد داده‌ی live، محدودیت محاسبات و تست سناریو |
| backtesting | `domain/backtest/`, `services/*backtest*`, jobs | P1 | snapshot داده، جلوگیری از look-ahead و reproducibility artifact |
| ML | `domain/ml/`, `apps/ml_worker/`, `services/ml_*` | P1 | registry/version، approval، drift و explainability |
| basic screener | `services/screener_service.py`, `screener.py` | P0/P1 | quota، cache و خروجی استاندارد |
| advanced screener | `smart_screener_v2.py`, `screener110.py` | P1 | هزینه‌سنجی query و plan gate |
| gold | `services/gold/`, `apps/api/endpoints/gold*` | P1 | provider SLA، kill-switch و تفکیک داده‌ی واقعی/برآوردی |
| silver/commodities | commodity/currency services و مدل‌های بازار | P2 | تعریف قرارداد محصول مستقل و منبع رسمی قیمت |

موجودبودن فایل به معنی آماده‌بودن برای فروش عمومی نیست؛ هر ماژول باید علاوه
بر منطق، contract test، tenant scope، entitlement، quota، observability و
runbook داشته باشد.

## 4) مدل دسترسی و Entitlements

منبع تصمیم فقط سرور است:

```text
request -> authenticated user -> active tenant membership
         -> subscription/plan + grants -> capability decision
         -> quota reservation -> use case -> usage/audit event
```

سه مفهوم از هم جدا بمانند:

- `capability`: مانند `quotes.read`, `alerts.basic`, `options.analytics`.
- `quota`: مانند تعداد نماد، اجرای backtest، پیام alert یا درخواست BrsApi.
- `grant`: دسترسی دستی/رایگان با زمان انقضا، reason و actor audit.

مدل تجاری پیشنهادی برای «۸۰٪ رایگان»:

- Free: داده‌ی روزانه، جست‌وجوی پایه، screener پایه، paper trading، تعداد
  محدود alert و backtest.
- Add-on: options، advanced screener، ML، gold، alert delivery بیشتر و API.
- Team/Private: اعضای tenant، گزارش و quota بالاتر.

در private mode، operator می‌تواند به کاربر با grant رایگان دسترسی بدهد؛ این
دسترسی باید تاریخ انقضا و audit داشته باشد و هرگز با تغییر client-side flag
فعال نشود.

## 5) Billing و فروش مستقل ماژول‌ها

هسته‌ی provider-neutral موجود است: plan، subscription، subscription item،
entitlement grant و billing event. برای انتشار عمومی هنوز این موارد لازم است:

- انتخاب درگاه ایرانی/بین‌المللی و قرارداد مبلغ/مالیات/بازگشت وجه؛
- webhook inbox با idempotency و signature verification؛
- reconciliation روزانه‌ی provider با subscription داخلی؛
- invoice و وضعیت‌های `pending/paid/failed/refunded/cancelled`؛
- عدم اعطای entitlement صرفاً بر اساس redirect موفق کاربر.

تا انتخاب درگاه و credential واقعی، provider ساختگی اضافه نمی‌شود. فروش هر
ماژول از طریق `plan_entitlements` یا add-on item انجام شود، نه شرط‌های پراکنده
در endpointها.

## 6) قرارداد داده و بازار تهران

- زمان تصمیم بازار سهام تهران از `jobs/market_hours.py` عبور می‌کند و در حالت
  `CLOSED` یا `UNKNOWN` برای jobهای حساس fail-closed است.
- holiday loader فایل JSON را می‌خواند؛ تقویم رسمی بورس باید جداگانه و
  versioned نگهداری شود. نمونه‌ی فعلی تقویم کامل عملیاتی نیست.
- `quotes` و `trades` اکنون علاوه بر مقدار legacy، دو provenance صریح دارند:
  `gregorian_date` و `shamsi_date`. migration آن `0140` است.
- backfill تاریخی تا زمان تعیین policy منبع و timezone انجام نمی‌شود؛ تبدیل
  حدسی تاریخ جلالی به میلادی ممنوع است.
- داده‌ی TSETMC که `side` معامله ندارد، با مقدار ساختگی buy/sell پر نمی‌شود.

## 7) امنیت و داده

P0های انجام‌شده:

- tenant context از membership فعال ساخته می‌شود؛ Chat به `user_id` ارسالی
  client اعتماد نمی‌کند.
- Redis quota با Lua atomic و operation idempotency کار می‌کند و در قطعی
  Redis fail-closed است.
- quality gate در ingestion و constraintهای PostgreSQL از داده‌ی نامعتبر
  جلوگیری می‌کنند.
- backup script parsing امن URL، جلوگیری از path traversal و `--verify` دارد.

P1های لازم پیش از beta:

- تکمیل tenant scope برای resourceهای قدیمی؛
- اجرای access-control matrix و negative tests برای هر ماژول؛
- secret rotation، rate limit per tenant، audit retention و alerting؛
- restore drill واقعی و آزمون Redis/PostgreSQL outage؛
- policy حذف/خروجی داده‌ی کاربر و نگهداری داده.

## 8) استقرار و عملیات

محیط محلی/خصوصی:

```text
alembic upgrade head
make api                 # یا اجرای معادل uvicorn در PowerShell
make backup-list
```

محیط Compose:

```text
docker compose config --quiet
make docker-up
```

قبل از production:

- secrets واقعی در secret manager، نه repository؛
- health live/ready و metrics برای API، worker، Redis، PostgreSQL و provider؛
- محدودکردن startup sync و جلوگیری از مصرف ناخواسته‌ی quota؛
- backup زمان‌بندی‌شده با restore verification؛
- runbook برای provider outage و market-closed behavior.

## 9) برنامه‌ی مرحله‌ای P0/P1/P2

### P0 — استفاده‌ی خصوصی امن

- migration تا `0140` و health checks؛
- register/login/profile/paper-trading smoke؛
- grant رایگان operator و entitlement server-side؛
- Tehran market gate و holiday data معتبر؛
- data quality و جلوگیری از داده‌ی مصنوعی؛
- backup عملیاتی و یک restore drill.

### P1 — بتای محدود SaaS

- tenant scope همه‌ی resourceهای حساس؛
- provider billing واقعی، webhook و reconciliation؛
- quota برای options/backtest/ML/screener/gold؛
- تست browser برای مسیرهای اصلی RTL؛
- observability، rate-limit per tenant و outage drills.

### P2 — مقیاس و فروش مستقل

- جداکردن workerها یا سرویس‌ها فقط بر اساس bottleneck واقعی؛
- data warehouse/read replica برای گزارش و backtest؛
- ML governance و model registry چندنسخه‌ای؛
- silver/commodity به‌عنوان محصول مستقل؛
- self-serve billing، invoice و analytics درآمد.

## 10) Go/No-Go

### Private controlled use — Go مشروط

Go فقط وقتی صادر شود که migration `0140`، PostgreSQL/Redis، auth smoke،
paper-trading smoke و backup/restore عملیاتی موفق باشند. تست loopback فعلی
موفق است؛ backup واقعی این محیط به‌دلیل نبودن `pg_dump` و Docker daemon هنوز
اثبات نشده است.

### Public SaaS beta — فعلاً No-Go

تا انتخاب درگاه، webhook/reconciliation، tenant audit کامل، تقویم رسمی تهران،
outage drill و CI کامل انجام نشده، انتشار عمومی انجام نشود. رسیدن به «۸۰٪
رایگان» به‌تنهایی معیار ایمنی یا آمادگی انتشار نیست.

## 11) نخستین کارهای اجرایی بعدی

1. ابزار backup/restore عملیاتی را روی host مقصد نصب و یک restore drill ثبت کن.
2. تقویم رسمی بورس تهران را وارد فایل versioned کن و برای سال‌های هدف تست کن.
3. ماتریس capability/quota ده ماژول را در `plan_entitlements` seed کن.
4. برای options، backtest، ML، screener و gold تست tenant/entitlement اضافه کن.
5. درگاه و قرارداد billing را انتخاب کن؛ سپس webhook و reconciliation را
   با TDD بساز.
6. تست browser RTL برای register، داشبورد بازار، alert و paper trading اجرا کن.

## شواهد و فایل‌های کلیدی

- [گزارش پیگیری ممیزی](../../AUDIT_REPORTS/PRODUCTIZATION_AUDIT_20261202/IMPLEMENTATION_FOLLOWUP.md)
- [تست loopback عمومی API](../../AUDIT_REPORTS/PRODUCTIZATION_AUDIT_20261202/api_private_smoke.py)
- [تست واقعی auth و paper trading](../../AUDIT_REPORTS/PRODUCTIZATION_AUDIT_20261202/api_auth_paper_smoke.py)
- [migration provenance تاریخ](../../migrations/versions/0140_market_date_provenance.py)
- [loader ساعات/تعطیلات تهران](../../jobs/market_hours.py)
- [مدل پلتفرم محصول](../../models/product_platform.py)
