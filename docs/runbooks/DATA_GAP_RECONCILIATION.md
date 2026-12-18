# Runbook: durable data-gap reconciliation

این runbook برای محیط staging یا تست ایزوله است. روی production، دیتابیس
نامشخص یا فید واقعی بدون تعیین target و تأیید اپراتور اجرا نشود.

## پیش‌نیاز

- PostgreSQL ایزوله و قابل‌شناسایی؛
- snapshot/backup معتبر همان محیط؛
- سرویس API و worker متوقف یا در حالت maintenance کنترل‌شده؛
- migrationهای قبلی تا `0142` بررسی‌شده و `alembic current` ثبت‌شده؛
- provider و credential فقط در محیط مجاز.

## اعمال schema در staging

```text
alembic upgrade head
alembic current
```

انتظار می‌رود head برابر `0143` باشد. سپس فقط با query خواندنی بررسی شود:

```sql
SELECT column_name
FROM information_schema.columns
WHERE table_name = 'data_gaps'
  AND column_name IN (
    'status', 'source', 'last_valid_at', 'detected_at',
    'resumed_at', 'healed_through'
  );

SELECT indexname
FROM pg_indexes
WHERE tablename = 'data_gaps'
  AND indexname = 'idx_data_gaps_symbol_status';
```

اگر schema ناقص است، worker تحلیل و signal باید متوقف بماند؛ وضعیت نامعلوم
نباید به صدور سیگنال تبدیل شود.

## چرخه عملیاتی

1. شکست provider در درخواست نماددار، gap با وضعیت `open` ثبت می‌کند.
2. reconnect فقط وضعیت را به `healing` می‌برد.
3. worker catch-up باید داده‌های ازدست‌رفته را از منبع مجاز واکشی و ترتیب زمانی
   را بازسازی کند.
4. worker باید یک `healed_through` معتبر و timezone-aware ارائه کند؛ نبود آن،
   خطا یا watermark قدیمی، gap را باز نگه می‌دارد.
5. فقط پس از ثبت `healed`، Alert Engine اجازه عبور از گیت را دارد.

هیچ timestamp یا رکوردی از روی حدس ساخته نمی‌شود و داده‌ی ناقص forward-fill
نمی‌شود.

## بررسی پس از اجرا

- یک provider failure کنترل‌شده در staging ایجاد و ثبت `open` را بررسی کنید؛
- reconnect را بررسی کنید؛ باید سیگنال همچنان معلق بماند؛
- catch-up ناقص را اجرا کنید؛ باید `healing` باقی بماند؛
- catch-up کامل با watermark معتبر را اجرا کنید؛ باید `healed` و تصمیم بعدی
  قابل‌تحلیل باشد؛
- پس از restart و با دو worker، همین چرخه را تکرار کنید؛
- لاگ‌ها نباید token، payload محرمانه یا credential داشته باشند.

## وضعیت این مخزن

در snapshot فعلی، head برابر `0143` و دیتابیس شناخته‌شده برابر `0140` گزارش شده
است. migration عمداً روی دیتابیس اجرا نشده؛ بنابراین قبل از استفاده‌ی live،
این runbook باید روی محیط ایزوله اجرا و نتیجه ثبت شود.
