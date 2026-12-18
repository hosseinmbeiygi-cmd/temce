# گزارش رفع خطای تأییدشدهٔ `load_market` — مهاجرت ۰۱۳۳

**تاریخ:** ۲ دسامبر ۲۰۲۶ — **مخزن:** `HEAD=d19e4b10` (branch `main`)

**دامنه:** فقط همین خطا. صف تحویل، `engine.py`، `risk.py`، مهاجرت‌های قدیمی و تغییرات کاربر دست نخوردند. روی دیتابیس عملیاتی هیچ فرمانی اجرا نشد، هیچ داده‌ای کپی نشد، ingestion و ارسال پیام واقعی انجام نشد و commit/push نشد.

---

## ۱) تغییر انجام‌شده

یک فایل جدید، و تنها تغییر مخزن در این مرحله:

| مسیر | وضعیت | چیست |
|---|---|---|
| [`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py`](migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py) | جدید | `revision="0133"`, `down_revision="0132"` |

هیچ فایل دیگری ویرایش نشد. تأیید با زمان‌نوشت فایل‌ها:

```
0123_ingestion_core_tables.py                       12/01/2026 01:49:00   (تغییر کاربر، دست‌نخورده)
services/alert_engine/engine.py                     12/01/2026 01:49:00   (تغییر کاربر، دست‌نخورده)
services/alert_engine/risk.py                       12/01/2026 01:49:00   (تغییر کاربر، دست‌نخورده)
services/alert_engine/notifier.py                   12/01/2026 18:17:35   (اصلاح صف، از مرحلهٔ قبل)
migrations/versions/0133_..._timestamptz.py         12/02/2026 21:14:35   (این مرحله)
```

مهاجرت سه کار می‌کند: تبدیل نوع، مدیریت وابسته‌ها، و اعتبارسنجی fail-closed. اگر ستون از قبل `timestamptz` باشد هیچ کاری نمی‌کند (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:384`).

---

## ۲) سیاست منطقهٔ زمانی: UTC اثبات شد، فرض نشد

پیش از نوشتن تبدیل، مسیرهای تولید داده بررسی شد. نتیجه: این ستون **naive UTC** است، نه وقت محلی تهران.

| مسیر | شاهد | معنا |
|---|---|---|
| `brsapi/parsers/tsetmc.py:104` | `now = datetime.now(UTC).replace(microsecond=0, tzinfo=None)` و `:143` `"fetched_at": now` | یک `datetime` بدون tzinfo که ساعت دیواری‌اش UTC است |
| `brsapi/services/sync_service.py:577,582` | `_naive_utc(received_at)` و حفظ نوع پارسر | همان مقدار naive-UTC به asyncpg می‌رسد |
| `core/time/__init__.py:32-39` | `utc_now_naive() -> now_utc().replace(tzinfo=None)` | نام و بدنه صریح‌اند |
| `brsapi/parsers/tsetmc.py:28,348,377` | `datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")` | نویسنده‌های رشته‌ای قدیمی هم UTC بدون offset |

بنابراین عبارت تبدیل، صریح و مستقل از `TimeZone` نشست است (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:408`):

```sql
ALTER TABLE public.brsapi_symbol_snapshots
  ALTER COLUMN fetched_at TYPE timestamp with time zone
  USING (btrim(fetched_at::text)::timestamp AT TIME ZONE 'UTC');
ALTER TABLE public.brsapi_symbol_snapshots
  ALTER COLUMN fetched_at SET DEFAULT now();
```

`SET DEFAULT now()` هم‌شکل عملیاتی است (در ۰۱۳۲ نصب تازه اصلاً default نداشت).

---

## ۳) وابستگی‌ها: دو وابسته پیدا شد، هر دو مدیریت شدند

`ALTER COLUMN ... TYPE` با وجود هر view که این ستون را بخواند شکست می‌خورد. فهرست وابسته‌ها از `pg_depend`/`pg_rewrite` (نه از حدس) گرفته می‌شود (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:157`):

| وابسته | نوع | رفتار مهاجرت |
|---|---|---|
| `mv_latest_brsapi_symbol_snapshot` | مات‌ویو | تعریف/ایندکس‌ها/ACL/کامنت ثبت، DROP، سپس بازسازی با **فهرست صریح ۷۱ ستون** به ترتیب عملیاتی + هر دو ایندکس + ACL + کامنت + `REFRESH` |
| `vw_fund_symbols` | view ساده | تعریف با `pg_get_viewdef(..., true)` ثبت، DROP، سپس بازسازی عیناً؛ ستون `fetched_at` آن طبیعتاً `timestamptz` می‌شود |

هر وابستهٔ دیگر، یا viewی که خودش وابسته داشته باشد (که ترتیب drop/recreate می‌خواهد و این مهاجرت انجامش نمی‌دهد)، باعث **توقف** می‌شود و نامش در خطا می‌آید (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:292`).

**این گارد در عمل کار کرد:** اولین اجرای مهاجرت با این پیام متوقف شد —

```
RuntimeError: [0133] other objects read this column and are not handled by this migration:
[('vw_fund_symbols', 'v')]. Refusing to drop them silently.
```

یعنی به‌جای حذف خاموش یک view، اجرا ایستاد؛ سپس مدیریت آن view به مهاجرت اضافه شد. `vw_fund_symbols` در مخزن **هیچ مصرف‌کننده‌ای ندارد** (جست‌وجوی کل کد: فقط اسکریپت‌های همین audit)، بنابراین تغییر نوع ستون خروجی‌اش بی‌اثر است.

---

## ۴) اعتبارسنجی fail-closed

پیش از هر تغییری، مقادیر شمرده و در صورت شک، اجرا متوقف می‌شود (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:229`). قرارداد ستون: `^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d{1,6})?$` — بدون offset (`migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py:82`).

| حالت | سیاست | نتیجهٔ واقعی اجرا |
|---|---|---|
| `NULL` | مجاز، `NULL` می‌ماند (هیچ لحظه‌ای اختراع نمی‌شود) | ۱ ردیف NULL سالم عبور کرد |
| رشتهٔ خالی | توقف | `holds 1 empty value(s) and 0 value(s) outside the naive-timestamp contract` |
| مقدار با offset یا شکل دیگر | توقف (تبدیل دو قرارداد با هم یعنی حدس) | همان گارد |
| شکل درست ولی تاریخ ناممکن (`2026-02-31`) | توقف با savepoint | `matches the shape but is not a valid timestamp (DatetimeFieldOverflowError: date/time field value out of range: "2026-02-31 10:00:00")` |
| فاصلهٔ اضافی دور مقدار | trim می‌شود، جابه‌جا نمی‌شود | `' 2026-12-01 09:15:03 '` → `09:15:03.000000` |

در هر دو حالت توقف، تراکنش کامل rollback شد: نوع ستون `varchar(30)` ماند، `alembic_version` روی `0132` ماند و مات‌ویو دست‌نخورده ماند.

---

## ۵) فرمان‌ها و نتایج واقعی

هر سناریو روی یک دیتابیس موقت جدا اجرا شد؛ انتخاب دیتابیس با override متغیر محیطی `DATABASE_URL` (که بر `.env` اولویت دارد) انجام می‌شود، پس `.env` دست‌نخورده ماند. سنجه: `audit/alerts-detail/tests/verify_0133.py`.

```
$ python audit/alerts-detail/tests/verify_0133.py fresh
$ DATABASE_URL=<temce_0133_fresh> python -m alembic upgrade head
  | [0133] brsapi_symbol_snapshots.fetched_at is character varying(30)
  | [0133] rows=0 nulls=0 blanks=0 off_contract=0 (contract: naive UTC wall clock, no offset)
  | [0133] dependents: matview=mv_latest_brsapi_symbol_snapshot views=['vw_fund_symbols']
  | [0133] done: timestamptz, dependents rebuilt (matview with an explicit column list)
  -> exit=0
```

| سناریو | چه چیزی سنجیده شد | نتیجه |
|---|---|---|
| **fresh** (نصب از صفر) | نوع/پیش‌فرض، خواندن مقادیر naive به‌عنوان UTC، ریزثانیه، trim، بازسازی مات‌ویو، `load_market` | ۱۱/۱۱ PASS |
| **upgrade** (۰۱۳۲ + دادهٔ ساختگی) | حفظ لحظه‌ها، ACL/کامنت/ایندکس، refresh مات‌ویو، `load_market`، سپس downgrade و upgrade مجدد | ۱۵/۱۵ PASS |
| **liveshape** (اسکیمای هم‌شکل عملیاتی از متادیتا) | عدم تبدیل نوع، دست‌نخوردن تعریف مات‌ویو و مقادیر، `load_market` | ۵/۵ PASS |
| **guard** (مقدار خالی) | توقف، بدون تغییر نوع/نسخه/مات‌ویو | ۴/۴ PASS |
| **guard2** (تاریخ ناممکن) | توقف با پیام مشخص، بدون تغییر | ۴/۴ PASS |

### ۵٫۱ نصب از صفر — عددهای واقعی

```
type: timestamp with time zone
default: now()
utc_rendered: ['2026-12-01 09:15:00.000000', '2026-12-01 09:15:01.250000',
               '2026-12-01 09:15:02.000000', '2026-12-01 09:15:03.000000']
mv_columns: 71      mv_has_instrument_id: True      mv_populated: True
mv_indexes: ['ix_mv_latest_brsapi_snapshot_isin', 'uq_mv_latest_brsapi_symbol_snapshot_symbol']
breadth: {'total': 13, 'advancers_share': 0.6923..., 'decliners_share': 0.3076..., 'median_change_pct': 0.9, ...}
market_breadth_status: last_session        new_entry_gaps: []
```

پیش از اصلاح، همین مسیر `breadth: None` و `market_breadth: missing` و `new_entry_gaps=['market_breadth: missing']` می‌داد.

### ۵٫۲ ارتقا از ۰۱۳۲ — حفظ لحظه‌ها

```
[0133] rows=14 nulls=1 blanks=0 off_contract=0
[delta] same instants for all 9 sampled rows: True
epochs: [1796116500.0, 1796116501.25, 1796116502.0, 1796116503.0]
mv_rows: 14   mv_acl_public: True   mv_comment: audit-probe-comment
```

یعنی مقدار بدون offset `2026-12-01 09:15:01.250000` دقیقاً همان لحظهٔ `epoch=1796116501.25` را می‌دهد — نه ۳٫۵ ساعت جابه‌جا (تفاوت UTC و تهران) و نه یک لحظهٔ دیگر.

### ۵٫۳ اسکیمای هم‌شکل عملیاتی — مسیر no-op

```
| [0133] brsapi_symbol_snapshots.fetched_at is timestamp with time zone
| [0133] already timestamptz — no type change, no view rebuild
PASS: matview definition untouched (already timestamptz)
PASS: row values untouched (no rewrite)
```

### ۵٫۴ برگشت‌پذیری

`downgrade 0132` نوع را به `varchar(30)` برمی‌گرداند، مقادیر را به شکل ساعت دیواری UTC می‌نویسد (`2026-12-01 09:15:00`) و `instrument_id` را از مات‌ویو برمی‌دارد؛ سپس `upgrade head` دوباره لحظه‌ها را بازمی‌گرداند (`epochs[0] == 1796116500.0`).

**محدودیت شناخته‌شده:** downgrade ریزثانیه را به ثانیهٔ کامل می‌برد (`09:15:01.250000` → `09:15:01`) چون ستون مقصد `varchar(30)` است و همهٔ نویسنده‌های موجود هم ثانیهٔ کامل می‌نویسند. مسیر upgrade ریزثانیه را **حفظ می‌کند** (سناریوهای ۱ و ۲).

---

## ۶) دیتابیس عملیاتی دست‌نخورده است

خواندن فقط‌خواندنی (`audit/alerts-detail/tests/check_operational_untouched.py`):

```
database: my_first_db
alembic_version: 0132
fetched_at type: timestamp with time zone
fetched_at default: now()
matview instrument_id: True
vw_fund_symbols exists: True
```

هیچ فرمان alembic روی `my_first_db` اجرا نشد؛ همهٔ اجراها با `DATABASE_URL` به دیتابیس‌های `temce_0133_*` اشاره می‌کردند و مسیر `load_market` هم قبل از خواندن، `current_database()` را با نام دیتابیس موقت مقایسه می‌کرد.

**پاک‌سازی:** شش دیتابیس موقت (`temce_0133_fresh`, `_upgrade`, `_liveshape`, `_guard`, `_guard2`, `_probe`) حذف شدند. فهرست فعلی کلاستر فقط دیتابیس‌های قبلی را دارد: `golddesk_test`, `hossein`, `my_first_db`, `phase0_it_20261026`, `postgres`.

---

## ۷) چیزهایی که آزمایش‌ها گرفتند (سابقهٔ واقعی)

1. **وابستگی پنهان:** اولین اجرا روی `vw_fund_symbols` متوقف شد؛ مدیریتش اضافه شد.
2. **باگ در خود مهاجرت:** `COMMENT ON MATERIALIZED VIEW ... IS $1` شکست خورد (`PostgresSyntaxError: syntax error at or near "$1"`) چون COMMENT پارامتر bind نمی‌پذیرد؛ با literal امنِ quote-escaped جایگزین شد. بدون اجرای واقعی، این باگ به دیتابیس کاربر می‌رسید.
3. **ترتیب در سناریوی آزمایش:** تغییر نوع `sector_id`/`raw_json`/`fetched_at` تا زمانی که مات‌ویو و view وابسته بودند ممکن نبود — همان دلیلی که مهاجرت اول وابسته‌ها را drop می‌کند.

---

## ۸) کار معوق (عمداً انجام نشد)

این مهاجرت **فقط** `fetched_at` را همگرا می‌کند. بقیهٔ اختلاف‌های یافتهٔ ۶٫۶ دست‌نخورده‌اند و برای کار جداگانه ثبت می‌شوند:

- ۳۰ ستون عمق سفارش روی `brsapi_option_snapshots` (و بلوک ناقص `0004b:623-671`).
- `price_lowest_allowed` / `price_highest_allowed` و `id`/PK روی `brsapi_symbol_details`.
- `raw_json` و `assembly` از `text` به `jsonb` (روی `symbol_snapshots`, `symbol_details`, `index_values`).
- `sector_id` / `sub_sector_id` از `varchar` به `integer` روی `symbol_details`.
- طول‌های `code_5`, `code_4`, `market`, `board`, `board_id`, `state`, `index_values.name`.
- `created_at` (نوع و `NOT NULL`) روی `historical_daily`, `option_snapshots`, `nav_records`, و `timestamptz` بودن آن روی `symbol_snapshots`/`index_values`.
- عرض `id` (`bigint` تازه vs `integer` عملیاتی) و `updated_at` روی `symbol_details`.
- view فقط-عملیاتی `vw_symbol_master` که در زنجیرهٔ مهاجرت وجود ندارد.

---

## ۹) چه چیزی اجرا نشد

- تست‌های واحد/یکپارچگی مخزن در این مرحله اجرا نشدند؛ هیچ نتیجهٔ اجرانشده‌ای موفق اعلام نمی‌شود.
- هیچ ingestion، هیچ ارسال پیام و هیچ اتصال نوشتنی به دیتابیس عملیاتی انجام نشد.
- مهاجرت روی دیتابیس عملیاتی اجرا نشد؛ اجرای آن در محیط واقعی تصمیم جداگانه می‌خواهد (وابسته‌ها drop/recreate می‌شوند و مات‌ویو refresh می‌شود).

## ۱۰) فایل‌های این مرحله

| مسیر | چیست |
|---|---|
| `migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py` | مهاجرت (تنها تغییر مخزن) |
| `audit/alerts-detail/tests/verify_0133.py` | سنجهٔ پنج سناریو + downgrade round trip |
| `audit/alerts-detail/tests/probe_view_deps.py` | فهرست/تعریف وابسته‌ها روی ۰۱۳۲ |
| `audit/alerts-detail/tests/check_operational_untouched.py` | اثبات فقط‌خواندنی دست‌نخوردن عملیاتی |
| `audit/alerts-detail/tests/list_dbs.py` | فهرست دیتابیس‌ها برای تأیید پاک‌سازی |
