"""Incremental market refresh for the verified Alerts universe; never replaces rows."""
from __future__ import annotations
import asyncio
from bisect import bisect_right
from datetime import UTC, datetime, timedelta
import hashlib
import time
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from brsapi.models.tsetmc import HistoricalDailyModel, SymbolSnapshotModel
from core.logging import get_logger
from services.alert_engine.focus import FocusSymbol, focus_universe

logger = get_logger(__name__)
TEHRAN = ZoneInfo('Asia/Tehran')
QUOTE_AGE = 600
RUN_SYMBOLS = 5
RUN_SECONDS = 38
RETRY_SECONDS = 600
_GLOBAL_LOCK = 861051541483348691
_next_daily_attempt: dict[str,float] = {}
_next_quote_attempt: dict[str,float] = {}
_last_priority_attempt: str | None = None


def _lock_key(code: str) -> int:
    return int.from_bytes(hashlib.sha256(('temce-alert-focus:'+code).encode()).digest()[:8],'big',signed=True)


def session_dates(now: datetime):
    from jobs import market_hours as mh
    local = now.astimezone(TEHRAN)
    day = local.date()
    if not mh.is_market_holiday_calendar_verified() or not mh.is_market_holiday_calendar_covered(day):
        return None,None
    holidays = mh.load_market_holidays()
    close = (mh.MARKET_CLOSE_HOUR,mh.MARKET_CLOSE_MINUTE)
    is_current = local.weekday() not in (3,4) and day not in holidays
    # A closing price is not a completed daily bar during the market session.
    cutoff = day if is_current and (local.hour,local.minute)>=close else day-timedelta(days=1)
    for _ in range(14):
        if not mh.is_market_holiday_calendar_covered(cutoff):
            return None,None
        if cutoff.weekday() not in (3,4) and cutoff not in holidays:
            return day if is_current else cutoff,cutoff
        cutoff-=timedelta(days=1)
    return None,None


async def _lock(session, key: int) -> bool:
    return bool((await session.execute(text('select pg_try_advisory_xact_lock(:k)'),{'k':key})).scalar_one())


async def _append_history(session, focus: FocusSymbol, batch) -> int:
    # The old gregorian_date may be a load date, so dedupe by raw trade date
    # (decoded with the migration's immutable trade-date function).
    records = [bar.history_values() for bar in batch.bars]
    days = [row['gregorian_date'] for row in records]
    if not days:
        return 0
    cur = await session.execute(text("""
        SELECT jalali_to_gregorian(date) AS day, ins_id, instrument_id
        FROM brsapi_historical_daily
        WHERE (symbol=:s OR ins_id=:i OR instrument_id=:i)
          AND jalali_to_gregorian(date)=ANY(CAST(:d AS date[]))
    """),{'s':focus.symbol,'i':focus.ins_code,'d':days})
    existing=set()
    for day,ins_id,master_id in cur.all():
        if not ins_id and not master_id:
            from services.focus_official_provider import FocusProviderError

            # A ticker/day collision is not evidence of the instrument's history.
            raise FocusProviderError('unverified_existing_instrument')
        if any(x and x != focus.ins_code for x in (ins_id,master_id)):
            raise ValueError('conflicting_existing_instrument')
        existing.add(day)
    rows = [row for row in records if row['gregorian_date'] not in existing]
    if not rows:
        return 0
    model=HistoricalDailyModel
    statement=insert(model).values(rows).on_conflict_do_nothing(index_elements=['symbol','date']).returning(
        model.gregorian_date,model.ins_id,model.instrument_id)
    result=(await session.execute(statement)).all()
    requested={row['gregorian_date'] for row in rows}
    if any(day not in requested or code != focus.ins_code or master != focus.instrument_id
           for day,code,master in result):
        raise ValueError('incorrect_written_identity_or_trade_date')
    return len(result)


async def _daily(session, focus: FocusSymbol, now: datetime, completed) -> dict:
    from services.focus_official_provider import brsapi_daily_fallback, shared_focus_provider
    from brsapi.client import get_client
    try:
        client = await get_client()
    except Exception:
        client = None
    since = completed - timedelta(days=40)
    batch = await shared_focus_provider.daily(focus.ins_code,focus.symbol,since,completed,
                                             expected_session=completed,
                                             backup=brsapi_daily_fallback(client) if client else None)
    async with session.begin_nested():
        inserted = await _append_history(session,focus,batch)
    return {'ok':True,'provider':batch.provider,'as_of':batch.latest_session.isoformat(),'items':inserted}


async def _quote(session, focus: FocusSymbol, now: datetime, expected) -> dict:
    from services.focus_official_provider import shared_focus_provider
    quote=await shared_focus_provider.quote(focus.ins_code,focus.symbol,now=now,
                                           expected_session=expected,max_age_seconds=QUOTE_AGE)
    row=quote.snapshot_values()
    if row['ins_id']!=focus.ins_code or row['symbol']!=focus.symbol:
        raise ValueError('invalid_quote_identity')
    # The physical schema stores UTC; model date type in older checkouts is naive.
    if getattr(SymbolSnapshotModel.fetched_at.type,'timezone',False) is False:
        row['fetched_at']=row['fetched_at'].astimezone(UTC).replace(tzinfo=None)
    async with session.begin_nested():
        result=await session.execute(insert(SymbolSnapshotModel).values(**row).on_conflict_do_nothing(
            index_elements=['symbol','fetched_at']).returning(SymbolSnapshotModel.id))
        written = result.scalar_one_or_none() is not None
    return {'ok':True,'provider':quote.provider,'as_of':quote.observed_at.isoformat(),'items':int(written)}


async def refresh_focus_symbol(session, focus: FocusSymbol, *, now: datetime | None = None,
                               quote: bool = True, daily: bool = True) -> dict[str,dict]:
    from services.focus_official_provider import FocusProviderError
    now = now or datetime.now(UTC)
    current,completed=session_dates(now)
    results={}
    if not completed:
        return {'quote':{'ok':False,'detail':'market_calendar_unverified'},
                'history':{'ok':False,'detail':'market_calendar_unverified'}}
    if not await _lock(session,_lock_key(focus.ins_code)):
        return {'quote':{'ok':False,'detail':'refresh_in_progress'},
                'history':{'ok':False,'detail':'refresh_in_progress'}}
    clock = time.monotonic()
    for key,enabled,call,cooldown,ttl in (
        ('quote',quote and current==now.astimezone(TEHRAN).date(),lambda:_quote(session,focus,now,current),
         _next_quote_attempt,60),
        ('history',daily,lambda:_daily(session,focus,now,completed),_next_daily_attempt,RETRY_SECONDS),
    ):
        if not enabled:
            continue
        if cooldown.get(focus.ins_code,0)>clock:
            continue
        if len(cooldown)>3000:
            for i,until in list(cooldown.items()):
                if until<=clock:
                    cooldown.pop(i)
        cooldown[focus.ins_code]=clock+ttl
        try:
            results[key]=await asyncio.wait_for(call(),timeout=13)
        except (FocusProviderError,TimeoutError,ValueError) as exc:
            results[key]={'ok':False,'detail':getattr(exc,'code',type(exc).__name__)}
        except Exception:
            logger.exception('focus refresh step failed',dataset=key)
            results[key]={'ok':False,'detail':'refresh_failed'}
    return results


async def refresh_for_monitor(session, monitor_id: str | None, symbol: str, *,
                              now: datetime, market_open: bool, seconds: float) -> dict:
    from models.alert_engine import AlertMonitorModel
    from models.instrument_master import InstrumentMasterModel
    from services.alert_engine.focus import CODE
    if not monitor_id or seconds < 1:
        return {}
    try:
        async with session.begin_nested():
            stmt = select(AlertMonitorModel.ins_id,AlertMonitorModel.category,InstrumentMasterModel.l18,
                          InstrumentMasterModel.isin).join(
                             InstrumentMasterModel,InstrumentMasterModel.id==AlertMonitorModel.ins_id
                          ).where(AlertMonitorModel.id==monitor_id,AlertMonitorModel.symbol==symbol,
                                  AlertMonitorModel.status=="active",AlertMonitorModel.supported.is_(True))
            row = (await session.execute(stmt)).one_or_none()
            if not row:
                return {}
            code,category,ticker,isin=row
            from services.alert_engine.data import symbol_variants
            if (not isinstance(code,str) or not CODE.fullmatch(code) or not isin or len(isin)!=12
                    or not set(symbol_variants(ticker)) & set(symbol_variants(symbol))):
                return {}
            if not await _lock(session,_GLOBAL_LOCK):
                return {}
            return await asyncio.wait_for(refresh_focus_symbol(
                session,FocusSymbol(ticker,code,code,category),now=now,quote=market_open
            ),timeout=seconds)
    except TimeoutError:
        return {"history":{"ok":False,"detail":"refresh_budget_exhausted"}}
    except Exception:
        logger.exception("verified monitor refresh failed")
        return {}


async def refresh_priority_cycle(factory, *, now: datetime | None = None) -> dict:
    """Rotate capped batches in this process; the existing lock serializes refresh workers."""
    global _last_priority_attempt
    now=now or datetime.now(UTC)
    outcome={'requested':0,'symbols':0,'quote':0,'history':0,'failed':0,'deferred':0}
    stop=time.monotonic()+RUN_SECONDS
    async with factory() as gate:
        if not await _lock(gate,_GLOBAL_LOCK):
            return {**outcome,'locked':True}
        universe=sorted(await focus_universe(gate),key=lambda item:item.ins_code)
        outcome['requested']=len(universe)
        if not universe:
            return outcome
        if _last_priority_attempt is None:
            # Use the existing time-based seed after restart or worker handoff.
            offset = (int(now.timestamp()) // 120) % len(universe)
        else:
            codes = [item.ins_code for item in universe]
            offset = bisect_right(codes, _last_priority_attempt) % len(universe)
        ordered=universe[offset:]+universe[:offset]
        for item in ordered[:RUN_SYMBOLS]:
            remaining=stop-time.monotonic()
            if remaining<=0:
                break
            try:
                async with factory() as session:
                    from jobs.market_hours import tehran_market_open_for_decision
                    # Advance only when dispatching; a timeout still counts as an attempt.
                    _last_priority_attempt = item.ins_code
                    report=await asyncio.wait_for(refresh_focus_symbol(
                        session,item,now=now,quote=tehran_market_open_for_decision(now.astimezone(TEHRAN)) is True
                    ),timeout=remaining)
                    await session.commit()
                outcome['symbols']+=1
                outcome['quote']+=int(report.get('quote',{}).get('ok',False))
                outcome['history']+=int(report.get('history',{}).get('ok',False))
                # Feed failure is not zero trading activity.
                outcome['failed']+=sum(not r.get('ok') for r in report.values())
            except TimeoutError:
                break
            except Exception:
                outcome['failed']+=1
                logger.exception('priority focus cycle isolated a failed refresh')
        outcome['deferred']=len(universe)-outcome['symbols']
    return outcome

