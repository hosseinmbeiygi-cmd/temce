# گزارش اصلاح جابه‌جایی زمان در مسیر نوشتن `brsapi_symbol_snapshots.fetched_at`

دامنه: فقط همان ستون و فقط مسیر نوشتن. فایل‌های `0133`، `0134`، مهاجرت‌های قدیمی، صف تحویل، `engine.py`، `risk.py` و تغییرات کاربر دست‌نخورده‌اند.
تاریخ اجرا: ۲۰۲۶-۱۲-۰۲/۰۳ · Python 3.11.9 · asyncpg 0.31.0 · SQLAlchemy 2.0.51 · PostgreSQL 18.4 · پروسهٔ Python با offset `+03:30` (واقعاً غیر UTC).

---

## ۰. حکم

| پرسش | پاسخ |
|---|---|
| جابه‌جایی زمان رفع شد؟ | **بله.** مقدار naive‑UTC اکنون همان لحظه را ذخیره می‌کند: epoch انتظار `1796116507` = epoch مشاهده‌شده، در هر دو اسکیما و در نشست `UTC` و `Asia/Tehran`. پیش از اصلاح، همان آزمون `1796103907` می‌داد (‎−۱۲۶۰۰ ثانیه). |
| مسیر کامل نوشتن روی نصب تازه هنوز مانع دارد؟ | **بله، یک مانع مستقل:** `sector_id`. روی اسکیمای نصب تازه نوشتن با `DataError: ... $6 ... 12 (expected str, got int)` رد می‌شود. این همان واگرایی مؤکول‌شدهٔ ۶٫۶ است، در دامنهٔ این مرحله نبود و اصلاح نشد. |

---

## ۱. همهٔ مسیرهای نوشتن این ستون

| مسیر | مدل | از مرز اصلاح‌شده عبور می‌کند؟ |
|---|---|---|
| `BrsApiSyncService.sync()` → `_sync_endpoint` (`brsapi/services/sync_service.py:585-622`) | `SymbolSnapshotModel` | **بله — تنها نویسندهٔ واقعی** |
| `sync_all_symbols()` (`:726`) | همان | بله (فقط `sync()` را صدا می‌زند) |
| `brsapi/jobs/registry.py:845,1084,1348,1567` | همان | بله |
| `services/alert_engine/refresh.py:161` | همان | بله |
| `services/sync_master_service.py:188` | همان | بله |
| `scripts/fetch_all_symbols_full.py:117`، `run_brsapi_sync.py:132`، `sync_all_tables.py:148`، `sync_all_tables_auto.py:90`، `sync_live_data.py:44`، `update_all_tables_today.py:168` | همان | بله |
| `apps/api/endpoints/brsapi.py` رجیستری `SECTIONS["all-symbols"]` (`:799`) | همان | بله (از طریق `BrsApiSyncService`) |
| `sync_gold_currency` (`:1515`)، `sync_gold_currency_pro` (`:1670`) | مدل‌های طلا/ارز | نه — و بی‌ربط (`on_conflict_update` برای اسنپ‌شات `False`) |
| `apps/api/endpoints/brsapi.py:660,669` | `CodalAnnouncementModel` | نه |
| `services/market_service.py:804` / `services/trade_service.py:74,101` | `HistoricalDailyModel` / `IntradayTradeModel` | نه |

هیچ `INSERT`/`UPDATE`/`COPY` مستقیم روی این جدول در کد نیست (grep روی `brsapi_symbol_snapshots` فقط خواندن نشان داد؛ `scripts/fix_eps.py:45` هم این جدول را می‌خواند و `screener_profiles` را می‌نویسد).

نتیجه: **یک مرز** کافی است، چون همهٔ نویسنده‌ها از `sync()` عبور می‌کنند.

---

## ۲. تغییر (diff)

### `brsapi/services/sync_service.py`

سه قطعه، همه در همان مرز:

```diff
+def _utc_stamp(value: datetime) -> datetime:
+    """Make a UTC wall clock explicit for a TIMESTAMPTZ column. ..."""
+    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
```

```diff
         # Stamp rows with the actual receive time ...
+        is_snapshot = model_class is SymbolSnapshotModel
         received_at = _naive_utc(getattr(brs_resp, "received_at", None))
         if received_at is not None:
             ...
                     rec["fetched_at"] = received_at_str if isinstance(orig, str) else received_at
+
+        if is_snapshot:
+            # brsapi_symbol_snapshots.fetched_at is TIMESTAMPTZ (migration 0133),
+            # so its stamp must carry the UTC offset. Strings are left alone ...
+            for rec in records:
+                if isinstance(rec, dict):
+                    stamp = rec.get("fetched_at")
+                    if isinstance(stamp, datetime):
+                        rec["fetched_at"] = _utc_stamp(stamp)
 
         # 4. Store
         repo = BulkUpsertRepository(sess, model_class)
-        on_conflict_update = model_class is SymbolSnapshotModel
+        on_conflict_update = is_snapshot
```

جاهای دقیق: `_utc_stamp` در `:310`، `is_snapshot` در `:588`، حلقهٔ نرمال‌سازی در `:601-609`، `on_conflict_update` در `:616`.

چرا این شکل:

* فقط `tzinfo` اضافه می‌شود؛ **هیچ `astimezone` روی مقدار naive** صدا زده نمی‌شود (همان چیزی که ممنوع بود).
* مقدار aware دست‌نخورده برمی‌گردد، پس لحظه‌اش حفظ می‌شود (`+02:00` آزمون شد).
* مقدار رشته‌ای تبدیل نمی‌شود؛ رشته به این ستون نمی‌خورد و رفتار قبلی عوض نشده.
* گارد `model_class is SymbolSnapshotModel` تضمین می‌کند `IndexValueModel`/`SymbolDetailModel`/جدول‌های رشته‌ای و repository عمومی دست‌نخورده بمانند.
* هر دو شاخهٔ stamping پوشش داده می‌شود: مقدار `received_at` و مقدار خودِ parser وقتی `received_at` غایب است.

> توجه: `sync_service.py` پیش از این مرحله هم تغییرات uncommitted کاربر را داشت (بخش Codal/`date_start` و بازچینش import). من فقط همان سه قطعه بالا را اضافه کردم و به بقیه دست نزدم؛ در `git diff` آن بخش‌ها هم دیده می‌شوند ولی کار من نیستند.

### `tests/unit/brsapi/test_sync_outcomes.py`

یک assertion کهنه که قرارداد قدیمی (naive) را قفل کرده بود:

```diff
-    assert captured[0]["fetched_at"] == datetime(2026, 10, 28, 12, 34, 56)
+    assert captured[0]["fetched_at"] == datetime(2026, 10, 28, 12, 34, 56, tzinfo=UTC)
+    assert captured[0]["fetched_at"].utcoffset() == timedelta(0)
```

### فایل جدید آزمون

`audit/alerts-detail/tests/verify_write_stamp.py` (فقط ابزار سنجش، بخشی از محصول نیست).

---

## ۳. آزمون مسیر واقعی (بدون شبکه)

```
python audit\alerts-detail\tests\verify_write_stamp.py meta       # اسکیمای هم‌شکل عملیاتی
python audit\alerts-detail\tests\verify_write_stamp.py fresh      # نصب تازه تا 0133
python audit\alerts-detail\tests\verify_write_stamp.py baseline   # همان هارنس با اصلاح خاموش
```

هر اجرا خودش `current_database()` را برابر نام دیتابیس موقت بررسی می‌کند و به هیچ دیتابیس دیگری وصل نمی‌شود. `BrsApiSyncService.sync()` با یک کلاینت جعلی صدا زده می‌شود، پس `TsetmcParser.parse_all_symbols` → stamping → `BulkUpsertRepository.bulk_insert` همان کد تولید است و هیچ درخواست شبکه‌ای انجام نمی‌شود.

دو دیتابیس:

* `temce_wr_fresh` — `alembic upgrade 0133` (ستونی که ۰۱۳۳ تبدیل کرده).
* `temce_wr_meta` — جدول‌ها از متادیتای ORM ساخته شدند (`SymbolSnapshotModel.__table__.create` + `SyncLogModel`) و سپس `fetched_at` مثل دیتابیس عملیاتی به `timestamptz` تبدیل شد. چون `sector_id` در ORM از نوع `Integer` است، fixture دست‌نخورده روی این اسکیما می‌نویسد.

مقادیر ثابت برای بازتولیدپذیری: `2026-12-01 09:15:07` naive‑UTC و `2026-12-01 11:15:09+02:00`.

### epoch انتظار و مشاهده

| اسکیما | نشست | ورودی | epoch انتظار | epoch مشاهده | نتیجه |
|---|---|---|---|---|---|
| meta | `UTC` | naive `09:15:07` | 1796116507 | **1796116507** | قبول |
| meta | `Asia/Tehran` | naive `09:15:07` | 1796116507 | **1796116507** | قبول |
| fresh (با adapt) | `UTC` | naive `09:15:07` | 1796116507 | **1796116507** | قبول |
| fresh (با adapt) | `Asia/Tehran` | naive `09:15:07` | 1796116507 | **1796116507** | قبول |
| meta | `UTC` / `Asia/Tehran` | aware `+02:00` | 1796116509 | **1796116509** | قبول |
| fresh (با adapt) | `UTC` / `Asia/Tehran` | aware `+02:00` | 1796116509 | **1796116509** | قبول |
| baseline (اصلاح خاموش) | `UTC` | naive `09:15:07` | 1796116507 | 1796103907 | ‎−۱۲۶۰۰ ثانیه، همان عیب قبلی |

نمونهٔ خروجی واقعی:

```
[UTC] full write path: rows=[('BRW-0', '1796116507.000000', '2026-12-01 09:15:07.000000'), …]
PASS: [UTC] full write path: stored epochs equal 1796116507
[Asia/Tehran] aware +02:00: rows=[('OFF-0', '1796116509.000000', '2026-12-01 09:15:09.000000'), …]
PASS: [Asia/Tehran] aware +02:00 keeps the instant 1796116509
baseline: fix disabled: expected=1796116507 observed=1796103907 delta=-12600s host offset=12600s
```

### upsert با کلید `(symbol, fetched_at)`

دو نوشتن با همان نماد و همان لحظه، با `price_last` متفاوت:

| اسکیما | نشست | تعداد ردیف `UPS-0` | `price_last` نهایی |
|---|---|---|---|
| meta | `UTC` | 1 | 1234.0 |
| meta | `Asia/Tehran` | 1 | 1234.0 |
| fresh (با adapt) | `UTC` | 1 | 1234.0 |
| fresh (با adapt) | `Asia/Tehran` | 1 | 1234.0 |

یعنی ردیف تازه ساخته نشد و به‌روزرسانی شد — کلید upsert پس از اصلاح هم دست‌نخورده کار می‌کند.

### نقطهٔ ورود واقعی (`sync_all_symbols`)

روی اسکیمای عملیاتی: `outcome=success`، epoch `1796116507`. (روی نصب تازه اجرا نشد، چون همان fixture دست‌نخورده به `sector_id` می‌خورد.)

### مانع مستقل روی نصب تازه

```
untouched fixture refused: storage_error: DBError: asyncpg.exceptions.DataError:
invalid input for query argument $6 in element #0 of executemany() sequence: 12 (expected str, got int)
```

`$6` همان `sector_id` است: DDL نصب تازه `VARCHAR(20)` است (`0004b_core_baseline.py:764`) ولی ORM آن را `Integer` می‌داند (`brsapi/models/tsetmc.py:54`) و parser عدد می‌فرستد. برای سنجش bind زمان، فقط همین یک مقدار در آزمون به رشته تبدیل شد؛ نتیجهٔ آن ردیف‌های جدول بالا با برچسب «time bind only» گزارش شده است، **نه** «قبولی کامل مسیر نوشتن روی نصب تازه».

---

## ۴. آزمون‌های واحد

| اجرا | نتیجه |
|---|---|
| `pytest tests/unit/brsapi -q` | **265 passed** در ۹۴ ثانیه |
| `pytest tests/unit/test_brsapi_sync_fixes.py tests/unit/test_brsapi_sync_integration.py tests/unit/repositories/test_bulk_upsert_repository.py -q` | **22 passed, 3 deselected** |
| `ruff check brsapi/services/sync_service.py tests/unit/brsapi/test_sync_outcomes.py` | پاک |

یک شکست واقعی هم پیدا شد و رفع شد: `test_records_are_stamped_with_actual_receive_time` مقدار naive را قفل کرده بود (بخش ۲). این یک assertion کهنه بود، نه عیب کد؛ همان لحظه با `tzinfo=UTC` سنجیده می‌شود.

تست‌های downgrade مرحلهٔ قبل بی‌دلیل تکرار نشدند.

---

## ۵. اثر روی خواننده‌ها (تحلیل، اجرا نشده)

مقادیر ذخیره‌شده اکنون ۳:۳۰ جلوتر از قبل‌اند (یعنی درست‌اند). بررسی خواننده‌های همین ستون:

* `services/alert_engine/data.py:423-433` — مبنای پنجرهٔ `cut` از `max(fetched_at)` خودِ جدول می‌آید (`stamp - 8h`)، نه از ساعت دیوار. پس با تغییر مقیاس داده جابه‌جا نمی‌شود.
* `services/iran_fear_greed_index.py:135,190,250` و `services/market_health_index.py:33-40` — برش «امروز» را با `tzinfo=UTC` می‌سازند. پیش از اصلاح، ردیف‌های نوشته‌شده در بازهٔ ۰۰:۰۰–۰۳:۳۰ UTC با برچسب دیروز ذخیره می‌شدند و از این برش بیرون می‌افتادند؛ حالا درست داخل می‌آیند.
* `data.py:486` و `freshness(...)` — سن داده با `now` مقایسه می‌شود؛ قبلاً ۳:۳۰ بیش‌برآورد می‌شد، حالا درست است.

هیچ‌کدام از این‌ها آزمون جدید نخواست و در این مرحله اجرا نشد.

---

## ۶. اجرا نشد

* هیچ اتصالی به دیتابیس عملیاتی — **حتی برای بررسی**. (بنابراین `check_operational_untouched.py` مرحلهٔ قبل عمداً اجرا نشد؛ درخواست این مرحله اتصال حتی برای بازبینی را ممنوع کرده بود.)
* هیچ ingestion، درخواست شبکه، پیام واقعی، کپی داده، بازنویسی دادهٔ تاریخی، `commit`/`push`.
* هیچ تغییری در `0133`، `0134`، مهاجرت‌های قدیمی، `notifier.py`/صف، `engine.py`، `risk.py`، `services/fund_sync_service.py` یا بخش Codal در `sync_service.py`.
* اصلاح `sector_id` (و بقیهٔ اقلام ۶٫۶) انجام نشد.
* آزمون روی محیطی با `timestamp without time zone` (خروجی صرفِ `create_all`) اجرا نشد؛ چنین حالتی نه از نصب تازه و نه از دیتابیس عملیاتی تولید نمی‌شود.

---

## ۷. منابع موقت

دیتابیس‌های `temce_wr_fresh`، `temce_wr_meta`، `temce_wr_baseline` ساخته و در پایان حذف شدند. لیست فعلی سرور: `golddesk_test`, `hossein`, `my_first_db`, `phase0_it_20261026`, `postgres`, `template0`, `template1`.

---

## ۸. جمع‌بندی

* **جابه‌جایی زمان رفع شد.** روی هر دو اسکیما و هر دو TimeZone نشست، epoch ذخیره‌شده برابر epoch مورد انتظار است؛ مقدار aware با offset غیرصفر هم همان لحظه را نگه می‌دارد؛ upsert با همان کلید یک ردیف را به‌روزرسانی می‌کند.
* **مانع باقی‌مانده روی نصب تازه:** `sector_id` (`VARCHAR(20)` در DDL در برابر `Integer` در ORM). تا رفع آن، نوشتن از مسیر کامل روی نصب تازه ممکن نیست؛ اصلاحِ زمان روی همان اسکیما فقط با fixture سازگارشده سنجیده شد.
* ORM همچنان `fetched_at` را `DateTime` (naive) اعلام می‌کند در حالی که ستون `timestamptz` است. اصلاح در مرز نوشتن این ناسازگاری را جبران می‌کند؛ تغییر نوع در ORM خارج از دامنه بود و رفتار خواندن را هم عوض می‌کرد.
