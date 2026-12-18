import gzip
import hashlib
import io
import json
import sqlite3
from dataclasses import replace

import pytest

from scripts.audit_legacy_tsetmc_present_sessions import (
    SUMMARY_URL,
    Candidate,
    Reference,
    _resume,
    audit_one,
    choose_candidates,
    classify,
    reference,
)

D = "2026-12-06"
C = "34144395039913458"
D2 = "2026-12-05"


def _candidate():
    return Candidate(D, C, "A", "present", None, None, None, None)


def _summary(base, *, volume=17, ins=C, stamped=20261206, url=SUMMARY_URL + "20261206", digest=None):
    body = json.dumps({"closingPriceDailyHistoryWithInstDetails": [{
        "insCode": ins, "dEven": stamped, "zTotTran": 2, "qTotTran5J": volume,
    }]}).encode()
    (base / (D + ".json")).write_bytes(body)
    (base / (D + ".source.json")).write_text(json.dumps({
        "url": url, "sha256": digest or hashlib.sha256(body).hexdigest(),
    }))


def test_presence_and_raw_hash_without_independent_totals_are_not_evidence():
    c = replace(_candidate(), raw_hash="1"*64)
    result = audit_one(c, read_observation=lambda *_: pytest.fail("should not query"))
    assert result["verdict"] == "no_independent_official_controls"


def test_good_retained_evidence_requires_matching_exact_day_and_inscode(tmp_path):
    _summary(tmp_path)
    ref, why = reference(_candidate(), tmp_path)
    assert why is None and (ref.count, ref.volume) == (2, 17)
    assert audit_one(_candidate(), tmp_path)["verdict"] == "official_controls_found_db_not_checked"
    assert audit_one(_candidate(), tmp_path, read_observation=lambda c,k: (2,0,0,2,17,0))["verdict"] == (
        "matched_exact_day_inscode_count_and_volume"
    )


@pytest.mark.parametrize("bad", [
    {"ins":"34144395039913460"},
    {"ins":34144395039913458.0},
    {"stamped":20261205},
    {"url":SUMMARY_URL + "20261205"},
    {"digest":"a"*64},
    {"volume":False},
])
def test_wrong_identity_date_hash_or_volume_fails_closed(tmp_path, bad):
    _summary(tmp_path, **bad)
    ref, why = reference(_candidate(), tmp_path)
    assert ref is None
    assert why == "invalid_retained_summary"


def test_conflicting_references_are_not_resolved_by_preference(tmp_path):
    _summary(tmp_path)
    assert reference(replace(_candidate(), summary_count=2, summary_volume=42), tmp_path)[1] == (
        "conflicting_official_controls"
    )


def test_correlated_archive_must_not_be_changed(tmp_path):
    body = json.dumps({"tradeHistory":[{
        "insCode":C, "dEven":20261206, "nTran":1,"hEven":93000,"qTitTran":17,"pTran":100,"canceled":0,
    }]}).encode()
    dig = hashlib.sha256(body).hexdigest()
    folder = tmp_path / D
    folder.mkdir()
    file = folder / f"{C}.{dig[:16]}.json.gz"
    file.write_bytes(gzip.compress(body))
    c = replace(_candidate(), summary_count=1, summary_volume=17, raw_hash=dig)
    ref, reason = reference(c, raw_dir=tmp_path)
    assert reason is None and len(ref.evidence) == 2
    file.write_bytes(gzip.compress(body.replace(b'"qTitTran": 17', b'"qTitTran": 18')))
    ref, reason = reference(c, raw_dir=tmp_path)
    assert ref is None and reason == "invalid_correlated_archived_raw"


@pytest.mark.parametrize(("seen","cap","verdict"),[
    ((2,0,0,2,18,0),2,"count_or_volume_mismatch"),
    ((3,0,0,2,17,1),9,"matched_distinct_totals_but_duplicate_rows"),
    ((3,0,0,2,17,1),2,"unverified_row_cap"),
    ((2,1,0,2,17,0),2,"unverified_invalid_or_unclear_rows"),
    ((2,0,1,2,17,0),2,"unverified_invalid_or_unclear_rows"),
    ((2,0,0,2,17.5,0),2,"unverified_invalid_db_aggregate"),
    ((2,0,0,1,17,0),2,"count_or_volume_mismatch"),
])
def test_does_not_report_good_match_when_quality_volume_or_count_differs(seen,cap,verdict):
    assert classify(Reference(2,17,("x",)),seen,cap)["verdict"]==verdict


def test_candidates_merge_legacy_and_ledger_only_in_key_order():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE official_symbols (d TEXT,i TEXT,symbol TEXT,status TEXT,PRIMARY KEY(d,i));
    CREATE TABLE jobs (d TEXT,i TEXT,sym TEXT,count INTEGER,volume INTEGER,status TEXT,message TEXT,PRIMARY KEY(d,i));
    """)
    c.executemany("insert into official_symbols values (?,?,?,?)", [
        (D,C,"A","present"),(D,"7","B","present"),(D,"8","Q","eligible"),(D,"10","Z","present"),(D2,"6","C","present"),
    ])
    c.executemany("insert into jobs values (?,?,?,?,?,?,?)", [
        (D,C,"A",2,17,"present",""),(D,"9","D",5,22,"present",""),(D,"8","E",3,11,"queued",""),(D,"10","Z",5,9,"inserted",""),
    ])
    selected = choose_candidates(c,D,D,(D,""),2)
    assert [(r.ins_code,r.summary_volume) for r in selected] == [(C,17),("7",None)]
    assert [r.ins_code for r in choose_candidates(c,D,D,(D,"7"),2)]==["9"]
    with pytest.raises(sqlite3.OperationalError,match="readonly"):
        c.execute("delete from jobs")


def test_resume_binding_and_order_and_torn_line():
    header = {"kind":"test","start":D,"end":D,"db_check":False}
    records = json.dumps(header)+"\n"+json.dumps({"kind":"instrument_day","day":D,"insCode":C})+"\n"
    assert _resume(io.StringIO(records),header)==(D,C)
    with pytest.raises(ValueError,match="different_run"):
        _resume(io.StringIO(records),dict(header,db_check=True))
    with pytest.raises(ValueError,match="torn"):
        _resume(io.StringIO(records[:-1]),header)




def test_aggregation_exact_scope_and_active_distinct_semantics():
    from scripts.audit_legacy_tsetmc_present_sessions import _SQL

    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS public")
    db.execute(
        'CREATE TABLE public.brsapi_intraday_trades'
        '(gregorian_date text, ins_id text, "row" integer, "time" text, volume integer, price integer, canceled boolean)'
    )
    db.executemany('INSERT INTO public.brsapi_intraday_trades VALUES (?,?,?,?,?,?,?)', [
        (D,C,1,"09:30:00",10,100,0),
        (D,C,1,"09:30:00",10,100,0),
        (D,C,2,"09:31:00",7,100,0),
        (D,C,3,"09:32:00",1000,100,1),
        (D2,C,1,"09:30:00",999,100,0),
        (D,"34144395039913459",1,"09:30:00",999,100,0),
    ])
    # Execute the otherwise portable aggregation syntax against an isolated SQLite
    # fixture. Live PostgreSQL-only casting and transaction guards are separate.
    compiled = _SQL.replace("price::text", "cast(price as text)").replace("%s","?")
    result = db.execute(compiled,(D,C,100)).fetchone()
    assert result == (4,0,0,2,17,1)
    assert classify(Reference(2,17,()),result,100)["verdict"]=="matched_distinct_totals_but_duplicate_rows"
    result = db.execute(compiled,(D,C,3)).fetchone()
    assert classify(Reference(2,17,()),result,2)["verdict"]=="unverified_row_cap"



def _retained_daily(tmp_path, rows, stamp="2026-12-08T11:17:00+00:00"):
    from scripts.audit_legacy_tsetmc_present_sessions import DailyCapture

    data = json.dumps({"closingPriceDaily": rows}).encode()
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / f"{C}.{digest}.json.gz").write_bytes(gzip.compress(data))
    return DailyCapture(tmp_path, stamp, digest)


def test_retained_daily_series_provides_controls_for_preexisting_id(tmp_path):
    row = {"insCode": C, "dEven": 20261206, "zTotTran": 2, "qTotTran5J": 17}
    capture = _retained_daily(tmp_path, [row])
    result = audit_one(_candidate(), daily_capture=capture)
    assert result["official_count"] == 2 and result["official_volume"] == 17
    assert result["verdict"] == "official_controls_found_db_not_checked"
    conflict = replace(_candidate(), summary_count=2, summary_volume=18)
    assert audit_one(conflict, daily_capture=capture)["verdict"] == "conflicting_official_controls"


@pytest.mark.parametrize(("rows", "stamp", "verdict"), [
    (
        [{"insCode": "123", "dEven": 20261206, "zTotTran": 2, "qTotTran5J": 17}],
        "2026-12-08T11:17:00+00:00", "invalid_retained_instrument_daily",
    ),
    (
        [{"insCode": C, "dEven": 20261206, "zTotTran": 2, "qTotTran5J": 17}] * 2,
        "2026-12-08T11:17:00+00:00", "invalid_retained_instrument_daily",
    ),
    (
        [{"insCode": C, "dEven": 20261206, "zTotTran": 2, "qTotTran5J": 17}],
        "2026-12-05T22:00:00+00:00", "no_independent_official_controls",
    ),
])
def test_retained_daily_requires_exact_identity_unique_dates_and_completed_session(tmp_path, rows, stamp, verdict):
    capture = _retained_daily(tmp_path, rows, stamp)
    assert audit_one(_candidate(), daily_capture=capture)["verdict"] == verdict



@pytest.mark.parametrize(("count", "volume", "verdict"), [
    (2.0, 17.0, "official_controls_found_db_not_checked"),
    ("2.000", "17.0000", "official_controls_found_db_not_checked"),
    (2.001, 17.0, "invalid_retained_instrument_daily"),
    (2.0, "Infinity", "invalid_retained_instrument_daily"),
])
def test_retained_daily_preserves_exact_decimal_aggregate_controls(tmp_path, count, volume, verdict):
    row = {"insCode": C, "dEven": 20261206, "zTotTran": count, "qTotTran5J": volume}
    capture = _retained_daily(tmp_path, [row])
    assert audit_one(_candidate(), daily_capture=capture)["verdict"] == verdict

