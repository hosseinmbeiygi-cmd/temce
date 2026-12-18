# جزئیات یافته‌ها

## SEC-ECONOMIC-SUBSCRIPTIONS — P0 / High

### شواهد

- `apps/api/endpoints/economic_calendar.py:43` یک dict global به نام `_subscriptions` دارد.
- `:517-523` subscription را بدون دریافت identity ایجاد می‌کند.
- `:529-532` همه subscriptionهای enabled را برمی‌گرداند.
- `:538-544` هر ID موجود را حذف می‌کند.
- router در `apps/api/router.py:455-459` فقط `_require_user` دارد؛ authentication به‌تنهایی ownership نیست.

### اثر

هر کاربر authenticate‌شده می‌تواند contactهای email/Telegram و subscriptionهای کاربران دیگر را ببیند یا حذف کند. همچنین storage in-process است و برای multi-worker durable نیست.

### اصلاح حداقلی

جدول persistence با `tenant_id` و owner، dependency هویت، filter در list، owner-only delete، admin override با audit و تست دو کاربر.

## SEC-CHAT-IDENTITY — P0 / High

### شواهد

`ChatRequest.user_id` در `apps/api/endpoints/chat.py:28-30` از client می‌آید. handler در `:112-138` همان مقدار را به `ChatEngine.process` می‌دهد. feedback در `:177-194` به‌طور ثابت با `user_id="default"` ثبت می‌شود. ChatEngine از این ID برای personalizer/dialog/learning استفاده می‌کند.

### اثر و محدودیت ادعا

این یک شکست قطعی در invariant هویت است: authenticated caller می‌تواند identity ورودی engine را انتخاب کند. مسیر دقیق نشت response به storage/runtime engine وابسته است و در این ممیزی اجرا نشده؛ بنابراین impact نهایی نیازمند validation runtime است.

### اصلاح حداقلی

`get_current_user`/`current_user_id` را به handler تزریق کنید، body را از user_id پاک کنید یا آن را نادیده بگیرید، و history/feedback را در tenant scope ذخیره کنید.

## PRODUCT-NO-TENANT-BOUNDARY — P1 / High

جست‌وجوی source فعلی در مدل‌ها، serviceها، migrationها و routeها برای `tenant_id`، `organization_id` و `workspace_id` نتیجه‌ای نداشت. user-level `owner_id` و role وجود دارد، اما این معادل isolation سازمانی برای SaaS عمومی نیست. وجود exploit production از این absence به‌تنهایی اثبات نشده؛ با این حال تا طراحی tenant و تست isolation وجود نداشته باشد، public Go نیست.

## SEC-GOLDDESK-STATELESS-KEYS — P1 / High

`core/security/saas.py:196-251` توکن `gdesk_` را با HMAC، scope، tier، owner و عمر پیش‌فرض 365 روز می‌سازد. `verify_scoped_token` signature/expiry/scope را بررسی می‌کند اما registry یا revocation lookup ندارد. `token_id` فقط برای bucket محلی استفاده می‌شود (`:292-295`). در مقابل `src/gold_desk/api_token.py` سیستم دیگری با hash و revoke دارد. این دو مسیر باید ادغام شوند؛ leaked key در مسیر stateless تا expiry یا rotation معتبر می‌ماند.

## PRODUCT-QUOTA-NOT-ENFORCED — P1 / High

`core/security/saas.py:42-59` `daily_quota` را در tier catalog تعریف می‌کند؛ مسیر enforcement پیدا نشد. limiter موجود token bucket در حافظه process است. production API دو replica دارد، بنابراین quota و rate limit به‌صورت global و deterministic نیستند. برای مدل ۸۰٪ رایگان، هزینه باید با usage ledger atomic و per-tenant کنترل شود.

## SEC-REVOCATION-FAIL-OPEN — P1

`core/security/tokens.py:164-183` هنگام unavailable بودن Redis، `is_user_session_revoked` مقدار false می‌دهد. comment خود کد availability را بر strict revocation مقدم می‌کند و پنجره را تا access TTL محدود می‌داند. این می‌تواند policy آگاهانه باشد، اما برای public SaaS باید با threat model، incident runbook و تست outage تصویب شود؛ برای عملیات حساس fail-closed پیشنهاد می‌شود.

## OPS-QUEUE-FAILOVER — P1

در `apps/scheduler/app.py` اگر publish شکست بخورد، dispatch در همان process انجام می‌شود. comment کد صریحا bypass شدن dedup/retry/dead-letter را ثبت کرده است. اگر چند scheduler یا job حساس وجود داشته باشد، اثر runtime باید با fault injection اعتبارسنجی شود؛ fallback برای همه jobها مناسب نیست.

## DE-03 — market status patch

### نتیجه اعمال

`DE-03-market-status.patch` با `git apply --check --recount` قابل اعمال نبود: patch در `services/quant_signal_orchestrator.py:31` fail شد و warning مربوط به recount/line format داد. بنابراین patch در root فعال نیست.

### اختلاف معنایی

کد فعلی `services/signal_decision_engine.py:214` مقدار پیش‌فرض `market_open=True` دارد و gate در `:1011-1021` فقط false را reject می‌کند. این یعنی unknown می‌تواند release شود. برای scope فعلی TSE، `_market_open_for_decision()` مبتنی بر ساعت تهران درست است؛ شرط لازم این است که این gate فقط در policy بازار تهران فعال باشد. `jobs/market_hours.py:24-44` فعلا فقط ساعت و weekend را می‌سنجد و تعطیلات رسمی/تعطیلی معاملاتی را پوشش نمی‌دهد؛ همچنین `is_tehran_market_open()` در خطای timezone fail-open است، پس نباید بدون تغییر در تصمیم‌گیری سیگنال reuse شود. تعمیم همین helper به crypto، gold یا marketهای غیرتهرانی در آینده نادرست خواهد بود.

### candidate بهتر، هنوز تأییدنشده

در `de03_per_market_dev/` snapshotی وجود دارد که clock را per-market می‌کند، برای non-stock مقدار None می‌دهد و testهای stock/crypto و OPEN/CLOSED/UNKNOWN دارد. این snapshot untracked است و بخشی از branch اصلی محسوب نمی‌شود. برای TSE لازم نیست همین پیچیدگی فوراً وارد شود؛ قبل از هر apply باید policy تهران، timezone، weekend و semantics unknown تصویب و بعد patch متناسب با scope فعلی بازنویسی شود.

## DB-LEGACY-REFRESH-TOKEN — P2

`models/user.py:47` ستون `refresh_token` را کنار `UserSessionModel` در `:68-86` نگه داشته است. کد توضیح می‌دهد session جدید hash-based است، اما استفاده واقعی ستون legacy در این ممیزی exhaustively اثبات نشده؛ ابتدا usage را inventory و سپس migration حذف/مهاجرت انجام دهید.

## DOCS-DRIFT — P2

اسناد موجود بخشی از معماری را درست توصیف می‌کنند، اما اعداد و head migration عقب‌ترند. هر تصمیم release باید از `migrations/versions` و compose فعلی خوانده شود و بعد docs در یک PR مستقل به‌روزرسانی شوند.
