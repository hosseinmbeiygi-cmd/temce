# موارد نیازمند اعتبارسنجی runtime یا تصمیم محصول

این موارد از ممیزی خواندنی حذف نشده‌اند؛ فقط بدون اجرای target یا دسترسی به استقرار واقعی نباید به‌عنوان نتیجه قطعی اعلام شوند.

1. اجرای تست‌های مالکیت برای economic calendar و chat با دو کاربر، admin و چند worker.
2. اثبات این‌که ChatEngine در چه pathهایی history/profile کاربر انتخاب‌شده را read/write می‌کند و آیا response cross-user قابل مشاهده است.
3. fault injection برای Redis outage: revocation، scheduler publish، queue retry و rate limit.
4. compose config و deploy واقعی با secrets production؛ verify کردن CORS، secure cookie، registration، readiness و TLS.
5. upgrade/downgrade migration روی TimescaleDB نسخه‌های pg15 و pg16 و restore backup.
6. تازگی و منبع داده‌های providerها، سهمیه‌ها، latency و behavior هنگام provider failure.
7. استفاده واقعی از `users.refresh_token` و همه مسیرهای legacy token.
8. inventory کامل endpointها برای owner/tenant scope؛ به‌خصوص routeهای nullable `user_id` و admin bypass.
9. performance/cost model برای ۸۰٪ free، شامل ingestion، ML، backtest و export؛ عدد ۸۰٪ بدون usage data فرض است.
10. تصمیم رسمی درباره semantics بازارهای stock، crypto، gold، FX و IME در DE-03.
