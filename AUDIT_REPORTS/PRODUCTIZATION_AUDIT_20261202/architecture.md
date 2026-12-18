# معماری و موجودی فنی

## ورودی ممیزی

- ref: `d19e4b10`
- branch: `main`
- checkout: dirty؛ گزارش برای working tree فعلی است، نه فقط commit.
- روش: source-first، static/read-only؛ اجرای target و تست تازه انجام نشد.

## مرزهای کد

| مسیر | مسئولیت واقعی مشاهده‌شده |
|---|---|
| `apps/api/` | FastAPI app، middleware، router و endpointها |
| `apps/worker/` | Redis queue consumer و worker lifecycle |
| `apps/scheduler/` | APScheduler و publish jobها |
| `apps/ingestion_worker/`, `ingestion/` | دریافت، parse و ذخیره داده |
| `apps/admin/` | surface مدیریتی جدا |
| `services/` | business services، chat، signal، portfolio، alerts و تحلیل |
| `domain/` | value object و منطق دامنه، از جمله options/instruments |
| `repositories/`, `models/`, `schemas/` | persistence و API contracts |
| `backtesting/` | engine، metrics، strategy، replay و portfolio |
| `ml/` | feature، registry، training/inference و model wrappers |
| `brsapi/`, `providers/`, `tabdeal/` | adapter و منابع بیرونی |
| `core/` | config، DB، cache، security، middleware و observability |
| `jobs/`, `orchestration/` | job definitions، dispatch و queue |
| `frontend/src/` | Next App Router، auth context، pages، stores و tests |
| `migrations/versions/` | ۱۰۴ migration file؛ head فعلی تا `0133` |

## Runtime topology

Compose توسعه سرویس‌های API، frontend، ingestion، worker، currency، Redis و TimescaleDB را دارد. production stack علاوه بر آن admin، scheduler و nginx را اضافه می‌کند؛ API دو replica و worker دو replica دارد. Scheduler job را به Redis queue می‌فرستد و worker از Redis Streams آن را claim، heartbeat، retry و dead-letter می‌کند.

نکته عملی: `apps/scheduler/app.py` در failure publish، job را in-process اجرا می‌کند. این fallback از نظر availability مفید است اما در failure مستمر Redis تضمین‌های dedup/retry/dead-letter را کنار می‌گذارد و برای کارهای حساس باید policy صریح داشته باشد.

## Persistence و هویت

`core/database.py` async SQLAlchemy با PostgreSQL/TimescaleDB است و auto-create در production/staging ممنوع شده. `models/user.py` کاربر، role، MFA و session hash را دارد. `UserSessionModel.user_id` در model فعلی ForeignKey ندارد. در source فعلی مدل tenant/organization/workspace پیدا نشد؛ مالکیت عمدتا user-level و گاهی nullable/legacy است.

## Frontend auth

`frontend/src/lib/auth-context.tsx` access token را در memory نگه می‌دارد و refresh token را httpOnly cookie فرض می‌کند؛ CSRF helper و MFA flow دارد. این الگو برای browser session مناسب است، ولی feature gating باید از entitlement backend بیاید و role در UI مرجع امنیت نباشد.

## وابستگی‌های مهم

- backend: FastAPI، Pydantic Settings، SQLAlchemy/Alembic، asyncpg، Redis، APScheduler، Celery، httpx، pandas/numpy، OpenTelemetry، Sentry.
- بازار ایران: `finpy-tse`، `tsetmc`، `tehran-stocks`، `tse-utils` و providerهای داخلی.
- frontend: Next 16.4.6، React 19.2.4، React Query، lightweight-charts، Recharts، Vitest، TypeScript، Tailwind.
- ML heavy dependencies در dev manifest هستند و همه imageها لزوما یک profile یکسان ندارند؛ build/runtime matrix باید اثبات شود.

## نقاطی که source of truth نیستند

`docs/ARCHITECTURE.md` اعداد قدیمی دارد: head migration را 0124 و revisionها را 95 می‌گوید، در حالی‌که source فعلی 0133 و 104 migration file دارد. snapshotهای `de03_per_market_*` و گزارش‌های متعدد نیز branch اصلی نیستند و باید هنگام تصمیم‌گیری از کد فعال جدا شوند.
