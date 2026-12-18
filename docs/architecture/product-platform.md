# Product Platform Architecture

این لایه مرز مشترک بین API، domain و monetization را مشخص می‌کند؛ domain نباید مستقیماً به Stripe، Redis یا request body وابسته باشد.

```text
JWT + membership lookup
          │
          ▼
TenantContext ──► EntitlementService ──► capability decision
          │                         │
          │                         └─► plan/add-on/admin/deny
          ▼
Domain service ──► UsageStore ──► atomic quota + idempotency
```

## Layout

- `product_platform/tenancy`: هویت معتبر tenant/subject و roleهای trusted.
- `product_platform/entitlements`: capability keys، plan catalog، grantهای زمان‌دار و decision engine.
- `product_platform/usage`: قرارداد quota، adapter محلی و `RedisUsageStore` اتمیک با idempotency.
- `models/` و `migrations/`: persistence جداول tenant، membership، plan، subscription، grant و usage ledger.
- `apps/api/dependencies.py`: ساخت `TenantContext` از JWT و membership؛ هرگز از JSON درخواست.

## قوانین معماری

1. `tenant_id` از مرز auth وارد می‌شود و در service/repository حفظ می‌شود.
2. capability کلید پایدار محصول است؛ route یا نام UI نیست.
3. deny فعال از plan و grant allow قوی‌تر است.
4. free plan مجموعه‌ای از capabilityهای پایه است؛ paid add-on با grant مستقل اضافه می‌شود.
5. usage قبل از اجرای عملیات پرهزینه و با operation id مصرف می‌شود.
6. billing فقط یک producer برای entitlement state است؛ domain به provider پرداخت import نمی‌کند.
7. adapter production quota فقط Redis اتمیک را قبول می‌کند؛ قطع Redis به 503 تبدیل می‌شود و quota دور زده نمی‌شود.

## وضعیت اتصال به TEMCE

### انجام‌شده

1. package و تست‌های foundation اضافه شد.
2. مدل‌ها و migration `0134` برای tenant/membership، plan، subscription، grant، usage، API key، billing event و economic-calendar subscription اضافه شد.
3. access tokenهای `UserService` اکنون `tenant_id` دارند و dependency `get_tenant_context` membership فعال را بررسی می‌کند.
4. subscription تقویم اقتصادی از in-memory به persistence tenant/user-scoped منتقل شد.
5. Chat دیگر `user_id` ارسالی client را قبول نمی‌کند و feedback با subject معتبر ثبت می‌شود.
6. routeهای subscription تقویم با capability `alerts.basic` محافظت می‌شوند.

### باقی‌مانده قبل از beta عمومی

1. routeهای پرهزینه باید با `Depends(require_quota(...))` به quota متصل شوند؛ primitive اتمیک، snapshot محدودیت و idempotency آماده است.
2. همه resourceهای قدیمی باید به `TenantContext` منتقل شوند؛ فعلاً integration روی auth، Chat و economic calendar است.
3. billing provider، webhook inbox/reconciliation و subscription projection باید جداگانه اضافه شوند.
