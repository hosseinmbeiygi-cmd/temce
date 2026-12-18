# ممیزی خواندنی TEMCE برای تبدیل به محصول

تاریخ ممیزی: ۱۴۰۵/۰۹/۱۱ برابر با 2026-12-02  
مرجع کد: `d19e4b10` (`main`)  
وضعیت checkout: بسیار ناپاک؛ ۱۴۹ فایل modified، ۵ فایل deleted و ۴۴۴۳ مسیر untracked در زمان ممیزی.

## حکم اجرایی

TEMCE از نظر breadth قابلیت، یک پلتفرم داده/تحلیل بازار با API، frontend، ingestion، worker، scheduler، بک‌تست و ML است؛ اما هنوز مرز tenant، catalog قابلیت، entitlement، billing و usage ledger ندارد. بنابراین برای SaaS عمومی یا فروش مستقل ماژول‌ها **No-Go** است.

برای استفاده خصوصی، مسیر کم‌ریسک این است: یک استقرار تک‌مالک با registration بسته، احراز هویت فعال، داده و سفارش‌های واقعی خارج از scope، و پس از رفع دو ایراد مرز مالکیت در تقویم اقتصادی و چت، به‌صورت محدود پذیرفتنی است. این حکم جایگزین تست runtime و بررسی secrets استقرار واقعی نیست.

پچ `DE-03-market-status.patch` در checkout فعلی اعمال نشده و `git apply --check --recount` روی آن fail شده است. با clarification فعلی، scope آن بازار تهران/TSE است؛ بنابراین استفاده از تقویم و timezone تهران برای همین market درست است، به شرطی که gate فقط برای TSE فعال باشد. اگر orchestrator بعداً بازارهای دیگر را نیز سرویس دهد، باید clock per-market شود. یک snapshot untracked با طراحی per-market وجود دارد، اما آن هم فقط candidate است و بدون تأیید نباید وارد branch اصلی شود.

## قواعد شواهد

### یافته مستند به کد

مسیر و خط مشخص دارد و از source فعلی قابل مشاهده است. این دسته برای نتیجه‌گیری‌های مربوط به معماری، کنترل دسترسی و absenceهای مهم استفاده شده است.

### فرض یا نیازمند اعتبارسنجی

به runtime، configuration واقعی، داده production، provider بیرونی یا اجرای تست وابسته است. این ممیزی target را اجرا نکرده و تست تازه‌ای را به‌عنوان proof ثبت نمی‌کند؛ خروجی‌های تاریخی repository نیز proof فعلی محسوب نمی‌شوند.

## ساختار و معماری فعلی

جزئیات کامل در [architecture.md](architecture.md) آمده است. خلاصه:

```text
providers / ingestion / brsapi / tabdeal
              │
              ▼
     PostgreSQL + TimescaleDB ── Redis
              │                    │
              ▼                    ▼
       FastAPI / API          scheduler → queue → workers
              │
              ▼
        Next.js frontend
              │
              ├─ services / domain / repositories / models
              ├─ backtesting
              └─ ml
```

دامنه‌ها در حال حاضر در یک monolith بزرگ و چند process پس‌زمینه کنار هم هستند. این برای private-first مناسب‌تر از شکستن زودهنگام به microservice است؛ اما باید مرزهای platform و domain از هم جدا شوند.

شمارش فایل‌های فعلی، با حذف نکردن snapshotها و artifactهای موجود:

| ناحیه | فایل | Python | TS/TSX |
|---|---:|---:|---:|
| `apps` | 188 | 186 | 0 |
| `services` | 297 | 294 | 0 |
| `core` | 165 | 163 | 0 |
| `domain` | 149 | 148 | 0 |
| `backtesting` | 305 | 303 | 0 |
| `ml` | 124 | 123 | 0 |
| `tests` | 771 | 758 | 0 |
| `frontend/src` | 532 | 0 | 519 |
| `migrations/versions` | 104 | 104 | 0 |

در ریشه چند مسیر هم‌پوشان و snapshot وجود دارد، از جمله `de03_per_market_*`، `AUDIT_REPORTS`، `audit`، `analysis_outputs*` و data/cacheهای متعدد. تا پیش از محصول‌سازی باید source of truth و فهرست artefactهای release مشخص شود.

## تست، کیفیت و وابستگی

- backend: ۷۵۸ فایل تست Python؛ تقریبا ۵۶۷ در `tests/unit`، ۲۰ integration، ۱۱ e2e، ۵۱ GoldDesk، ۹ performance و چند legacy/fixture.
- frontend: ۸۷ تست در `frontend/src/__tests__`.
- CI برای lint، mypy، import-linter، unit، GoldDesk، Celery، `needs_db`، migration round-trip و build imageها مسیر جدا دارد.
- `pyproject.toml` به‌طور پیش‌فرض `needs_db` را skip می‌کند؛ CI job جداگانه آن‌ها را با PostgreSQL/Redis اجرا می‌کند.
- خروجی‌های تاریخی repository شامل `pytest_output.txt` با ۱۵ تست موفق و `ruff-report.txt` با ۱۶۱۶ خطا است؛ هیچ‌کدام در این ممیزی دوباره اجرا نشده‌اند.
- Python runtime در imageها 3.11 است؛ frontend با Next 16 و React 19 کار می‌کند؛ compose توسعه TimescaleDB سری pg15 و compose production image `2.16-pg15` دارد، در حالی‌که CI از pg16 استفاده می‌کند. این اختلاف باید قبل از Go با matrix واقعی آزمایش شود.
- `requirements.lock` نسخه‌ها را pin می‌کند اما hash ندارد و imageها با `--no-deps` نصب می‌شوند. این برای supply-chain و reproducibility کامل کافی نیست.

## یافته‌های اولویت‌دار

| شناسه | اولویت | وضعیت | یافته |
|---|---|---|---|
| `SEC-ECONOMIC-SUBSCRIPTIONS` | P0 / High | confirmed | subscriptionهای تقویم اقتصادی global in-process هستند؛ list تمام رکوردها را می‌دهد و delete فقط با ID مالکیت را بررسی نمی‌کند. `apps/api/endpoints/economic_calendar.py:43,517-544` و mount صرفا authentication در `apps/api/router.py:455-459`. |
| `SEC-CHAT-IDENTITY` | P0 / High | confirmed source flaw; impact needs validation | `ChatRequest.user_id` از client می‌آید و همان مقدار به engine داده می‌شود؛ feedback هم hard-code روی `default` است. `apps/api/endpoints/chat.py:28-30,112-138,177-194`. |
| `PRODUCT-NO-TENANT-BOUNDARY` | P1 / High | confirmed absence; public impact needs validation | در source فعلی `tenant_id`، organization/workspace و membership tenant دیده نشد؛ user-level owner filter جای tenant isolation را نگرفته است. |
| `SEC-GOLDDESK-STATELESS-KEYS` | P1 / High | confirmed | `core/security/saas.py` کلید signed با عمر پیش‌فرض ۳۶۵ روز می‌سازد و verify آن registry/revocation ندارد؛ سیستم دیگری در `src/gold_desk/api_token.py` revoke دارد و دو semantics موازی ایجاد شده است. |
| `PRODUCT-QUOTA-NOT-ENFORCED` | P1 / High | confirmed | `daily_quota` در tierها تعریف شده اما مسیر enforcement پیدا نشد؛ limiter نیز in-process است و در production با دو replica global نیست. |
| `SEC-REVOCATION-FAIL-OPEN` | P1 | confirmed behavior; policy decision needed | بررسی session revocation هنگام transport failure به false برمی‌گردد؛ کد صریحا availability را بر strict revocation ترجیح می‌دهد. `core/security/tokens.py:164-183`. |
| `OPS-QUEUE-FAILOVER` | P1 | confirmed behavior; runtime impact needs validation | scheduler در failure publish به in-process dispatch برمی‌گردد و guarantees مربوط به dedup/retry/dead-letter را bypass می‌کند. `apps/scheduler/app.py` و `jobs/queue_consumer.py`. |
| `DB-LEGACY-REFRESH-TOKEN` | P2 | confirmed residue; use needs validation | ستون legacy `users.refresh_token` کنار hash-based `user_sessions` باقی است. `models/user.py:47,68-86`. |
| `DOCS-DRIFT` | P2 | confirmed | `docs/ARCHITECTURE.md` head migration را 0124 و 95 revision اعلام می‌کند، در حالی‌که checkout فعلی تا 0133 و 104 version file دارد. |

جزئیات، impact و کوچک‌ترین fix پیشنهادی در [FINDINGS-DETAIL.md](FINDINGS-DETAIL.md) است.

## مدل پیشنهادی Entitlements

برای «۸۰٪ رایگان» باید قابلیت‌ها بر اساس value و هزینه تقسیم شوند، نه ۸۰٪ تعداد فایل‌ها. پیشنهاد اولیه:

| حوزه | رایگان پایه | add-on / paid |
|---|---|---|
| داده | quote روزانه، history محدود، market overview | realtime، history کامل، provider premium |
| تحلیل | indicator و screener پایه | screener پیشرفته، explanation، reports/export |
| سیگنال | signal عمومی با تأخیر و quota کم | signal پیشرفته، alert سفارشی، API access |
| بک‌تست | dataset کوچک و محدودیت اجرا | dataset بزرگ، walk-forward، batch و export |
| ML | inference مدل‌های آماده با quota | train، مدل خصوصی، explainability |
| workflow | watchlist و alert محدود | automation، تیم و integration |

کلیدهای capability نمونه: `market.read.basic`، `market.read.realtime`، `signals.generate.stock`، `signals.explain`، `backtest.basic`، `backtest.pro`، `ml.predict`، `ml.train`، `alerts.basic`، `alerts.custom`، `reports.export` و `api.access`.

مدل داده حداقل:

```text
tenants
tenant_memberships(user_id, tenant_id, role)
plans / plan_entitlements
subscriptions / subscription_items / billing_customers / invoices
entitlement_grants(tenant_id, capability, source, starts_at, ends_at)
usage_counters(tenant_id, capability, period, consumed, limit)
api_keys(tenant_id, hash, scopes, revoked_at)
entitlement_audit(tenant_id, actor, decision, capability, reason)
```

قانون تصمیم: `free plan ∪ active paid add-ons ∪ explicit admin grant`، با deny صریح و expiry. تصمیم باید در service boundary هم enforce شود، نه فقط در route. quota باید atomic و Redis/DB-backed باشد؛ token bucket محلی به‌تنهایی برای دو replica کافی نیست.

## Billing

Billing را به provider adapter، event ledger و entitlement projection تقسیم کنید. webhook باید idempotency key، signature verification، replay protection، audit و reconciliation داشته باشد. اطلاعات کارت در TEMCE نگهداری نشود. trial، grace، failed payment، cancellation و downgrade باید به event تبدیل شوند و subscription status را مستقیم از یک endpoint تغییر ندهند. فروش مستقل هر ماژول با `subscription_items` و plan entitlement انجام شود؛ کد domain نباید مستقیما به provider پرداخت وابسته باشد.

## امنیت و داده

1. ابتدا مالکیت را اصلاح کنید: subscription تقویم اقتصادی را با `user_id/tenant_id` در DB ذخیره و list/delete را owner-scoped کنید؛ `user_id` ورودی chat را حذف یا نادیده بگیرید و هویت را از token بگیرید.
2. tenant context را به مدل‌ها، repositoryها، serviceها و job context اضافه کنید؛ admin bypass باید صریح و audit شود.
3. دو سیستم API key را یکی کنید؛ کلیدها hash، scope، owner، plan، last-used، created/revoked و audit داشته باشند.
4. سیاست Redis outage را انتخاب کنید: برای auth/revocation و عملیات پرریسک fail-closed یا access TTL بسیار کوتاه با runbook مشخص.
5. PII تقویم، phone، Telegram/Bale و feedback را طبقه‌بندی، retention و حذف‌پذیر کنید؛ audit log بدون secret و بدون متن حساس خام.
6. production validation باید secret واقعی، cookie امن، CORS محدود، registration بسته، job token، backup/restore و readiness را اثبات کند؛ `.env.example` فقط template است.

## برنامه مرحله‌ای فایل‌به‌فایل

### P0 — قبل از هر public exposure

1. `apps/api/endpoints/economic_calendar.py`: persistence، `tenant_id/user_id`، owner filter، owner-only delete؛ تست‌های دو کاربر و admin.
2. `apps/api/endpoints/chat.py` و `services/chat/chat_engine.py`: حذف client-controlled identity؛ گرفتن `sub` از dependency؛ جداسازی feedback با owner؛ تست عدم دسترسی به history کاربر دیگر.
3. `apps/api/dependencies.py` و `apps/api/router.py`: helper استاندارد `require_owner`/`require_tenant`؛ inventory تمام endpointهای read/write؛ ممنوعیت bypass ضمنی.
4. `models/`، `repositories/` و `migrations/versions/`: اضافه‌کردن tenant/membership به‌صورت migration برگشت‌پذیر؛ backfill تک‌مالک فقط با تصمیم صریح.
5. `services/signal_decision_engine.py`، `services/quant_signal_orchestrator.py`، `jobs/market_hours.py`: DE-03 را برای TSE/تهران policy-aware اعمال کنید؛ `market_open=None` باید unknown باشد و gate لازم fail-closed کند. تقویم باید تعطیلات رسمی/تعطیلی‌های معاملاتی را هم پوشش دهد؛ helper فعلی فقط ساعت و weekend را می‌داند و برای ingestion fail-open است. per-market clock فقط زمانی لازم است که scope به بازارهای دیگر گسترش یابد.
6. `tests/unit/api/`، `tests/unit/services/` و `tests/integration/`: negative ownership tests، OPEN/CLOSED/UNKNOWN برای stock و non-stock، Redis outage policy.
7. `docker-compose*.yml`، `Dockerfile*` و `.github/workflows/ci.yml`: یکسان‌سازی Postgres/Timescale، اجرای migration round-trip، health/readiness و build با ref immutable.

### P1 — private product و beta محدود

1. `models/`/`migrations/`: Plan، Entitlement، Subscription، UsageCounter، ApiKey، AuditEvent.
2. `services/platform/entitlements.py`: decision engine، deny/expiry، cache invalidation و reason code.
3. `apps/api/dependencies.py`/router و service boundaryها: enforcement capability و quota.
4. `core/security/saas.py` و `src/gold_desk/api_token.py`: ادغام registry، revocation و usage در یک implementation.
5. `integrations/cache`/Redis: global atomic counters، idempotency keys و محدودیت per-tenant/per-capability.
6. `frontend/src/lib/auth-context.tsx` و pageها: UI را بر اساس entitlement واقعی hide/disable کنید؛ frontend هرگز مرجع مجوز نباشد.
7. `apps/scheduler`/`jobs`: failure mode queue را به policy تبدیل کنید؛ در production برای jobهای حساس fallback silent نداشته باشید.
8. `docker-compose.production.yml`، `deploy/` و backup scripts: secret rotation، TLS، backup restore drill، log/metric/trace و alerting.

### P2 — commercial scale

1. billing provider adapter، webhook inbox، invoice reconciliation و add-on catalog.
2. team seats، organization roles، developer API keys، export و marketplace.
3. load test و cost attribution؛ سپس فقط workerهای پرهزینه یا providerهای مستقل را جدا کنید.
4. حذف snapshot/legacy/duplicate code و اصلاح docs بعد از تعیین source of truth.

## Go / No-Go

### No-Go عمومی تا وقتی همه این‌ها برقرار نشده

- هیچ P0 باز نباشد و negative test برای هر resource حساس وجود داشته باشد.
- tenant isolation در DB، repository و service و تست cross-tenant برقرار باشد.
- entitlement و quota در backend enforce و در دو replica deterministic باشد.
- API key revoke و access-token outage policy تست شده باشد.
- DE-03 برای هر market با OPEN/CLOSED/UNKNOWN و timezone/weekend پوشش داشته باشد.
- CI کامل، migration upgrade/downgrade، backup/restore و container readiness سبز باشند.
- data freshness، provider failure، PII retention و incident runbook تعریف شده باشد.

### Go محدود برای private

فقط برای یک مالک کنترل‌شده: `REGISTRATION_OPEN=false`، auth فعال، secretهای production، PostgreSQL/Redis سالم، paper-trading به‌جای سفارش واقعی، بدون ادعای public signal، backup restore موفق و دسترسی محدود به operator. این Go به معنی readiness برای SaaS نیست.

## نخستین کارهای اجرایی پس از تأیید

1. یک branch تمیز از ref موردنظر بسازید و این checkout dirty را baseline غیرقابل‌انتشار علامت‌گذاری کنید.
2. قبل از هر feature، تست‌های failing برای دو P0 مالکیت و DE-03 بنویسید.
3. یک migration design کوتاه برای tenant/membership و catalog capability تصویب کنید.
4. پس از تصویب، P0 را در سه PR جدا انجام دهید: ownership، DE-03، deployment/test gates.
5. فقط بعد از سبزشدن gates، entitlement tables و private plan را بسازید؛ billing عمومی مرحله بعد است.

این ممیزی هیچ مدل، کد محصول یا پچ DE-03 را تغییر نداده است؛ فقط فایل‌های گزارش این پوشه به workspace افزوده شده‌اند.
