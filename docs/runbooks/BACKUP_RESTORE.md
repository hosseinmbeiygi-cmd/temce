# Backup و Restore امن TEMCE

این runbook برای محیط محلی یا دیتابیس تستِ جداگانه است. روی production، staging
یا دیتابیس ناشناس restore انجام ندهید.

## پیش‌نیاز

- PostgreSQL client tools شامل `pg_dump` و `pg_restore`؛
- `DATABASE_URL` فقط مربوط به همان محیط ایزوله؛
- `BACKUP_DIR` در مسیر نگهداری امن و خارج از source tree؛
- دسترسی اپراتور به محل backup و فضای کافی.

## پشتیبان‌گیری زمان‌بندی‌شده

`PostMarketBackupJob` در ساعت ۱۵:۳۰ تهران ثبت شده است، اما برای جلوگیری از
نوشتن ناخواسته روی محیط نامشخص، پیش‌فرض آن خاموش است. پس از تعیین محیط و محل
نگهداری مجاز، فقط با تنظیم صریح زیر فعالش کنید:

```powershell
$env:TEMCE_BACKUP_ENABLED = "true"
$env:BACKUP_DIR = "D:\temce-test-backups"
```

اجرای job بدون `TEMCE_BACKUP_ENABLED=true` به‌صورت `skipped` ثبت می‌شود و
هیچ `pg_dump` یا نوشتن فایلی انجام نمی‌دهد. فعال‌سازی واقعی و بررسی archive
همچنان باید در محیط مجاز با credential همان محیط انجام شود.

## ساخت backup

ابتدا environment را به‌صورت امن تنظیم کنید و سپس دستور تعریف‌شده‌ی پروژه را
اجرا کنید:

```powershell
$env:ENV = "development"
$env:BACKUP_DIR = "D:\temce-test-backups"
python scripts/backup_postgres.py --auto
```

موفقیت فقط وقتی معتبر است که خود `pg_dump` بدون خطا پایان یابد و فایل dump در
مسیر مورد انتظار وجود داشته باشد. نبود `pg_dump` یا نبود credential به‌معنی
backup موفق نیست. `PostMarketBackupJob` علاوه بر وجود فایل، بلافاصله
`pg_restore --list` را نیز اجرا می‌کند؛ اگر archive قابل‌خواندن نباشد، job
شکست‌خورده گزارش می‌شود و backup معتبر فرض نمی‌گردد.

## فهرست و verify

```powershell
python scripts/backup_postgres.py --list
python scripts/backup_postgres.py --verify <file-name-from-list>
```

`--verify` فقط ساختار archive را با `pg_restore --list` بررسی می‌کند و restore
محسوب نمی‌شود.

## ممیزی تازگی داده

ممیزی خواندنی تازگی جداول را می‌توان جداگانه اجرا کرد:

```powershell
python scripts/verify_table_freshness.py --failures --max-seconds 90
```

این دستور به‌صورت read-only به PostgreSQL وصل می‌شود، برای هر query سقف زمانی
دارد و در صورت طولانی‌شدن کل ممیزی با کد خطا متوقف می‌شود. timeout یا خروجی
ناقص به‌معنی سلامت داده نیست و باید روی محیط ایزوله بررسی شود.

## Restore drill در DB ایزوله

نام DB مقصد باید از قبل ساخته‌شده، جدا از production/staging و با داده‌ی تست
مشخص باشد. guard کد بدون متغیر زیر restore را رد می‌کند:

```powershell
$env:ENV = "development"
$env:TEMCE_RESTORE_TARGET = "isolated"
$env:TEMCE_RESTORE_ENV_ID = "private-test-2026-12"
$env:TEMCE_RESTORE_DATABASE = "temce_test"
$env:BACKUP_DIR = "D:\temce-test-backups"
python scripts/backup_postgres.py --restore <file-name-from-list>
```

`TEMCE_RESTORE_ENV_ID` باید شناسه‌ی صریح همان محیط تست باشد و
`TEMCE_RESTORE_DATABASE` باید دقیقاً با نام دیتابیس داخل `DATABASE_URL` یکسان
باشد. نبودن هرکدام یا ناهماهنگی نام دیتابیس باعث توقف restore می‌شود. این متغیرها
و credential واقعی را در log، report یا commit ثبت نکنید.

برای جلوگیری از restore روی مقصد نامعلوم، host دیتابیس نیز باید یکی از مقصدهای
local/isolated مورد تأیید اسکریپت باشد (`localhost`، `127.0.0.1`، `::1`،
`postgres` یا `timescaledb`) و نام دیتابیس باید marker محیط ایزوله مانند
`test`، `isolated`، `qa`، `temp` یا `private` داشته باشد. صرفاً تنظیم
`TEMCE_RESTORE_TARGET=isolated` برای مقصد remote یا نام‌گذاری‌شده‌ی عمومی کافی
نیست.

اسکریپت همچنان تأیید متنی `yes` می‌خواهد. پس از restore، حداقل این موارد را
در همان DB تست بررسی کنید:

1. اتصال و migration version؛
2. تعداد چند جدول کلیدی در برابر manifest backup؛
3. یک query خواندنی API و health/readiness؛
4. امکان rollback یا حذف کل DB تست پس از ثبت نتیجه.

`TEMCE_RESTORE_TARGET=isolated` مجوز production نیست؛ فقط تصدیق اپراتور برای
هدف جداگانه است.

## الزام TimescaleDB در restore کامل

برای دیتابیس دارای TimescaleDB، restore موازی با `pg_restore --jobs` مجاز نیست؛
ممکن است chunk فشرده پیش از chunk والد restore شود و خطای `chunk not found`
ایجاد کند. ترتیب امن زیر را اجرا کنید:

```powershell
$env:PGPASSWORD = "<isolated-db-password>"
psql -h 127.0.0.1 -U postgres -d <isolated-db> `
  -v ON_ERROR_STOP=1 `
  -c "CREATE EXTENSION IF NOT EXISTS timescaledb" `
  -c "SELECT timescaledb_pre_restore()"

pg_restore --jobs=1 --no-owner --no-privileges --exit-on-error `
  --dbname=<isolated-db> <directory-or-archive>

psql -h 127.0.0.1 -U postgres -d <isolated-db> `
  -v ON_ERROR_STOP=1 -c "SELECT timescaledb_post_restore()"
```

`timescaledb_pre_restore()` باید پیش از `pg_restore` و
`timescaledb_post_restore()` فقط پس از پایان موفق آن اجرا شود. اگر restore با
خطای chunk متوقف شد، مقصد ایزولهٔ ناقص را نگه ندارید؛ آن را از نو بسازید و
ترتیب بالا را با `--jobs=1` تکرار کنید. این الزام از مستندات رسمی TimescaleDB
است و برای dump فعلی TEMCE نیز لازم است.

