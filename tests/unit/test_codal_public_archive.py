import json
from datetime import date

import pytest

from scripts.backfill_codal_public_archive import StopArchive, connect, decode, scan_window

DAY=date(2026,12,6)

def _page(ids,total=21,pages=2,is_attacker=False):
    return json.dumps({"Total":total,"Page":pages,"IsAttacker":is_attacker,
       "Letters":[{"TracingNo":i,"PublishDateTime":"1405/09/15 10:00:00","Title":"sample"} for i in ids]}).encode()

def test_full_reconciliation_and_resume():
    with connect(":memory:") as db:
        calls=[]
        def fetch(d1,d2,p):
            calls.append(p)
            return _page(range(1,21) if p==1 else [21])
        scan_window(db,DAY,DAY,fetch_page=fetch)
        assert db.execute("select count(*) from disclosures").fetchone()==(21,)
        assert db.execute("select count(*) from raw_pages").fetchone()==(2,)
        scan_window(db,DAY,DAY,fetch_page=fetch)
        assert calls==[1,2]

def test_repeated_page_cannot_be_reported_complete():
    with connect(":memory:") as db:
        with pytest.raises(ValueError,match="Repeated"):
            scan_window(db,DAY,DAY,fetch_page=lambda a,b,p:_page(range(1,21) if p==1 else [1]))
        assert db.execute("select count(*) from disclosures").fetchone()==(0,)
        assert db.execute("select count(*) from windows").fetchone()==(0,)
        assert db.execute("select count(*) from raw_pages").fetchone()==(2,)

def test_challenge_stops_and_out_of_window_is_rejected():
    with pytest.raises(StopArchive):
        decode(_page([],is_attacker=True),DAY,DAY)
    with pytest.raises(ValueError,match="outside"):
        decode(_page([1]),date(2026,12,5),date(2026,12,5))

def test_resume_keeps_verified_partial_pages_after_request_budget():
    from scripts.backfill_codal_public_archive import RequestBudget, guarded_fetch
    with connect(":memory:") as db:
        calls=[]
        def fetch(d1,d2,p):
            calls.append(p)
            return _page(range((p-1)*20+1, min(65,p*20)+1), total=65, pages=4)
        with pytest.raises(RequestBudget):
            scan_window(db,DAY,DAY,fetch_page=guarded_fetch(db,fetch_page=fetch,budget=3),resume=True)
        assert calls == [1,2,3]
        assert db.execute("select count(*) from raw_pages").fetchone()==(3,)
        assert db.execute("select count(*) from disclosures").fetchone()==(0,)
        calls.clear()
        scan_window(db,DAY,DAY,fetch_page=guarded_fetch(db,fetch_page=fetch),resume=True)
        assert calls == [1,3,4]  # recheck boundary, reuse middle, get only missing page
        assert db.execute("select count(*) from disclosures").fetchone()==(65,)


def test_429_retry_after_is_persistent_and_blocks_all_network_calls():
    from datetime import UTC, datetime, timedelta

    from scripts.backfill_codal_public_archive import RateLimited, guarded_fetch
    baseline = datetime(2026,12,7,4,0,tzinfo=UTC)
    calls=[]
    with connect(":memory:") as db:
        def fetch(*args):
            calls.append(args)
            raise RateLimited("172800")
        with pytest.raises(RateLimited):
            guarded_fetch(db,fetch_page=fetch,now=lambda: baseline)(DAY,DAY,1)
        assert db.execute("select value from crawl_control where key='retry_not_before'").fetchone() == ((baseline+timedelta(days=2)).isoformat(),)
        with pytest.raises(StopArchive,match="cooldown"):
            guarded_fetch(db,fetch_page=fetch,now=lambda: baseline+timedelta(days=1))(DAY,DAY,1)
        assert len(calls)==1


def test_changed_anchor_discards_cached_window():
    from scripts.backfill_codal_public_archive import archive_page
    with connect(":memory:") as db:
        archive_page(db,DAY,DAY,1,_page(range(1,21)))
        archive_page(db,DAY,DAY,2,_page([21]))
        calls=[]
        def fetch(d1,d2,p):
            calls.append(p)
            return _page(range(101,121) if p == 1 else [121])
        scan_window(db,DAY,DAY,fetch_page=fetch,resume=True)
        assert calls == [1,2]
        assert db.execute("select min(tracing_no),max(tracing_no) from disclosures").fetchone() == (101,121)


def test_network_diagnostics_are_bounded_and_sanitized():
    from urllib.error import HTTPError, URLError

    from scripts.backfill_codal_public_archive import guarded_fetch, source_failure_code

    secret = "sensitive request URL"
    assert source_failure_code(URLError(TimeoutError(secret))) == "timeout"
    assert source_failure_code(HTTPError(secret, 502, secret, None, None)) == "http_502"
    with connect(":memory:") as db:
        with pytest.raises(ValueError, match="request budget must be"):
            guarded_fetch(db, budget=11)
        with pytest.raises(StopArchive, match="network error \\(timeout\\)"):
            guarded_fetch(db, fetch_page=lambda *args: (_ for _ in ()).throw(URLError(TimeoutError(secret))))(
                DAY, DAY, 1
            )
        assert db.execute("select 1 from crawl_control where key='retry_not_before'").fetchone() == (1,)
