# گزارش ایمنی downgrade و سازگاری مسیر نوشتن — مهاجرت ۰۱۳۳

دامنه: فقط `migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py` و سه سناریوی خواسته‌شده.
تاریخ اجرا: ۲۰۲۶-۱۲-۰۲ · میزبان: Windows، Python 3.11.9، asyncpg 0.31.0، SQLAlchemy 2.0.51، PostgreSQL 18.4.

---

## ۰. حکم کوتاه

| سناریو | نتیجه | شمارش |
|---|---|---|
| ۱ — downgrade روی دیتابیس با شکل عملیاتی | **قبول**: upgrade فقط مهر revision زد؛ downgrade قبل از هر تغییری متوقف شد | ۹ قبول / ۰ خطا |
| ۲ — حفظ ریزثانیه در چرخهٔ up → down → up | **قبول**: هر چهار لحظه در ۶ رقم اعشار یکسان ماندند | ۱۲ قبول / ۰ خطا |
| ۳ — نوشتن از مسیر واقعی برنامه | **رد**: مقدار naive‑UTC سه‌ونیم ساعت عقب‌تر ذخیره می‌شود | ۵ قبول / ۱۲ خطا (در هر دو شکل) |

هیچ کد محصولی تغییر نکرد. تنها فایل تغییر‌یافته `0133` است.

---

## ۱. دروازهٔ انتشار (پیش از ویرایش بررسی شد)

| بررسی | نتیجه |
|---|---|
| ردیابی git برای ۰۱۳۳ | `?? migrations/versions/0133_…py` — هیچ‌گاه commit نشده |
| `my_first_db` (عملیاتی) | `alembic_version = 0132`، ستون `timestamp with time zone` → ۰۱۳۳ اعمال نشده |
| سایر دیتابیس‌های سرور | `golddesk_test`, `hossein`, `my_first_db`, `phase0_it_20261026`, `postgres` — هیچ‌کدام ۰۱۳۳ ندارند |
| head پروژه | `0134 (head)` — فایل کاربر (`0134_product_platform.py`، با `down_revision="0133"`) |

نتیجه: ۰۱۳۳ روی هیچ محیط دائمی اعمال نشده بود، پس ویرایشش مجاز است. تنها نکتهٔ تازه این است که ۰۱۳۳ اکنون **والد** ۰۱۳۴ شده؛ خودش هنوز منتشر نشده.

> به همین دلیل همهٔ اجراها به `0133` پین شدند، نه `head`؛ وگرنه مهاجرت پلتفرم کاربر (۰۱۳۴) هم وارد آزمون من می‌شد.

---

## ۲. تغییرات فایل ۰۱۳۳ (حداقلی)

فایل: `migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py` — ۲۱۴۷۷ بایت، `ruff check` پاک.

**الف) نشانگر (marker) برای تشخیص شاخه.** `upgrade()` فقط در شاخه‌ای که واقعاً تبدیل می‌کند، کامنت ستون را به یک JSON تبدیل می‌کند و کامنت قبلی را در آن نگه می‌دارد:

```
{"converted": true, "migration": "0133", "prior_comment": "<کامنت قبلی یا null>"}
```

شاخهٔ no-op (ستون از قبل `timestamptz`) هیچ چیزی نمی‌نویسد. بنابراین «نشانگر هست» یعنی «این نسخه واقعاً تبدیل کرده» و «نشانگر نیست» یعنی «این ستون از جای دیگری `timestamptz` بوده».

**ب) `downgrade()` اول نشانگر را می‌خواند.** اگر نبود، **قبل از هر تغییری** `RuntimeError` با پیام روشن می‌دهد. چون migrationها در یک تراکنش اجرا می‌شوند، `alembic_version` هم جابه‌جا نمی‌شود؛ یعنی «توقف» واقعی است، نه `return` که فقط نسخه را جلو می‌برد. اگر نشانگر بود: تبدیل، بازگرداندن کامنت قبلی، بازسازی `vw_fund_symbols` و matview.

**ج) حفظ ریزثانیه در `USING`:**

```sql
CASE WHEN (extract(microsecond FROM fetched_at)::bigint % 1000000) = 0
     THEN to_char(fetched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')
     ELSE to_char(fetched_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') END
```

یعنی ۱۹ کاراکتر برای ثانیهٔ کامل (همان قالبی که تولیدکننده‌ها می‌نویسند) و ۲۶ کاراکتر وقتی کسر ثانیه دارد؛ هر دو داخل `varchar(30)`.

**د)** بخش «Downgrade safety» در docstring، شامل این نکته که downgrade یک عملیات عمدی است نه rollback رفلکسی.

---

## ۳. سناریو ۱ — downgrade روی دیتابیس با شکل عملیاتی

```
python audit\alerts-detail\tests\verify_0133_safety.py opshape
```

درون آزمون: `DATABASE_URL=<temce_dg_opshape> python -m alembic upgrade 0132` → شکل‌دهی به شکل عملیاتی (`fetched_at timestamptz DEFAULT now()`، matview با `instrument_id`، `vw_fund_symbols`) → seed چهارده ردیف مصنوعی → عکس‌برداری → `alembic upgrade 0133` → `alembic downgrade 0132`.

خروجی واقعی Alembic:

```
| [0133] already timestamptz — no type change, no view rebuild
| INFO  [alembic.runtime.migration] Running upgrade 0132 -> 0133, …
schema fields changed by a no-op upgrade: []
```

`[]` یعنی از ۱۲ فیلد مقایسه‌شده هیچ‌کدام تغییر نکرد. سپس:

```
| RuntimeError: 0133 downgrade stopped before changing anything: this instance was not
  converted by 0133 (no marker on brsapi_symbol_snapshots.fetched_at), so the column is
  already in its 0132 shape. …
  -> exit=1
```

| وضعیت | قبل از upgrade | بعد از upgrade | بعد از downgrade |
|---|---|---|---|
| revision | 0132 | 0133 | **0133** (بدون تغییر) |
| نوع ستون | `timestamp with time zone` | همان | همان |
| default | `now()` | `now()` | `now()` |
| کامنت ستون | `operational column comment` | همان | همان |
| نوع `fetched_at` در `vw_fund_symbols` | `timestamptz` | همان | همان |
| تعریف `vw_fund_symbols` | بدون تغییر | بدون تغییر | بدون تغییر |
| تعریف matview | بدون تغییر | بدون تغییر | بدون تغییر |
| تعداد ستون matview | ۷۱ | ۷۱ | ۷۱ |
| `instrument_id` در matview | دارد | دارد | دارد |
| ایندکس‌های matview / ACL PUBLIC / کامنت | دست‌نخورده | دست‌نخورده | دست‌نخورده |
| epoch ردیف‌ها | 1796116500، 1796116501.25، 1796116502، 1796116503 | همان | همان |

نتیجهٔ ۹ بررسی: هیچ تغییری رخ نداد. ستون به `varchar(30)` برنگشت و هیچ view‌ای بازسازی نشد.

> توضیح فنی: `digest` قبل و بعد از upgrade یکی نیست، چون رشتهٔ `revision` داخل هش است؛ اما مقایسهٔ فیلد‌به‌فیلد که `revision` را کنار می‌گذارد `[]` داد و digest بعد از upgrade و بعد از downgrade عیناً یکی است (`1b587daa39e37c5c`).

**چرا این تنها راه درست بود:** نوع ستون این دو شاخه را از هم جدا نمی‌کند — «نصب تازه پس از ۰۱۳۳» و «شکل عملیاتی» هر دو `timestamptz` با `DEFAULT now()` و matview دارای `instrument_id` هستند. حدس از روی نوع، همان فاجعه‌ای بود که سناریو ۱ منع کرده است.

---

## ۴. سناریو ۲ — حفظ ریزثانیه

```
python audit\alerts-detail\tests\verify_0133_safety.py precision
```

نصب تازهٔ ۰۱۳۲ (`varchar(30)`)، چهار مقدار مصنوعی، سپس upgrade → downgrade → upgrade. مقایسه بر پایهٔ epoch (UTC) است، نه ساعت نمایش‌داده‌شده:

| ردیف | مقدار ورودی | epoch انتظار | epoch بعد upgrade | epoch بعد downgrade | epoch بعد re-upgrade |
|---|---|---|---|---|---|
| PREC-1 | `2026-12-01 09:15:01.123456` | 1796116501.123456 | همان | همان | همان |
| PREC-2 | `2026-12-01 09:15:02.5` | 1796116502.500000 | همان | همان | همان |
| PREC-3 | `2026-12-01 09:15:03` | 1796116503.000000 | همان | همان | همان |
| PREC-4 | ` 2026-12-01 09:15:04.000001 ` (با فاصله) | 1796116504.000001 | همان | همان | همان |

متن ذخیره‌شده پس از downgrade (همان‌طور که در ستون `varchar(30)` نشست):

```
2026-12-01 09:15:01.123456
2026-12-01 09:15:02.500000
2026-12-01 09:15:03          ← ثانیهٔ کامل، ۱۹ کاراکتر
2026-12-01 09:15:04.000001
```

پس `varchar(30)` محدودیت نبود؛ حداکثر طول ۲۶ کاراکتر است و هیچ ریزثانیه‌ای حذف نشد.

قرارداد نشانگر هم در همین اجرا سنجیده شد:

```
column comment after upgrade:    {"converted": true, "migration": "0133", "prior_comment": "prior note"}
column comment after downgrade:  prior note
column comment after re-upgrade: {"converted": true, "migration": "0133", "prior_comment": "prior note"}
```

یعنی نشانگر نوشته می‌شود، در downgrade پاک و کامنت اصلی بازگردانده می‌شود، و در upgrade دوباره نوشته می‌شود. هیچ کامنت مستندسازی قربانی نمی‌شود.

**یافتهٔ جانبی (مهم برای تصمیم rollback):** پس از downgrade، نویسندهٔ واقعی برنامه دیگر نمی‌تواند بنویسد:

```
writer after downgrade: DBAPIError: asyncpg.exceptions.DataError: invalid input for query
argument $34 in element #0 of executemany() sequence: datetime.datetime(2026, 12, 2, 19, …
```

`$34` همان پارامتر `fetched_at` است: ستون `varchar` شده ولی تولیدکننده‌ها `datetime` می‌فرستند. پس downgrade نوشتن را متوقف می‌کند و باید عمدی باشد — این در docstring مهاجرت ثبت شد.

---

## ۵. سناریو ۳ — نوشتن از مسیر واقعی برنامه

```
python audit\alerts-detail\tests\verify_0133_safety.py writer     # شکل عملیاتی  (0133 = no-op)
python audit\alerts-detail\tests\verify_0133_safety.py writernew  # شاخهٔ تبدیل‌شده
```

بدون شبکه و بدون ingestion: fixture مصنوعی از `TsetmcParser.parse_all_symbols(...)` (`brsapi/parsers/tsetmc.py:88`)، سپس همان stamping سرویس (`_naive_utc` → `brsapi/services/sync_service.py:572`، انشعاب `:582`) و همان فراخوانی واقعی:

```python
BulkUpsertRepository(session, SymbolSnapshotModel).bulk_insert(
    records, on_conflict_update=True, conflict_target=["symbol", "fetched_at"])
```

پروسهٔ Python واقعاً غیر UTC است: `utcoffset = 3:30:00`. TimeZone نشست PostgreSQL هم سه‌گانه عوض شد.

### نتیجه: مقدار naive‑UTC جابه‌جا ذخیره می‌شود

نمونهٔ واقعی (شکل عملیاتی، نشست UTC):

```
[UTC] stored 2026-12-02 16:28:14Z epoch=1796228894 | intended 2026-12-02 19:58:14Z epoch=1796241494
```

انحراف بر حسب ثانیه (منفی = عقب‌تر ذخیره شده):

| TimeZone نشست | bind با `datetime` naive | bind با `datetime` aware‑UTC | bind با رشته (`'YYYY-MM-DD HH:MM:SS'`) |
|---|---|---|---|
| `UTC` | **−12600** | 0 | 0 |
| `Asia/Tehran` | **−12600** | 0 | **−12600** |
| `America/New_York` | **−12600** | 0 | **+18000** |

−۱۲۶۰۰ ثانیه = ۳ ساعت و ۳۰ دقیقه = دقیقاً offset میزبان. و مستقل از TimeZone نشست است. یعنی:

* `datetime` بدون tzinfo برای ستون `timestamptz` توسط asyncpg به‌عنوان **زمان محلی میزبان** تفسیر می‌شود (نه UTC، نه TimeZone سرور)؛
* `datetime` با tzinfo درست است (۰ در همهٔ حالت‌ها)؛
* رشتهٔ بدون offset تابع **TimeZone نشست** است.

هر دو شکل دیتابیس یک نتیجه دادند: ۵ قبول / ۱۲ خطا در هرکدام.

### مکان دقیق عیب

| لایه | مکان | نقش |
|---|---|---|
| تولید مقدار | `brsapi/parsers/tsetmc.py:104` و `:143` | `datetime.now(UTC).replace(tzinfo=None)` → naive UTC |
| stamping | `brsapi/services/sync_service.py:582` (با `_naive_utc` در `:301-308`) | مقدار naive را دست‌نخورده به رکورد می‌گذارد |
| اعلان ORM | `brsapi/models/tsetmc.py:126-127` | کامنت می‌گوید «timestamptz در دیتابیس زنده» ولی کد `mapped_column(DateTime)` است، یعنی naive |
| bind | `brsapi/repositories/base.py:343` (`bulk_insert`) | همان `datetime` به asyncpg می‌رسد |
| تفسیر | لایهٔ asyncpg برای `timestamptz` | naive = زمان محلی میزبان |

### آیا ۰۱۳۳ این عیب را ساخته است؟ نه — ولی آن را عمومی می‌کند

* روی شکل عملیاتی، ۰۱۳۳ هیچ کاری نکرد (`already timestamptz — no type change`) و همان جابه‌جایی دیده شد → **عیب از قبل در production وجود دارد** و ۰۱۳۳ آن را نساخته است.
* روی نصب تازه، پیش از ۰۱۳۳ همین bind **خطای سخت** می‌داد (`invalid input for query argument: … (expected str, got datetime)`)؛ بعد از ۰۱۳۳ تبدیل به یک جابه‌جایی خاموش می‌شود.
* خطر واقعی برای انتشار: همین کد روی میزبان UTC مقدار درست و روی میزبان +03:30 مقدار جابه‌جا می‌نویسد. اگر دادهٔ یک نصب تازه روی میزبان UTC تولید و با دادهٔ production مقایسه شود، دو قرارداد زمانی در یک ستون جمع می‌شوند — همان دسته اشکالی که در یافتهٔ ۶٫۶ مستند شد.

طبق دستور، کد محصول را تغییر ندادم؛ رفع آن نیاز به تأیید جدا دارد. دو گزینهٔ رفع (فقط برای تصمیم‌گیری، اجرا نشده):

1. در مرز نوشتن `tzinfo=UTC` اضافه شود (یا `DateTime(timezone=True)` در ORM + تولید aware) — کم‌ترین تغییر و سازگار با `timestamptz` عملیاتی؛
2. قرارداد naive نگه داشته شود و ستون `timestamp without time zone` باشد — با شکل عملیاتی فعلی نمی‌خواند و ۰۱۳۳ را نقض می‌کند.

---

## ۶. رگرسیون (فقط آزمون‌های مرتبط)

| اجرا | نتیجه |
|---|---|
| `verify_0133.py upgrade` (تبدیل کامل، ۱۴ ردیف، بازسازی matview/view/ایندکس/ACL/کامنت، breadth، چرخهٔ up→down→up) | ۱۵ قبول / ۰ خطا |
| `verify_0133.py fresh` (نصب تازه: نوع، default، ریزثانیه، breadth، رفع `market_breadth: missing`) | ۱۱ قبول / ۰ خطا |

این دو فایل آزمون به `0133` پین شدند (به‌جای `head`) تا مهاجرت ۰۱۳۴ کاربر وارد آزمون نشود.

**اجرا نشد (با دلیل):** `liveshape` (با سناریو ۱ پوشش داده شد)، `guard` و `guard2`. diff این مرحله فقط بعد از `ALTER` یک `COMMENT` می‌نویسد و شاخهٔ no-op و مسیر fail-closed دست‌نخورده‌اند؛ تکرار آن آزمون‌ها اطلاعات تازه‌ای نمی‌داد.

---

## ۷. آنچه اجرا نشد

* هیچ اتصال نوشتنی یا اجرای مهاجرت روی `my_first_db` (عملیاتی).
* هیچ ingestion، درخواست شبکه، پیام واقعی، کپی داده یا `commit`/`push`.
* هیچ تغییری در `0123_ingestion_core_tables.py`، `0134_product_platform.py`، `engine.py`، `risk.py`، `notifier.py` یا صف تحویل.
* شبیه‌سازی «پروسهٔ Python با TZ غیر UTC»: در ویندوز `time.tzset` وجود ندارد و `TZ` اثر نمی‌کند، اما پروسه در همین میزبان واقعاً `+03:30` است، پس شرط برقرار بود؛ TimeZone نشست PostgreSQL هم صریحاً سه حالت سنجیده شد.
* سایر اقلام مؤکول‌شدهٔ ۶٫۶ (۳۰ ستون order book، `jsonb` شدن `raw_json`، `integer` شدن `sector_id`، طول‌های `varchar`، `id`، `vw_symbol_master` و …).

> در جریان سناریو ۳ یک ناسازگاری از همان دستهٔ ۶٫۶ دوباره دیده شد: `sector_id` در DDL نصب تازه `varchar(20)` است ولی ORM آن را `Integer` می‌داند (`brsapi/models/tsetmc.py:54`) و parser عدد می‌فرستد؛ روی نصب تازه نوشتن با `TypeError: expected str, got int` شکست می‌خورد. این عیب مستقل از ۰۱۳۳ است و در آزمون فقط همان یک مقدار برای عبور از سد سازگار شد تا bind مربوط به `fetched_at` سنجیده شود.

---

## ۸. منابع موقت و اثبات دست‌نخوردگی عملیاتی

دیتابیس‌های موقت این مرحله (همه حذف شدند): `temce_dg_opshape`، `temce_dg_precision`، `temce_write_op`، `temce_write_new`، `temce_write_0133` (باقی‌ماندهٔ اجرای اول)، و `temce_0133_fresh`/`temce_0133_upgrade` که خود آزمون‌ها پاک کردند.

لیست فعلی سرور: `golddesk_test`, `hossein`, `my_first_db`, `phase0_it_20261026`, `postgres`, `template0`, `template1`.

عملیاتی، پس از همهٔ اجراها:

```
database: my_first_db
alembic_version: 0132
fetched_at type: timestamp with time zone
fetched_at default: now()
matview instrument_id: True
vw_fund_symbols exists: True
```

---

## ۹. فایل‌ها

| فایل | وضعیت |
|---|---|
| `migrations/versions/0133_brsapi_snapshot_fetched_at_timestamptz.py` | **تغییر یافته** (تنها فایل محصول) |
| `audit/alerts-detail/tests/verify_0133_safety.py` | جدید — سه سناریو |
| `audit/alerts-detail/tests/drop_temce_dbs.py` | جدید — پاک‌سازی `temce_*` |
| `audit/alerts-detail/tests/verify_0133.py` | تغییر جزئی: هدف `head` → `0133` |
| `گزارش-ایمنی-downgrade-0133.md` | همین گزارش |

---

## ۱۰. موانع باقی‌مانده

1. **مانع مکانیکی انتشار ۰۱۳۳: ندارد.** upgrade روی شکل عملیاتی no-op است، downgrade در آن شاخه قبل از هر تغییری متوقف می‌شود، و ریزثانیه در چرخهٔ رفت‌وبرگشت حفظ می‌شود.
2. **مانع صحت (خارج از ۰۱۳۳):** مسیر نوشتن مقدار naive‑UTC را به‌اندازهٔ offset میزبان جابه‌جا می‌کند. اگر ۰۱۳۳ بدون رفع آن منتشر شود، نصب‌های تازه همان رفتار production را میراث می‌برند و روی میزبان با TZ متفاوت نتیجه فرق می‌کند. رفع آن تغییر کد محصول است و به تأیید جدا نیاز دارد.
3. نشانگر روی کامنت ستون است: اگر کسی بعداً کامنت ستون را دستی بازنویسی کند، downgrade محافظه‌کارانه امتناع می‌کند. این جهت خطا امن است، ولی در مستندسازی عملیات باید بدانید.
