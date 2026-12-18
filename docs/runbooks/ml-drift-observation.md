# اجرای کنترل‌شدهٔ مشاهدهٔ drift مدل

این runbook فقط برای ثبت یک مشاهدهٔ drift در محیط خصوصی یا بتای ایزوله است.
این مسیر stage مدل را تغییر نمی‌دهد و rollback خودکار انجام نمی‌دهد.

## پیش‌نیازها

- migration افزایشی `0151_ml_lifecycle_events` روی همان محیط اعمال و با
  `alembic current` راستی‌آزمایی شده باشد؛ روی production یا دیتابیس نامشخص
  اجرا نشود.
- `owner_id` از context احراز‌شدهٔ سرور بیاید؛ از `owner_id` ارسالی client
  استفاده نشود.
- `model_id` و `version_id` با همان owner در `ml_models` و
  `ml_model_versions` موجود باشند.
- producer دادهٔ مرجع و دادهٔ جدید را با یک قرارداد versioned و point-in-time
  آماده کند. payload نباید token، credential یا دادهٔ حساس غیرضروری داشته باشد.

## قرارداد job

`ModelDriftObservationJob` در رجیستری worker/scheduler قابل کشف است و این
فیلدها را از `JobContext` می‌گیرد:

| فیلد | الزام | توضیح |
|---|---|---|
| `user_id` | الزامی | مالک سمت سرور در `JobContext` |
| `version_id` | الزامی | نسخهٔ مدل متعلق به owner |
| `model_id` | الزامی | باید با نسخه منطبق باشد |
| `drift_score` یا `reference_data` + `new_data` | یکی الزامی | score باید عددی و finite باشد |
| `actor_id` | پیش‌فرض کنترل‌شده | `ml-drift-monitor` فقط برای observer سیستم |
| `reason` | پیش‌فرض کنترل‌شده | دلیل قابل ممیزی |

اگر owner، شناسهٔ مدل/نسخه، دادهٔ لازم یا score معتبر وجود نداشته باشد، job
fail-closed می‌شود و هیچ eventی ثبت نمی‌کند. در موفقیت، event با action
`drift_observed` در `ml_model_lifecycle_events` ثبت و پس از موفقیت عملیات commit
می‌شود.

## جریان پیشنهادی

1. producer داخلی، context را با owner احراز‌شده و snapshotهای versioned بسازد.
2. job را از همان worker queue موجود dispatch کند.
3. `event_id`، score و وضعیت `drifted` را در log عملیاتی با correlation id ثبت
   کند؛ دادهٔ خام snapshot را در log کپی نکند.
4. event را از مسیر owner-scoped API بررسی کند:
   `GET /api/v1/ml/models/{version_id}/lifecycle-events`.
5. در صورت نیاز به تغییر stage، تصمیم‌گیر مستقل و approver فعال همان tenant از
   مسیرهای lifecycle/rollback استفاده کند. observation به‌تنهایی مجوز تغییر
   stage نیست.

## مرزهای فعلی

- این job هنوز tenant-wide sweep نیست؛ scheduler نباید بدون قرارداد انتخاب
  مدل/نسخه و منبع reference/new آن را با payload حدسی زمان‌بندی کند.
- threshold تجاری drift و سیاست اقدام پس از drift در این runbook تعریف نشده و
  باید با تصمیم محصول/مدل تأیید شود.
- تست unit و registry discovery وجود دارد؛ تست replay/race روی PostgreSQL
  ایزوله و اجرای migration هنوز پیش‌نیاز release است.

## شواهد موجود

- `tests/unit/jobs/test_ml_drift_observation_job.py`
- `tests/unit/jobs/test_ml_job_contracts.py`
- `tests/unit/jobs/test_scheduler_app.py`
- `tests/unit/test_ml_registry_lifecycle.py`
