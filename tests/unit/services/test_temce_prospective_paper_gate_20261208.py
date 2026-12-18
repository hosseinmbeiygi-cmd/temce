"""Fixture-only tests; never emit a real result or touch a provider."""
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta

import pytest

from scripts.temce_prospective_paper_gate_20261208 import CODES, MODEL_SHA, evaluate, evidence_key


def stamp(d,h):
    return datetime(d.year,d.month,d.day,h,tzinfo=UTC).isoformat()


def rehash(payload):
    head = "0"*64
    for row in payload["session_rows"]:
        row["previous_head"] = head
        row["head"] = head = evidence_key(row)


def proof():
    s0=date(2026,12,9)
    dates=[s0+timedelta(days=i) for i in range(120)]
    h = "a"*64
    session_rows=[]
    labels=[]
    for i,d in enumerate(dates):
        rows={}
        for c in CODES:
            y=i%2
            rows[c]={"probability":.80 if y else .20,
                     "latest_feature_at":stamp(d-timedelta(days=1),12),
                     "feature_archive_sha256":h}
            if i+5 < len(dates):
                labels.append({"decision_session":d.isoformat(),"outcome_session":dates[i+5].isoformat(),
                               "ins_code":c,"direction_up":y,"official_pair_sha256":h})
        session_rows.append({
            "session":d.isoformat(),"official_session_sha256":h,"premarket_receipt_sha256":h,
            "replay_receipt_sha256":h,"first_independent_receipt_at":stamp(d,3),
            "first_executable_open_at":stamp(d,5),"signals":rows,
            "base":{"candidate_open_exposure":.7,"matched_open_exposure":.7,
                    "net_returns":{"candidate":.002,"passive_matched":.001,"momentum":.0011},
                    "candidate_fills":1},
            "stress":{"candidate_open_exposure":.65,"matched_open_exposure":.65,
                      "net_returns":{"candidate":.0015,"passive_matched":.001,"momentum":.0011},
                      "candidate_fills":1}})
    result={"candidate_sha256":MODEL_SHA,"cohort":list(CODES),"calendar_archive_sha256":h,
            "replay_manifest_sha256":h,"session_rows":session_rows,"labels":labels}
    rehash(result)
    return result


CLOCK=datetime(2027,8,1,tzinfo=UTC)


def test_positive_paper_metrics_still_do_not_authorize_production_or_attest_tape():
    res=evaluate(proof(),now=CLOCK)
    assert res["status"]=="paper_thresholds_met_external_attestation_required"
    assert res["production_promotion"] is False
    assert res["transcript_timestamp_and_source_match_independently_verified"] is False
    assert res["classification"]["auc"] == 1
    assert all(res["paper_checks"].values())


def test_beats_cash_but_not_equal_exposure_passive_does_not_pass():
    payload=proof()
    for row in payload["session_rows"]:
        row["base"]["net_returns"]["passive_matched"] = .003
    rehash(payload)
    out=evaluate(payload,now=CLOCK)
    assert out["status"]=="paper_thresholds_not_met"
    assert out["paper_checks"]["base_passive_advantage_ci_positive"] is False


@pytest.mark.parametrize(("field","value","error"),(
    ("session","2026-12-07","nonchronological session"),
    ("first_independent_receipt_at","2026-12-09T05:00:00+00:00","before the dated open"),
))
def test_old_or_post_open_evidence_not_allowed(field,value,error):
    payload=proof()
    payload["session_rows"][0][field]=value
    rehash(payload)
    with pytest.raises(ValueError,match=error):
        evaluate(payload,now=CLOCK)


def test_changed_returns_break_receipt_chain():
    payload=proof()
    payload["session_rows"][9]["base"]["net_returns"]["candidate"]=.3
    with pytest.raises(ValueError,match="chain mismatch"):
        evaluate(payload,now=CLOCK)


def test_mismatched_exposure_or_duplicate_label_fail_closed():
    original=proof()
    payload=deepcopy(original)
    payload["session_rows"][5]["base"]["matched_open_exposure"] = .6
    rehash(payload)
    with pytest.raises(ValueError,match="exposure mismatch"):
        evaluate(payload,now=CLOCK)
    original["labels"].append(deepcopy(original["labels"][-1]))
    with pytest.raises(ValueError,match="duplicate label"):
        evaluate(original,now=CLOCK)


def test_no_early_look_or_incomplete_calendars():
    payload=proof()
    payload["session_rows"].pop()
    with pytest.raises(ValueError,match="exactly the first 120"):
        evaluate(payload,now=CLOCK)

