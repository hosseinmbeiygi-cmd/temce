"""Source-linked public Codal disclosure intelligence, not fabricated financial statements."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
import jdatetime

from core.time.market_dates import parse_market_date

BASE = "https://codal.ir/"
SEARCH = "https://search.codal.ir/api/search/v2/q"
ARCHIVE = Path(__file__).resolve().parents[1] / "artifacts/codal_public_archive/archive.sqlite"
HOSTS = {"codal.ir", "www.codal.ir", "excel.codal.ir", "search.codal.ir"}
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك", "01234567890123456789یک")
LABEL = re.compile(r"[\w\u200c][\w\u200c .-]{0,49}")
PUBLISHED_DATE_PREFIX = re.compile(r"([0-9]{4}[-/][0-9]{2}[-/][0-9]{2})(?=$|[ t])")
PERIOD = re.compile(r"(?<!\d)([0-9]{4}/[0-9]{2}/[0-9]{2})(?!\d)")
_CATEGORIES = {
    "financial_statement": "صورت مالی",
    "monthly_activity": "گزارش فعالیت ماهانه",
    "portfolio": "گزارش پرتفوی",
    "material_disclosure": "افشای بااهمیت",
    "capital_change": "افزایش سرمایه",
    "meeting": "مجمع",
    "other": "سایر",
}


def _norm(value):
    return " ".join(str(value or "").translate(DIGITS).replace("\u200c", "").split()).casefold()


def official_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or "\\" in value or any(ord(c) < 32 for c in value):
        return None
    try:
        joined = urlsplit(urljoin(BASE, value.strip()))
    except ValueError:
        return None
    if (joined.scheme != "https" or joined.netloc not in HOSTS or not joined.path.startswith("/")
            or joined.username or joined.password):
        return None
    return joined.geturl()


def _published_day(token: object) -> date | None:
    # Publication date is the leading field, not an arbitrary date in text.
    if not isinstance(token, str):
        return None
    match = PUBLISHED_DATE_PREFIX.match(_norm(token))
    parsed = parse_market_date(match[1]) if match else None
    return parsed.gregorian_date if parsed else None


def _published_clock(value: str) -> int:
    """Return a local wall-clock sort key, or -1 for unknown/invalid time."""
    normalized = _norm(value)
    prefix = PUBLISHED_DATE_PREFIX.match(normalized)
    if not prefix:
        return -1
    clock = re.fullmatch(r"[ t]+([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?", normalized[prefix.end():])
    if not clock:
        return -1
    hour, minute, second = (int(part or 0) for part in clock.groups())
    if hour > 23 or minute > 59 or second > 59:
        return -1
    return hour * 3600 + minute * 60 + second


def _jalali_day(token):
    m = PERIOD.search(_norm(token))
    if m:
        try:
            return jdatetime.date(*map(int,m[1].split("/"))).togregorian()
        except ValueError:
            return None
    return None


def _classify(title):
    t = _norm(title)
    for key, fragments in (
        ("financial_statement", ("صورتهای مالی","صورت های مالی","صورت مالی")),
        ("monthly_activity", ("فعالیت ماهانه",)),
        ("portfolio", ("پورتفوی","پرتفوی")),
        ("material_disclosure", ("اطلاعات بااهمیت","اطلاعات با اهمیت","شفاف سازی")),
        ("capital_change", ("افزایش سرمایه",)),
        ("meeting", ("مجمع",)),
    ):
        if any(f in t for f in fragments):
            return key
    return "other"


def normalize_filings(rows, expected_symbol, *, as_of: date, limit: int = 20) -> dict:
    by_id: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or _norm(row.get("Symbol")) != _norm(expected_symbol):
            continue
        i = row.get("TracingNo")
        title = str(row.get("Title") or "").strip()
        issuer = str(row.get("CompanyName") or "").strip()
        day = _published_day(row.get("PublishDateTime"))
        report_link = official_url(row.get("Url")) or official_url(row.get("AttachmentUrl"))
        serials = (parse_qs(urlsplit(report_link).query).get("LetterSerial", []) if report_link else [])
        serial = serials[0] if len(serials)==1 and re.fullmatch(r"[A-Za-z0-9+/=_-]{5,160}",serials[0]) else None
        tracing = i if type(i) is int and i > 0 else None
        key = ("serial:"+serial) if serial else ("trace:"+str(tracing)) if tracing else None
        if not key or not report_link or not title or not issuer or day is None or day > as_of:
            continue
        title_n = _norm(title)
        kind = _classify(title)
        period = _jalali_day(title)
        months = re.search(r"(?<!\d)([0-9]{1,2})\s*ماه(?:ه|ۀ)?", title_n)
        record = {"tracing_no":tracing, "official_letter_serial":serial, "filing_key":key, "published_on":day.isoformat(), "published_at_source":row["PublishDateTime"],
            "issuer":issuer, "title":title, "category":kind, "category_fa":_CATEGORIES[kind],
            "amended":"اصلاحیه" in title_n or "اصلاحی" in title_n,
            "audit_status": ("unaudited" if "حسابرسی نشده" in title_n else
                             "audited" if "حسابرسی شده" in title_n else "not_stated"),
            "statement_scope":"consolidated" if "تلفیقی" in title_n else "not_stated",
            "period_end":period.isoformat() if period else None, "period_months":int(months[1]) if months else None,
            "report_url":report_link, "attachment_url":official_url(row.get("AttachmentUrl")),
            "pdf_url":official_url(row.get("PdfUrl")), "excel_url":official_url(row.get("ExcelUrl"))}
        previous = by_id.get(key)
        if previous:
            check = ("issuer","title","published_on")
            if any(_norm(record.get(k)) != _norm(previous.get(k)) for k in check):
                conflicts.add(key)
            elif previous["tracing_no"] and not tracing:
                continue
        by_id[key]=record
    filings = sorted([d for k,d in by_id.items() if k not in conflicts],
                     key=lambda r:(r["published_on"], _published_clock(r["published_at_source"]),r["tracing_no"] or 0,r["filing_key"]),reverse=True)
    issuers=sorted({r["issuer"] for r in filings})
    if len({_norm(n) for n in issuers}) > 1:
        return {"status":"ambiguous_issuer", "issuers":issuers, "filings":[],
                "financial_metrics":{"status":"not_verified"}}
    return {"status":"partial" if filings else "no_verified_filings", "symbol":expected_symbol,
            "issuers":issuers, "filings":filings[:limit],
            "scope":"observed_filings_only", "matched_count":len(filings), "conflicting_count":len(conflicts),
            "category_counts":dict(Counter(r["category"] for r in filings)),
            "amendment_count":sum(r["amended"] for r in filings), "latest":filings[0] if filings else None,
            "financial_metrics":{"status":"not_verified","reason":"No source-linked currency, scale, period and statement cells verified."}}


def _read_archive(symbol, as_of, limit):
    if not ARCHIVE.is_file():
        return []
    aliases = {symbol, symbol.translate(str.maketrans("یک", "يك")), symbol.translate(DIGITS)}
    with sqlite3.connect(ARCHIVE.as_uri()+"?mode=ro",uri=True,timeout=2) as db:
        rows = db.execute(
            "SELECT raw_json FROM disclosures WHERE symbol IN ("+",".join("?" for _ in aliases)+") "
            "AND published_gregorian <= ? ORDER BY published_gregorian DESC,tracing_no DESC LIMIT ?",
            (*sorted(aliases),as_of.isoformat(),limit),
        )
        filings = []
        for (raw,) in rows:
            try:
                item = json.loads(raw)
            except (ValueError, TypeError, RecursionError):
                # Partial archive coverage: keep valid siblings in this bounded read.
                continue
            if isinstance(item, dict):
                filings.append(item)
        return filings


async def _read_existing_notices(symbol, as_of, limit, ins_code=None):
    from sqlalchemy import text

    import core.database as db

    if db.async_session_factory is None:
        return []
    aliases = sorted({symbol, symbol.translate(str.maketrans("یک", "يك")), symbol.translate(DIGITS)})
    try:
        async with db.async_session_factory() as session:
            rows=(await session.execute(text("""
                SELECT symbol,company_name,title,tracing_no,date_publish,time_publish,link,
                       link_attachment,link_pdf,link_excel
                FROM public.brsapi_codal_announcements
                WHERE symbol=ANY(:aliases) AND gregorian_date <= :as_of
                  AND (CAST(:ins_code AS text) IS NULL OR ins_id=CAST(:ins_code AS text))
                  AND (link LIKE 'https://codal.ir/%' OR link LIKE 'https://www.codal.ir/%')
                ORDER BY gregorian_date DESC,id DESC LIMIT :limit
            """),{"aliases":aliases,"as_of":as_of,"ins_code":ins_code,"limit":limit})).fetchall()
    except Exception:
        return []
    out=[]
    for symbol,issuer,title,no,d,t,url,attachment,pdf,excel in rows:
        try:
            trace=int(no)
        except (ValueError,TypeError):
            trace=None
        if not official_url(url):
            continue
        out.append({"Symbol":symbol,"CompanyName":issuer,"Title":title,"TracingNo":trace,
                    "PublishDateTime":str(d or "").replace("-","/")+" "+str(t or ""),
                    "Url":url,"AttachmentUrl":attachment,"PdfUrl":pdf,"ExcelUrl":excel})
    return out


async def official_codal_symbol_analysis(symbol: str, *, as_of: date | None=None, limit: int=20, client=None, ins_code=None, allow_official_network: bool=False) -> dict:
    symbol=symbol.strip()
    if not LABEL.fullmatch(symbol):
        return {"status":"invalid_symbol","filings":[]}
    as_of=as_of or datetime.now(ZoneInfo("Asia/Tehran")).date()
    limit=max(1,min(30,limit))
    if ins_code is not None:
        # Archive and public search match by ticker only, not by instrument.
        exact = await _read_existing_notices(symbol, as_of, limit + 20, ins_code)
        result = normalize_filings(exact, symbol, as_of=as_of, limit=limit)
        return dict(
            result, source="stored_codal_links", as_of=as_of.isoformat(),
            source_url=BASE + "ReportList.aspx", refresh_state="exact_instrument_requires_local_match",
        )
    try:
        archived=await asyncio.to_thread(_read_archive,symbol,as_of,limit+20)
    except (sqlite3.Error,ValueError,OSError):
        archived=[]
    if archived:
        a=normalize_filings(archived,symbol,as_of=as_of,limit=limit)
        if a["status"]=="ambiguous_issuer" or a.get("matched_count",0)>=limit:
            return dict(a,source="official_local_archive",as_of=as_of.isoformat(),source_url=BASE+"ReportList.aspx")
    existing = await _read_existing_notices(symbol,as_of,limit+20,ins_code)
    archived = [*archived,*existing]
    if client is None and not allow_official_network:
        result = normalize_filings(archived,symbol,as_of=as_of,limit=limit)
        return dict(result,source="stored_codal_links",as_of=as_of.isoformat(),source_url=BASE+"ReportList.aspx",
                    refresh_state="network_not_requested")
    window_start=as_of-timedelta(days=365)
    def jalali(day: date) -> str:
        return jdatetime.date.fromgregorian(date=day).strftime("%Y/%m/%d")

    args = {
        "search": "true", "PageNumber": 1, "Symbol": symbol,
        "FromDate": jalali(window_start), "ToDate": jalali(as_of),
        "Audited": "true", "NotAudited": "true", "Consolidatable": "true",
        "NotConsolidatable": "true", "Childs": "true", "Mains": "true",
        "Publisher": "false",
    }
    async def read(connection):
        async with connection.stream("GET",SEARCH,params=args) as res:
            res.raise_for_status()
            if "json" not in res.headers.get("content-type","").lower():
                raise ValueError("Unexpected content type")
            chunks=bytearray()
            async for chunk in res.aiter_bytes():
                if len(chunks)+len(chunk)>1_500_000:
                    raise ValueError("Response too large")
                chunks.extend(chunk)
            return json.loads(chunks)
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=5,follow_redirects=False,headers={
                "User-Agent":"Mozilla/5.0","Accept":"application/json","Referer":BASE}) as c:
                payload=await read(c)
        else:
            payload=await read(client)
        official=payload.get("Letters")
        if payload.get("IsAttacker") is not False or not isinstance(official,list):
            raise ValueError("Official entry returned an unknown response or challenge")
    except (httpx.HTTPError,ValueError,TypeError,AttributeError):
        report=normalize_filings(archived,symbol,as_of=as_of,limit=limit)
        if not archived:
            report["status"]="source_unavailable"
        return dict(report,source="official_local_archive" if archived else "official_search",
                    as_of=as_of.isoformat(),source_url=BASE+"ReportList.aspx")
    result=normalize_filings([*archived,*official],symbol,as_of=as_of,limit=limit)
    return dict(result,source="official_search_with_local_archive",as_of=as_of.isoformat(),
                source_url=BASE+"ReportList.aspx",reported_search_total=payload.get("Total"),
                official_pages_read=1)
