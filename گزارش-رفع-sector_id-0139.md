# گزارش رفع ناسازگاری `sector_id` — مهاجرت ۰۱۳۹

دامنه: فقط `brsapi_symbol_snapshots.sector_id`. `0133`، `0134`، مهاجرت‌های قدیمی، صف تحویل، `engine.py`، `risk.py`، `brsapi/models/tsetmc.py` و تغییرات کاربر دست‌نخورده‌اند.
تاریخ اجرا: ۲۰۲۶-۱۲-۰۳ · PostgreSQL 18.4 · Python 3.11.9 (offset `+03:30`).

---

## ۱. گراف Alembic و جایگاه ۰۱۳۴

```
0132 -> 0133  brsapi_symbol_snapshots.fetched_at: VARCHAR(30) -> TIMESTAMPTZ
0133 -> 0134  Add tenant, entitlement, usage and billing foundation tables
0134 -> 0135  Allow operator-granted access to carry an optional usage quota
0135 -> 0136  Enforce the canonical data contract at the PostgreSQL boundary
0136 -> 0137  Reject missing identity fields that PostgreSQL CHECK treats as unknown
0137 -> 0138  Enforce identity and numeric quality for core market tables
0138 -> 0139  brsapi_symbol_snapshots.sector_id: VARCHAR(20) -> INTEGER   ← این مرحله
```

* `alembic heads` → `0139 (head)` · `alembic branches` → خالی. زنجیره **خطی و تک‌سر** است؛ ۰۱۳۴ دیگر head نیست و سه مهاجرت بعد از آن آمده‌اند.
* ۰۱۳۵–۰۱۳۸ کار کاربر است: سهمیهٔ دسترسی، محدودیت‌های کیفیت داده روی `trade_ticks`/`daily_ohlcv`/`ingestion_market_snapshots`، و `quotes`/`trades`. هیچ‌کدام `sector_id` یا `brsapi_symbol_snapshots` را لمس نمی‌کنند (جست‌وجوی `sector_id` در `migrations/` فقط `0004b` و فهرست ستون‌های ۰۱۳۳ را می‌دهد).
* بنابراین ناسازگاری `sector_id` هنوز باز بود و جای یک revision تازه بعد از ۰۱۳۸ خالی بود.

## ۲. تشخیص روی دیتابیس موقت (بدون اتصال به عملیاتی)

نصب تازه تا `0138` (۷۱ ستون، صفر ردیف) با متادیتای `SymbolSnapshotModel` مقایسه شد — سه اختلاف، بقیه یکسان:

| ستون | نصب تازه ۰۱۳۸ | ORM | حکم |
|---|---|---|---|
| `sector_id` | `character varying(20)` | `Integer` (`tsetmc.py:54`) | **مانع نوشتن** |
| `fetched_at` | `timestamp with time zone` | `DateTime` (naive) | عمدی (۰۱۳۳)؛ نوشتن در مرحلهٔ قبل اصلاح شد |
| `created_at` | nullable، `DEFAULT now()` | `NOT NULL` | مانع نوشتن نیست |

سه ستون فقط-زنده (`gregorian_date`, `shamsi_date`, `updated_at`) همه nullable و بی‌پیش‌فرض‌اند و مانع نمی‌شوند. هیچ ستونی از ORM گم نشده است.

بازتولید خطا روی همان دیتابیس، با fixture دست‌نخورده:

```
untouched fixture refused: storage_error: DBError: asyncpg.exceptions.DataError:
invalid input for query argument $6 in element #0 of executemany() sequence: 12 (expected str, got int)
```

`$6` همان `sector_id` است: parser عدد می‌فرستد، ORM عدد می‌داند، ستون رشته است.

**وابستگی‌ها:** هر دو شیء خوانندهٔ این ستون هستند، پس `ALTER COLUMN … TYPE` بدون بازسازی آن‌ها ممکن نیست:

* `mv_latest_brsapi_symbol_snapshot` (matview، ۷۱ ستون شامل `sector_id`)
* `vw_fund_symbols` (view، با CTE و `s.sector_id`)

## ۳. اصلاح

فایل جدید: `migrations/versions/0139_brsapi_snapshot_sector_id_integer.py` — `revision="0139"`, `down_revision="0138"` (۰۱۳۳ و ۰۱۳۴ دست‌نخورده).

۰۱۳۹ همان الگوی اثبات‌شدهٔ ۰۱۳۳ را دارد:

1. **no-op امن:** اگر ستون از قبل `integer` باشد، هیچ کاری نمی‌کند (بدون تغییر نوع، بدون بازسازی view).
2. **گارد پیش‌فرض:** اگر ستون `DEFAULT` داشته باشد، قبل از هر تغییری با پیام روشن متوقف می‌شود (تصمیمش با مهاجرت نیست).
3. **اعتبارسنجی fail-closed:** تعداد مقادیر خالی، غیرعددی و بیرون از بازهٔ `int4` شمرده می‌شود؛ اگر یکی هم باشد، **قبل از هر تغییری** با شمارش و نمونه‌ها متوقف می‌شود. سپس یک savepoint واقعی `::integer` را امتحان می‌کند تا خطای غیرمنتظره با پیام خودِ مهاجرت بیاید، نه `DataError` وسط بازنویسی جدول. `NULL` همان `NULL` می‌ماند؛ فاصله‌های اضافی `btrim` می‌شوند.
4. **تبدیل:** `ALTER COLUMN sector_id TYPE integer USING (btrim(sector_id::text)::integer)`.
5. **بازسازی وابسته‌ها:** تعریف هر دو شیء با `pg_get_viewdef`، ایندکس‌های matview با `pg_indexes.indexdef`، ACL و کامنت گرفته می‌شود؛ سپس drop → ALTER → recreate + `REFRESH MATERIALIZED VIEW`. هر شیء ناشناخته یا view دارای وابستهٔ خودش، مهاجرت را متوقف می‌کند.
6. **downgrade:** نشانگر JSON در کامنت ستون (با کامنت قبلی داخلش) فقط در شاخه‌ای نوشته می‌شود که واقعاً تبدیل کرده. `downgrade` بدون نشانگر **قبل از هر تغییری** متوقف می‌شود، چون نوع ستون به‌تنهایی نمی‌تواند «تبدیل‌شده توسط ۰۱۳۹» را از «از قبل integer» تشخیص دهد.

## ۴. معیار پذیرش: `sync_all_symbols` با fixture دست‌نخورده

```
python audit\alerts-detail\tests\verify_write_stamp.py fresh
```

این آزمون از ۰۱۳۲ تا `head` (که اکنون ۰۱۳۹ است) بالا می‌رود و **هیچ سازگارسازی‌ای روی fixture انجام نمی‌دهد**:

```
| INFO  [alembic.runtime.migration] Running upgrade 0138 -> 0139, brsapi_symbol_snapshots.sector_id: VARCHAR(20) -> INTEGER.
  untouched fixture wrote: session=UTC rows=[('BRW-0', '1796116507.000000', '2026-12-01 09:15:07.000000'), …]
  [UTC] full write path: outcome=success
  [Asia/Tehran] full write path: outcome=success
  sync_all_symbols: outcome=success epoch=1796116507
```

۲۰ بررسی، صفر خطا:

| بررسی | نتیجه |
|---|---|
| نوشتن با fixture دست‌نخورده (بدون adapt) | موفق |
| epoch ذخیره‌شده در نشست `UTC` و `Asia/Tehran` | `1796116507` = مقدار مورد انتظار |
| stamp با `+02:00` aware | `1796116509` = همان لحظه |
| دو نوشتن با همان `(symbol, fetched_at)` | یک ردیف، مقدار دوم |
| `sync_all_symbols` (نقطهٔ ورود واقعی) | `success`، epoch درست |

یعنی همان معیاری که قبلاً فقط با fixture سازگارشده برآورده می‌شد، اکنون روی نصب تازه و **بدون** هیچ تغییری در fixture برآورده می‌شود.

## ۵. سناریوهای خود ۰۱۳۹

```
python audit\alerts-detail\tests\verify_0139.py fresh     # ۲۳ بررسی
python audit\alerts-detail\tests\verify_0139.py guard     # ۶ بررسی
python audit\alerts-detail\tests\verify_0139.py opshape   # ۱۲ بررسی
```

**fresh — تبدیل با داده، و رفت‌وبرگشت.** ساخت تا ۰۱۳۸، چهار ردیف (`'12'`، `'7'`، `NULL`، `' 42 '`)، سپس `upgrade head`:

```
[0139] brsapi_symbol_snapshots.sector_id is character varying(20)
[0139] rows=4 nulls=1 blanks=0 non_integer=0 out_of_range=0
[0139] dependents: matview=mv_latest_brsapi_symbol_snapshot views=['vw_fund_symbols']
[0139] done: integer, dependents rebuilt from their captured definitions
```

| بررسی | نتیجه |
|---|---|
| نوع ستون و matview و `vw_fund_symbols` | `integer` در هر سه |
| مقادیر | `12`, `7`, `NULL`, `' 42 '` → `42` (فاصله حذف شد، `NULL` ماند) |
| matview | ۷۱ ستون، `instrument_id` موجود، هر دو ایندکس، کامنت و `GRANT SELECT` حفظ، populated، ۴ ردیف |
| downgrade ۰۱۳۸ | `varchar(20)`، همان مقادیر، همان ایندکس‌ها، نشانگر پاک |
| re-upgrade | `integer`، مقادیر یکسان، matview پر |

**guard — fail-closed.** سه مقدار بد (`''`, `'abc'`, `'99999999999'`):

```
RuntimeError: 0139 aborted before changing the column type: brsapi_symbol_snapshots.sector_id
holds 1 empty value(s), 1 non-integer value(s) and 1 value(s) outside int4
(examples: ['', '99999999999', 'abc']). A sector id cannot be invented: …
  -> exit=1
```

پس از توقف: revision همان ۰۱۳۸، نوع ستون همان `varchar(20)`، مقادیر دست‌نخورده، بدون نشانگر، matview دست‌نخورده.

**opshape — دیتابیس هم‌شکل عملیاتی.** ستون از قبل `integer` و بدون نشانگر:

```
[0139] already integer — no type change, no view rebuild
```

سپس `downgrade 0138`:

```
RuntimeError: 0139 downgrade stopped before changing anything: this instance was not
converted by 0139 (no marker on brsapi_symbol_snapshots.sector_id) …
  -> exit=1
```

revision همان ۰۱۳۹ ماند، ستون `integer` ماند، مقادیر و matview دست‌نخورده. یعنی روی دیتابیس عملیاتی (`sector_id` از قبل `integer`) این مهاجرت **هیچ کاری نمی‌کند** و downgrade هم آن را به شکل نصب تازه برنمی‌گرداند.

## ۶. آزمون‌های موجود

| اجرا | نتیجه |
|---|---|
| `pytest tests/unit/test_quote_trade_quality_migration.py tests/unit/test_ingestion_*.py -q` | ۵ passed |
| `ruff check migrations/versions/0139_…py` و اسکریپت‌های آزمون | پاک |

هیچ آزمونی head را pin نمی‌کند (`test_quote_trade_quality_migration.py` فقط محتوای ۰۱۳۸ را می‌خواند)، پس افزودن ۰۱۳۹ چیزی را نمی‌شکند.

## ۷. اجرا نشد

* هیچ اتصالی به دیتابیس عملیاتی — **حتی برای بررسی**. ادعای «عملیاتی `sector_id` را integer دارد» از گزارش واگرایی مرحلهٔ ۶٫۶ و از متادیتای ORM می‌آید، نه از اتصال تازه.
* هیچ ingestion، شبکه، پیام واقعی، کپی داده، `commit`/`push`.
* `sector_id`/`sub_sector_id` در `brsapi_symbol_details` و ستون‌های همان دسته در `brsapi_option_snapshots` **اصلاح نشدند**؛ همان واگرایی‌اند ولی خارج از این معیار پذیرش.
* بقیهٔ اقلام ۶٫۶ (۳۰ ستون order book، `jsonb` شدن `raw_json`، طول‌های `varchar`، عرض `id`) باز است.
* آزمون `load_market`/breadth روی این اسکیما تکرار نشد؛ آن مسیر در مرحلهٔ ۰۱۳۳ با همین اسکیما آزموده شده و ۰۱۳۹ به `fetched_at` و داده دست نمی‌زند.

## ۸. منابع موقت

`temce_0139_fresh`، `temce_0139_guard`، `temce_0139_opshape`، `temce_wr_fresh`، `temce_sid_probe` ساخته و همه حذف شدند. لیست فعلی سرور: `golddesk_test`, `hossein`, `my_first_db`, `phase0_it_20261026`, `postgres`, `template0`, `template1`.

> `probe_out.txt` در ریشهٔ مخزن در working tree حذف شده است؛ کار من نیست (اسکریپت‌های من فقط زیر `audit/` و پوشهٔ موقت می‌نویسند) و آن را بازنگرداندم.

## ۹. جمع‌بندی

| پرسش | پاسخ |
|---|---|
| جابه‌جایی زمان (مرحلهٔ قبل) | رفع شد؛ در این اجرا هم دوباره تأیید شد (epoch = مقدار مورد انتظار). |
| ناسازگاری `sector_id` | **رفع شد** با ۰۱۳۹؛ روی دیتابیس هم‌شکل عملیاتی no-op است. |
| معیار پذیرش (`sync_all_symbols` با fixture دست‌نخورده روی نصب تازه) | **برآورده شد** — روی دیتابیس موقت، بدون هیچ سازگارسازی. |

آنچه هنوز مانع «انتشار» است، دیگر این مسیر نیست: ۰۱۳۹ فایل تازه و ردیابی‌نشده است و روی هیچ محیط دائمی اجرا نشده؛ اجرای آن روی دیتابیس عملیاتی no-op است ولی این تصمیم با شماست. اقلام باقی‌ماندهٔ ۶٫۶ (جزئیات نماد، `jsonb`، طول‌ها، عرض `id`) روی این معیار اثری ندارند و همچنان بازند.
