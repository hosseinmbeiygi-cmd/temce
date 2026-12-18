"""In-platform + Telegram + Bale (bale.ai) notifications for the alert engine.

Delivery states are kept honest: a row existing means it is *stored* in the platform;
``telegram_state``/``bale_state == "accepted"`` means the provider accepted it — neither
is proof the user saw it. Only ``acknowledged_at`` records that. Audio is played by the
browser from the stored notification and can never be guaranteed (autoplay policy,
background tabs, closed tabs), so nothing here reports "sound delivered".

Guarantees:
* dedup — ``(user_id, dedupe_key)`` is unique; a repeated event is dropped at insert;
* an opportunity that outlived its validity is never sent as active (``suppressed_stale``);
* quiet hours hold Telegram and Bale back, except critical alerts when the user
  approved that;
* bounded retries; failures stay visible in the notification history;
* Telegram and Bale each go only to the chat linked to that user's own account;
  balances and sizes are excluded unless the user opted in.
* Telegram and Bale are independent channels: one failing (or not configured)
  never blocks or suppresses the other.
"""

from __future__ import annotations

import html
import re
import time
from datetime import datetime, timedelta
from typing import Any, Literal

from core.database import JSONB, AsyncSession, Integer, and_, case, cast, func, or_, pg_insert, select, text, update
from core.ids import new_id
from core.logging import get_logger
from integrations.notifications.bot_api_response import REJECTED, RETRYABLE, bot_api_error_code
from models.alert_engine import AlertEngineSettingsModel, AlertNotificationModel
from services.alert_engine.settings import EngineSettings, NotificationPrefs

logger = get_logger(__name__)

SEVERITIES = ("informational", "opportunity", "material_change", "risk_warning", "critical")
RETRY_DELAY = timedelta(minutes=5)
CLAIM_EXPIRY = timedelta(minutes=15)
SEVERITY_LABELS = {"informational": "اطلاع", "opportunity": "فرصت مشروط", "material_change": "تغییر مهم تحلیلی",
                   "risk_warning": "هشدار ریسک", "critical": "ریسک بحرانی / قطع داده"}
_TOKEN_RE = re.compile(r"(?:bot)?\d+(?::|%3A)[A-Za-z0-9_-]+", re.IGNORECASE)


def redact(message: str, token: str = "") -> str:
    """Strip either raw or URL-encoded credentials before persistence."""
    safe = message or ""
    if token:
        safe = safe.replace(token, "<redacted>")
        safe = re.sub(re.escape(token.replace(":", "%3A")), "<redacted>", safe, flags=re.IGNORECASE)
    return _TOKEN_RE.sub("bot<redacted>", safe)[:500]


def in_quiet_hours(prefs: NotificationPrefs, now: datetime) -> bool:
    if not prefs.quiet_start or not prefs.quiet_end:
        return False
    import pytz

    local = now.astimezone(pytz.timezone("Asia/Tehran"))
    minute = local.hour * 60 + local.minute

    def to_min(hhmm: str) -> int:
        hh, mm = hhmm.split(":")
        return int(hh) * 60 + int(mm)

    start, end = to_min(prefs.quiet_start), to_min(prefs.quiet_end)
    return start <= minute < end if start <= end else (minute >= start or minute < end)


def channel_attempt_ceiling(batch_max_attempts: int, prefs_attempts: int) -> int:
    """Selection ceiling for one channel's delivery loop (audit F9, 2026-11-28).

    The batch bound never opens past the user's own budget, and a zero/absent
    budget still allows a first attempt.
    """
    return min(batch_max_attempts, max(prefs_attempts, 1))


def _settings_query(user_id: Any, tenant_id: Any):
    return (
        select(AlertEngineSettingsModel.settings)
        .where(AlertEngineSettingsModel.user_id == user_id,
               AlertEngineSettingsModel.tenant_id.is_not_distinct_from(tenant_id))
        .order_by(AlertEngineSettingsModel.version.desc(), AlertEngineSettingsModel.id.desc())
        .limit(1)
    )


async def load_delivery_preferences(
    session: AsyncSession, user_id: str, tenant_id: str | None,
) -> NotificationPrefs:
    """Load this owner's exact-scope preferences; malformed data cannot opt in."""
    import json

    raw = (await session.execute(_settings_query(user_id, tenant_id))).scalar_one_or_none()
    try:
        return EngineSettings.from_dict(json.loads(raw)).notifications if raw else NotificationPrefs()
    except (TypeError, ValueError, AttributeError):
        return NotificationPrefs()


def _attempts_or_default(value: Any, default: int) -> int:
    return value if type(value) is int and -999_999_999 <= value <= 999_999_999 else default


def attempt_ceiling_filter(user_id_column: Any, field: str, default_attempts: int, batch_max_attempts: int) -> Any:
    """SQL twin of :func:`channel_attempt_ceiling`, applied to the batch *selection*.

    The per-channel budget lives in the user's saved notification preferences; the
    latest ``alert_engine_settings`` version is read here (correlated sub-select) so the
    ceiling can be compared **before** ``LIMIT``. Rows whose every channel is already
    past its ceiling can never be sent, so letting them take a slot starves the fresh
    notifications queued behind them (audit P0, 2026-12-01). The floor of 1 and the
    default come from Python, so this and the send loop cannot drift apart.
    """
    stored = (_settings_query(user_id_column, AlertNotificationModel.tenant_id)
              .correlate(AlertNotificationModel).scalar_subquery())
    doc = cast(stored, JSONB)
    raw = func.jsonb_extract_path(doc, "notifications", field)
    value_text = func.jsonb_extract_path_text(doc, "notifications", field)
    value = case(
        (and_(func.jsonb_typeof(raw) == "number", value_text.op("~")(r"^-?[0-9]{1,9}$")),
         cast(value_text, Integer)),
        else_=default_attempts,
    )
    return func.least(batch_max_attempts, func.greatest(value, 1))


def initial_telegram_state(prefs: NotificationPrefs, severity: str, now: datetime) -> str:
    if not prefs.telegram_enabled:
        return "not_requested"
    if in_quiet_hours(prefs, now) and not (severity == "critical" and prefs.critical_during_quiet):
        return "suppressed_quiet"
    return "queued"


def initial_bale_state(prefs: NotificationPrefs, severity: str, now: datetime) -> str:
    """Bale mirrors Telegram's gating with its own independent toggle."""
    if not prefs.bale_enabled:
        return "not_requested"
    if in_quiet_hours(prefs, now) and not (severity == "critical" and prefs.critical_during_quiet):
        return "suppressed_quiet"
    return "queued"


async def notify(session: AsyncSession, *, user_id: str, severity: str, event_type: str, title: str,
                 body: str, dedupe_key: str, prefs: NotificationPrefs, now: datetime,
                 monitor_id: str | None = None, analysis_id: str | None = None, symbol: str | None = None,
                 valid_until: datetime | None = None, revises_id: str | None = None,
                 tenant_id: str | None = None) -> str | None:
    """Store one notification. Returns its id, or ``None`` when it was a duplicate."""
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity {severity}")
    stmt = (
        pg_insert(AlertNotificationModel)
        .values(id=new_id("ntf"), user_id=user_id, tenant_id=tenant_id, monitor_id=monitor_id, analysis_id=analysis_id, symbol=symbol,
                severity=severity, event_type=event_type, title=title[:300], body=body, dedupe_key=dedupe_key[:200],
                revises_id=revises_id, created_at=now, valid_until=valid_until,
                telegram_state=initial_telegram_state(prefs, severity, now),
                bale_state=initial_bale_state(prefs, severity, now))
        .on_conflict_do_nothing(constraint="uq_alert_notifications_dedupe")
        .returning(AlertNotificationModel.id)
    )
    new_id_value = (await session.execute(stmt)).scalar_one_or_none()
    if new_id_value is None:
        # Audit F10: a dropped duplicate is observable, not silent.
        try:
            from core.metrics import inc_alert_duplicate

            inc_alert_duplicate(event_type)
        except Exception:  # noqa: BLE001 — metrics never break notification
            pass
    return new_id_value


def telegram_text(n: AlertNotificationModel, report_url: str = "") -> str:
    """Instrument, event, time, validity, conclusion + reason (title/body), report link."""
    lines = [
        f"<b>{html.escape(SEVERITY_LABELS.get(n.severity, n.severity))}</b> — {html.escape(n.symbol or '')}",
        html.escape(n.title),
    ]
    if n.body:
        lines.append(html.escape(n.body))
    lines.append(f"زمان: {n.created_at.strftime('%Y-%m-%d %H:%M UTC')}")
    if n.valid_until:
        lines.append(f"اعتبار تا: {n.valid_until.strftime('%Y-%m-%d %H:%M UTC')}")
    if report_url:
        lines.append(f"گزارش کامل: {html.escape(report_url)}")
    lines.append("این پیام توصیهٔ پشتیبان تصمیم است، نه دستور معامله.")
    return "\n".join(lines)


def bale_text(n: AlertNotificationModel, report_url: str = "") -> str:
    """Bale has no ``parse_mode`` — formatting is Markdown only (``*bold*``).

    Plain text, never HTML: entity escapes would show literally in Bale.
    """
    lines = [
        f"*{SEVERITY_LABELS.get(n.severity, n.severity)} — {n.symbol or ''}*",
        f"*{n.title}*",
    ]
    if n.body:
        lines.append(n.body)
    lines.append(f"زمان: {n.created_at.strftime('%Y-%m-%d %H:%M UTC')}")
    if n.valid_until:
        lines.append(f"اعتبار تا: {n.valid_until.strftime('%Y-%m-%d %H:%M UTC')}")
    if report_url:
        lines.append(f"گزارش کامل: {report_url}")
    lines.append("این پیام توصیهٔ پشتیبان تصمیم است، نه دستور معامله.")
    return "\n".join(lines)


async def _chat_id_for(session: AsyncSession, user_id: str) -> str | None:
    # A savepoint protects the rest of the batch if a provider's link column
    # cannot be read. Let the caller distinguish that from an unlinked chat.
    async with session.begin_nested():
        row = (await session.execute(text("SELECT telegram_chat_id FROM users WHERE id = :u"), {"u": user_id})).first()
    return str(row[0]) if row and row[0] else None


async def _bale_chat_id_for(session: AsyncSession, user_id: str) -> str | None:
    async with session.begin_nested():
        row = (await session.execute(text("SELECT bale_chat_id FROM users WHERE id = :u"), {"u": user_id})).first()
    return str(row[0]) if row and row[0] else None


def _retry_ready(state: str, attempted_at: datetime | None, now: datetime) -> bool:
    return state == "queued" or (
        state == "failed" and (attempted_at is None or attempted_at <= now - RETRY_DELAY)
    )


def _dispatch_state(error_code: str | None) -> str:
    if error_code == RETRYABLE:
        return "failed"
    if error_code == REJECTED:
        return "rejected"
    return "uncertain"


async def deliver_pending(session: AsyncSession, *, now: datetime, max_attempts: int = 3,
                          user_id: str | None = None, sender_factory: Any = None,
                          bale_sender_factory: Any = None, limit: int = 50,
                          tenant_id: str | None = None, notification_id: str | None = None,
                          channel: Literal["telegram", "bale"] | None = None,
                          _durable_claim: bool = False) -> dict[str, int]:
    """Send queued Telegram/Bale messages; bounded retries; stale opportunities are not sent.

    ``max_attempts`` is the *selection ceiling* (how stale a retry may be when this batch
    picks rows); each row's own user still governs via their saved
    ``notifications.telegram_max_attempts`` — rows at or beyond their budget stay
    ``failed`` instead of being retried forever. A row whose every channel is already
    past its own ceiling is not selected at all, so it cannot fill the batch and starve
    newer notifications (audit P0, 2026-12-01). Telegram and Bale are delivered
    independently: one channel being disabled, unconfigured or failed never
    touches the other. A connection test must provide an exact notification id,
    channel and owner. Global draining ignores connection-test events. Rejected
    or uncertain sends are not retried; a known retryable failure is cooled
    down per channel. The scheduled wrapper commits a claim before outbound
    I/O; after a crash it can quarantine, but cannot prove provider delivery.
    """
    from core.config import settings

    started = time.monotonic()
    targeted_test = channel is not None or notification_id is not None
    if targeted_test and (channel not in ("telegram", "bale") or not notification_id or not user_id):
        raise ValueError("connection test must specify channel, notification id and owner")

    if _durable_claim:
        if targeted_test or user_id is not None or tenant_id is not None:
            raise ValueError("durable claim is reserved for the global scheduled drain")
        limit = 1

    defaults = NotificationPrefs()
    pending = ("queued", "failed")
    channels = (channel,) if channel is not None else ("telegram", "bale")
    if targeted_test:
        # The authenticated action is consent to this one channel/test, not to
        # any queued alerts. Do not look up or change routine channel preferences.
        max_attempts, limit = min(max_attempts, 1), 1
        state = getattr(AlertNotificationModel, f"{channel}_state")
        attempts = getattr(AlertNotificationModel, f"{channel}_attempts")
        stmt = select(AlertNotificationModel).where(
            AlertNotificationModel.id == notification_id,
            AlertNotificationModel.event_type == f"{channel}_test",
            state.in_(pending), attempts < max_attempts,
        )
    else:
        stmt = select(AlertNotificationModel).where(
            AlertNotificationModel.event_type.not_in(("telegram_test", "bale_test")),
            or_(*(and_(
                or_(
                    getattr(AlertNotificationModel, f"{key}_state") == "queued",
                    and_(
                        getattr(AlertNotificationModel, f"{key}_state") == "failed",
                        or_(
                            getattr(AlertNotificationModel, f"{key}_at").is_(None),
                            getattr(AlertNotificationModel, f"{key}_at") <= now - RETRY_DELAY,
                        ),
                    ),
                ),
                getattr(AlertNotificationModel, f"{key}_attempts")
                < attempt_ceiling_filter(AlertNotificationModel.user_id, f"{key}_max_attempts",
                                         getattr(defaults, f"{key}_max_attempts"), max_attempts),
            ) for key in channels)),
        )
    if user_id is not None:
        stmt = stmt.where(AlertNotificationModel.user_id == user_id)
    if targeted_test or tenant_id is not None:
        stmt = stmt.where(AlertNotificationModel.tenant_id.is_not_distinct_from(tenant_id))
    stmt = (stmt.order_by(AlertNotificationModel.created_at, AlertNotificationModel.id)
            .limit(limit).with_for_update(skip_locked=True))
    stats = {"accepted": 0, "failed": 0, "suppressed_stale": 0, "not_configured": 0,
             "bale_accepted": 0, "bale_failed": 0, "bale_not_configured": 0,
             "telegram_suppressed_stale": 0, "bale_suppressed_stale": 0,
             "telegram_suppressed_quiet": 0, "bale_suppressed_quiet": 0,
             "telegram_disabled": 0, "bale_disabled": 0,
             "telegram_rejected": 0, "bale_rejected": 0,
             "telegram_uncertain": 0, "bale_uncertain": 0,
             "claim_conflict": 0, "rows_considered": 0}
    token = getattr(settings, "telegram_bot_token", "")
    bale_token = getattr(settings, "bale_bot_token", "")
    base_url = getattr(settings, "frontend_base_url", "") or ""
    prefs_cache: dict[tuple[str, str | None], NotificationPrefs] = {}

    async def prefs_for(uid: str, row_tenant_id: str | None) -> NotificationPrefs:
        key = (uid, row_tenant_id)
        if key not in prefs_cache:
            prefs_cache[key] = await load_delivery_preferences(session, uid, row_tenant_id)
        return prefs_cache[key]

    def suppress(notification: AlertNotificationModel, channel: str, state: str, reason: str) -> None:
        if getattr(notification, f"{channel}_state") in pending:
            setattr(notification, f"{channel}_state", state)
            setattr(notification, f"{channel}_error", reason)
            outcome = "disabled" if state == "not_requested" else state
            stats[f"{channel}_{outcome}"] += 1

    def expiry_for(n: AlertNotificationModel) -> datetime | None:
        expiring = n.severity == "opportunity" or getattr(n, "event_type", None) == "threshold_trigger"
        return n.valid_until if expiring else None

    def is_expired(deadline: datetime | None) -> bool:
        return deadline is not None and now + timedelta(seconds=time.monotonic() - started) >= deadline

    def suppress_if_expired(n: AlertNotificationModel) -> bool:
        if not is_expired(expiry_for(n)):
            return False
        for key in channels:
            suppress(n, key, "suppressed_stale", "validity expired before delivery")
        stats["suppressed_stale"] += 1
        return True

    rows = (await session.execute(stmt)).scalars().all()
    stats["rows_considered"] = len(rows)
    for n in rows:
        if suppress_if_expired(n):
            continue

        prefs = (NotificationPrefs(telegram_enabled=channel == "telegram", bale_enabled=channel == "bale")
                 if targeted_test else await prefs_for(n.user_id, n.tenant_id))
        url = f"{base_url.rstrip('/')}/alerts?monitor={n.monitor_id}" if base_url and n.monitor_id else ""
        try:
            quiet = in_quiet_hours(prefs, now) and not (n.severity == "critical" and prefs.critical_during_quiet is True)
        except (ValueError, TypeError, AttributeError):
            quiet = True
        for key in channels:
            if getattr(prefs, f"{key}_enabled") is not True:
                suppress(n, key, "not_requested", "channel disabled before delivery")
            elif quiet:
                suppress(n, key, "suppressed_quiet", "quiet hours at delivery")

        for key in channels:
            if suppress_if_expired(n):
                break
            state_name, error_name = f"{key}_state", f"{key}_error"
            attempts_name, at_name = f"{key}_attempts", f"{key}_at"
            attempts = getattr(n, attempts_name)
            if not _retry_ready(getattr(n, state_name), getattr(n, at_name), now):
                continue
            ceiling = channel_attempt_ceiling(
                max_attempts, _attempts_or_default(getattr(prefs, f"{key}_max_attempts"),
                                                  getattr(defaults, f"{key}_max_attempts")),
            )
            if attempts >= ceiling:
                continue
            if key == "telegram":
                provider, credential, lookup, factory, render = (
                    "Telegram", token, _chat_id_for, sender_factory, telegram_text,
                )
            else:
                provider, credential, lookup, factory, render = (
                    "Bale", bale_token, _bale_chat_id_for, bale_sender_factory, bale_text,
                )
            metric_prefix = "" if key == "telegram" else "bale_"
            try:
                chat = await lookup(session, n.user_id) if credential else None
            except Exception:  # noqa: BLE001 - no external I/O, retry only this channel
                setattr(n, state_name, "failed")
                setattr(n, error_name, f"linked {provider} chat could not be read")
                setattr(n, attempts_name, attempts + 1)
                setattr(n, at_name, now)
                stats[f"{metric_prefix}failed"] += 1
                continue
            if not credential or not chat:
                setattr(n, state_name, "not_configured")
                reason = "bot token not configured" if not credential else f"no {provider} chat linked to this account"
                setattr(n, error_name, reason)
                stats[f"{metric_prefix}not_configured"] += 1
                continue

            # Construct the message before claiming: a render failure cannot
            # have touched a provider and must not strand a claimed message.
            try:
                message = render(n, url)
            except (TypeError, ValueError, AttributeError):
                setattr(n, state_name, "rejected")
                setattr(n, error_name, "notification body could not be formatted")
                stats[f"{key}_rejected"] += 1
                continue
            if suppress_if_expired(n):
                break
            notification_key = n.id
            deadline = expiry_for(n) if _durable_claim else None
            threshold_ref = None
            if getattr(n, "event_type", None) == "threshold_trigger" and n.dedupe_key.startswith("threshold:"):
                threshold_ref = (n.dedupe_key.partition(":")[2], n.user_id, n.tenant_id)
            setattr(n, attempts_name, attempts + 1)
            setattr(n, at_name, now)
            if _durable_claim:
                setattr(n, state_name, "sending")
                setattr(n, error_name, None)
                await session.commit()  # do not send if this durable claim fails

            # Use values captured before commit, which may expire ORM attributes.
            # Complete only our exact claim. The claim count stays monotonic even
            # when no transport call occurred.
            if is_expired(deadline):
                ok, error, outcome = False, "validity expired after claim, before delivery", "suppressed_stale"
            else:
                try:
                    sender: Any
                    if factory is None and key == "telegram":
                        from integrations.notifications.telegram_sender import TelegramSender

                        sender = TelegramSender(bot_token=credential, chat_id=chat)
                    elif factory is None:
                        from integrations.notifications.bale_sender import BaleSender

                        sender = BaleSender(bot_token=credential, chat_id=chat)
                    else:
                        sender = factory(credential, chat)
                    result = await sender.send(message)
                    ok = result.success is True
                    error = None if ok else redact(str(result.error or "provider status unknown"), credential)
                    error_code = getattr(result, "error_code", None)
                except Exception as exc:  # noqa: BLE001 - do not stop the other channel
                    ok, error, error_code = False, redact(str(exc), credential), bot_api_error_code(exc)
                outcome = "accepted" if ok else _dispatch_state(error_code)
            if _durable_claim:
                # A stale-claim sweep may have already quarantined this
                # attempt. Never clobber that result or another worker state.
                changed: Any = await session.execute(
                    update(AlertNotificationModel).where(
                        AlertNotificationModel.id == notification_key,
                        getattr(AlertNotificationModel, state_name) == "sending",
                        getattr(AlertNotificationModel, attempts_name) == attempts + 1,
                        getattr(AlertNotificationModel, at_name) == now,
                    ).values(**{state_name: outcome, error_name: error}).execution_options(synchronize_session=False)
                )
                if changed.rowcount == 1 and ok and threshold_ref:
                    from models.alert import AlertHistoryModel, AlertModel

                    history_id, owner, tenant = threshold_ref
                    await session.execute(
                        update(AlertHistoryModel).where(
                            AlertHistoryModel.id == history_id,
                            AlertHistoryModel.alert_id.in_(select(AlertModel.id).where(
                                AlertModel.user_id == owner,
                                AlertModel.tenant_id.is_not_distinct_from(tenant),
                            )),
                        ).values(delivered=True).execution_options(synchronize_session=False)
                    )
                await session.commit()
                if changed.rowcount != 1:
                    stats["claim_conflict"] += 1
                    break
            else:
                setattr(n, state_name, outcome)
                setattr(n, error_name, error)

            stat_key = f"{metric_prefix}{outcome}" if outcome in ("accepted", "failed") else f"{key}_{outcome}"
            stats[stat_key] += 1
            if outcome == "suppressed_stale":
                stats["suppressed_stale"] += 1
            if _durable_claim:
                # The first commit released the row lock. Re-select under a
                # new transaction instead of attempting the other channel here.
                break
    await session.flush()
    # Audit F10: per-channel delivery outcomes of the engine path, in /metrics.
    try:
        from core.metrics import inc_alert_delivery

        for outcome, count in (
            ("accepted", stats["accepted"]), ("failed", stats["failed"]),
            ("not_configured", stats["not_configured"]),
            ("suppressed_stale", stats["telegram_suppressed_stale"]),
            ("suppressed_quiet", stats["telegram_suppressed_quiet"]),
            ("disabled", stats["telegram_disabled"]),
            ("rejected", stats["telegram_rejected"]), ("uncertain", stats["telegram_uncertain"]),
        ):
            if count:
                inc_alert_delivery("engine", "telegram", outcome, float(count))
        for outcome, count in (
            ("accepted", stats["bale_accepted"]), ("failed", stats["bale_failed"]),
            ("not_configured", stats["bale_not_configured"]),
            ("suppressed_stale", stats["bale_suppressed_stale"]),
            ("suppressed_quiet", stats["bale_suppressed_quiet"]),
            ("disabled", stats["bale_disabled"]),
            ("rejected", stats["bale_rejected"]), ("uncertain", stats["bale_uncertain"]),
        ):
            if count:
                inc_alert_delivery("engine", "bale", outcome, float(count))
    except Exception:  # noqa: BLE001 — metrics never break delivery
        pass
    return stats


async def _quarantine_expired_claims(session: AsyncSession, now: datetime) -> dict[str, int]:
    """Bound recovery work and never retry a claim with an unknown provider result."""
    counts: dict[str, int] = {}
    cutoff = now - CLAIM_EXPIRY
    # Match the dispatch lock order, avoid touching fresh claims, and avoid
    # blocking behind another scheduler's recovery or active transaction.
    for key in ("telegram", "bale"):
        state = getattr(AlertNotificationModel, f"{key}_state")
        attempted_at = getattr(AlertNotificationModel, f"{key}_at")
        expired = (
            select(AlertNotificationModel.id)
            .where(state == "sending", or_(attempted_at.is_(None), attempted_at <= cutoff))
            .order_by(AlertNotificationModel.created_at, AlertNotificationModel.id)
            .limit(100).with_for_update(skip_locked=True)
        )
        result: Any = await session.execute(
            update(AlertNotificationModel)
            .where(AlertNotificationModel.id.in_(expired))
            .values(**{f"{key}_state": "uncertain",
                       f"{key}_error": "dispatch interrupted before provider result was committed; not retried"})
            .execution_options(synchronize_session=False)
        )
        counts[f"{key}_expired_claims"] = max(0, result.rowcount)
    return counts


async def drain_pending_durable(
    session_factory: Any, *, now: datetime, max_attempts: int = 5, limit: int = 50,
    time_budget_seconds: float = 45.0,
    sender_factory: Any = None, bale_sender_factory: Any = None,
) -> dict[str, int]:
    """Scheduled sender: short row claim, no lock during network I/O, fail closed on crash.

    Exactly-once delivery is impossible without provider idempotency. Crashes
    before or after a network request leave a durable sending claim, which is
    eventually marked uncertain (manual reconciliation, no automatic resend).
    """
    started = time.monotonic()
    async with session_factory() as session:
        totals = await _quarantine_expired_claims(session, now)
        await session.commit()
    for _ in range(limit):
        elapsed = time.monotonic() - started
        if elapsed >= time_budget_seconds:
            break
        async with session_factory() as session:
            stats = await deliver_pending(
                session, now=now + timedelta(seconds=elapsed), max_attempts=max_attempts,
                sender_factory=sender_factory, bale_sender_factory=bale_sender_factory, _durable_claim=True,
            )
            # Also commit non-network transitions (stale, quiet, unlinked).
            await session.commit()
        for key, quantity in stats.items():
            totals[key] = totals.get(key, 0) + quantity
        if not stats["rows_considered"]:
            break
    return totals


def to_dict(n: AlertNotificationModel) -> dict[str, Any]:
    return {
        "id": n.id, "monitor_id": n.monitor_id, "analysis_id": n.analysis_id, "symbol": n.symbol,
        "severity": n.severity, "severity_label": SEVERITY_LABELS.get(n.severity, n.severity),
        "event_type": n.event_type, "title": n.title, "body": n.body, "revises_id": n.revises_id,
        "created_at": n.created_at, "valid_until": n.valid_until,
        "in_platform_state": "stored",
        "telegram": {"state": n.telegram_state, "attempts": n.telegram_attempts, "error": n.telegram_error, "at": n.telegram_at},
        "bale": {"state": n.bale_state, "attempts": n.bale_attempts, "error": n.bale_error, "at": n.bale_at},
        "acknowledged_at": n.acknowledged_at,
    }
