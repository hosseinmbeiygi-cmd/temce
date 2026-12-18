"""Shared, owner-scoped focus universe and conservative status for Alerts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import re
from typing import Any

from sqlalchemy import or_, select

from models.alert import AlertModel
from models.alert_engine import AlertAnalysisModel, AlertMonitorModel
from models.instrument_master import InstrumentMasterModel
from services.alert_engine import data
from services.alert_engine.settings import FreshnessPolicy

CODE = re.compile(r'[1-9][0-9]{0,18}\Z')
MAX_FOCUS_SYMBOLS = 100
DATASETS = {'quote':'quote', 'daily':'history', 'intraday':'intraday',
            'disclosures':'disclosures', 'backtest':'backtest', 'ml':'ml'}


@dataclass(frozen=True, slots=True)
class FocusSymbol:
    symbol: str
    ins_code: str
    instrument_id: str
    category: str


def _scope(stmt: Any, model: Any, user_id: str | None, tenant_id: str | None) -> Any:
    # None user_id is reserved for the internal scheduler, never for an API.
    if user_id is None:
        return stmt
    return stmt.where(model.user_id == user_id, model.tenant_id == tenant_id)


async def focus_universe(session: Any, *, user_id: str | None = None,
                         tenant_id: str | None = None, limit: int = MAX_FOCUS_SYMBOLS) -> list[FocusSymbol]:
    """Canonical shared collection scope, never fuzzy-match or round IDs."""
    maximum = min(MAX_FOCUS_SYMBOLS, max(1, limit))
    monitors = _scope(select(AlertMonitorModel.symbol,AlertMonitorModel.ins_id,AlertMonitorModel.category)
                      .where(AlertMonitorModel.status == 'active',AlertMonitorModel.supported.is_(True),
                             AlertMonitorModel.category != 'option')
                      .order_by(AlertMonitorModel.last_analyzed_at.asc().nulls_first(),AlertMonitorModel.id)
                      .limit(maximum * 4),AlertMonitorModel,user_id,tenant_id)
    thresholds = _scope(select(AlertModel.symbol,AlertModel.instrument_id,AlertModel.market)
                        .where(AlertModel.enabled.is_(True),AlertModel.user_id.is_not(None),
                               AlertModel.instrument_id.is_not(None),
                               or_(AlertModel.market.is_(None),AlertModel.market.in_(
                                   ('tsetmc','equity','stock','fund','etf','tse','ifb','iran_stock','iran_equity'))))
                        .order_by(AlertModel.id).limit(maximum * 4),AlertModel,user_id,tenant_id)
    candidates = [*(await session.execute(monitors)).all(),*(await session.execute(thresholds)).all()]
    codes = {code for _,code,_ in candidates if isinstance(code,str) and CODE.fullmatch(code)}
    if not codes:
        return []
    rows = (await session.execute(select(InstrumentMasterModel.id,InstrumentMasterModel.l18,InstrumentMasterModel.isin)
                                  .where(InstrumentMasterModel.id.in_(codes)))).all()
    master = {code: (ticker,isin) for code,ticker,isin in rows if isinstance(isin,str) and len(isin)==12}
    chosen = {}
    for name,code,category in candidates:
        if code not in master or not isinstance(name,str):
            continue
        ticker,_ = master[code]
        if not ticker or not set(data.symbol_variants(ticker)) & set(data.symbol_variants(name)):
            continue
        chosen.setdefault(code,FocusSymbol(ticker,code,code,category or 'stock'))
        if len(chosen)>=maximum:
            break
    return list(chosen.values())


def pack_datasets(report: dict[str, Any] | None, *, now: datetime, expires: bool) -> dict[str, dict[str, Any]]:
    coverage = (report or {}).get('coverage')
    if not isinstance(coverage, dict):
        coverage = {}
    packed = {}
    policy = FreshnessPolicy()
    for key, source_key in DATASETS.items():
        record = coverage.get(source_key)
        if not isinstance(record, dict):
            record = {}
        state, stamp = record.get('status'), record.get('as_of')
        if not isinstance(stamp, str):
            stamp = None
        # An unexpired recommendation does not keep a cached live quote current.
        quote_max_age = policy.quote_open_seconds if state == 'valid' else policy.quote_closed_hours * 3600
        if state in ('valid','last_session') and stamp and key in ('quote','daily','disclosures','intraday'):
            timer = data._aware(stamp)
            if timer is None:
                view = 'unverified'
            elif (timer-now).total_seconds() > 60:
                view = 'unverified'
            elif (key == 'quote' and (now-timer).total_seconds() > quote_max_age) or (
                key == 'daily' and (now.date()-timer.date()).days > policy.history_days
            ) or (expires and key != 'daily'):
                view = 'stale'
            else:
                view = 'fresh' if state == 'valid' else 'stale'
        else:
            view = 'stale' if state == 'stale' else 'unavailable' if state in ('unavailable','missing') else 'unverified'
        provider = record.get('provider')
        packed[key] = {'state':view,'as_of':stamp,'source':provider if provider in ('tsetmc','brsapi','codal') else None}
    return packed


async def status_items(session: Any, *, user_id: str, tenant_id: str | None,
                       now: datetime | None = None) -> list[dict[str, Any]]:
    if not user_id:
        raise ValueError('focus status requires an authenticated owner')
    now = now or datetime.now(UTC)
    focus = {item.ins_code:item for item in await focus_universe(session,user_id=user_id,tenant_id=tenant_id)}
    m,a = AlertMonitorModel,AlertAnalysisModel
    stmt = _scope(select(m.id,m.symbol,m.ins_id,m.category,m.monitoring_state,a.report,a.valid_until,m.supported)
                  .outerjoin(a,(a.id==m.last_analysis_id)&(a.monitor_id==m.id)&(a.user_id==m.user_id)&
                             (a.tenant_id.is_not_distinct_from(m.tenant_id)))
                  .where(m.status=='active').order_by(m.created_at.desc()).limit(MAX_FOCUS_SYMBOLS),
                  m,user_id,tenant_id)
    out = []
    displayed_codes: set[str] = set()
    for monitor_id,symbol,code,category,monitor_state,raw,expiry,supported in (await session.execute(stmt)).all():
        report = data._json(raw)
        instrument = focus.get(code)
        verified = (
            supported is True and category != 'option' and instrument is not None
            and bool(set(data.symbol_variants(instrument.symbol)) & set(data.symbol_variants(symbol)))
        )
        expires = not expiry or (data._aware(expiry) or now)<=now
        out.append({'monitor_id':monitor_id,'instrument_id':code if verified else None,'symbol':symbol,
                    'category':category,'status':monitor_state if verified else 'unverified',
                    'datasets':pack_datasets(report if verified else None,now=now,expires=expires)})
        if verified:
            displayed_codes.add(code)
    for remaining in focus.values():
        if remaining.ins_code in displayed_codes:
            continue
        out.append({'instrument_id':remaining.ins_code,'symbol':remaining.symbol,
                    'category':remaining.category,'status':'pending',
                    'datasets':pack_datasets(None,now=now,expires=True)})
    return out[:MAX_FOCUS_SYMBOLS]

