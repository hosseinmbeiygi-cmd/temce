"""Safety contract for a provider-free, read-only Codal projection preview."""

from dataclasses import asdict
from datetime import date
from importlib import import_module

import pytest

from services.codal_import_receipt import bind_inserted_rows
from services.codal_projection_plan import CanonicalFiling, VerifiedOfficialFiling


def _preview(requested, receipts, lookup):
    module = import_module("services.codal_verified_projection_preview")
    return module.preview_verified_projection(requested, receipts, lookup)


def _receipt(archive_id=17, serial="ExactAA", instrument="0000001234", tracking="Track4"):
    return VerifiedOfficialFiling(archive_id, serial, instrument, tracking)


def test_uses_only_requested_exact_ids_and_projects_no_receipt_fields():
    day = date(2026, 12, 6)
    receipts = bind_inserted_rows(
        [
            {"tracing_no": "Track4", "instrument_id": "0000001234", "gregorian_date": day,
             "content_hash": "a" * 64, "serial": "ExactAA"},
            {"tracing_no": "Track8", "instrument_id": "instrument-B", "gregorian_date": day,
             "content_hash": "b" * 64, "serial": "ExactBB"},
            {"tracing_no": "Track9", "instrument_id": "instrument-C", "gregorian_date": day,
             "content_hash": "c" * 64, "serial": "ExactCC"},
        ],
        [
            (19, "Track9", "instrument-C", day, "c" * 64),
            (17, "Track4", "0000001234", day, "a" * 64),
            (18, "Track8", "instrument-B", day, "b" * 64),
        ],
    )
    calls = []
    rows = [CanonicalFiling("000-existing", "ExactAA", "0000001234", "Track4")]

    def lookup(serial, tracking):
        calls.append((serial, tracking))
        return (row for row in rows if row.serial == serial or row.tracking == tracking)

    result = _preview([18, 12, 17], receipts, lookup)
    assert calls == [("ExactBB", "Track8"), ("ExactAA", "Track4")]
    assert [asdict(item) for item in result] == [
        {"archive_id": 18, "status": "unmatched", "canonical_id": None},
        {"archive_id": 12, "status": "absent_receipt", "canonical_id": None},
        {"archive_id": 17, "status": "matched", "canonical_id": "000-existing"},
    ]


def test_tracking_only_conflict_is_not_hidden_behind_serial_match():
    rows = (
        CanonicalFiling("public-a", "ExactAA", "0000001234", "Track4"),
        CanonicalFiling("public-b", "ExactBB", "0000001234", "Track4"),
    )
    result = _preview([17], [_receipt()], lambda serial, tracking: rows)
    assert result[0].status == "conflict"
    assert result[0].canonical_id is None


@pytest.mark.parametrize("archive_ids", [
    [True], [0], [-1], [2**63], [17, 17], range(1, 102), "17", iter([17]),
])
def test_invalid_or_unbounded_request_never_invokes_candidate_callback(archive_ids):
    calls = []
    with pytest.raises(ValueError):
        _preview(archive_ids, [_receipt()], lambda *args: calls.append(args))
    assert not calls


@pytest.mark.parametrize("receipts", [
    lambda: [{"archive_id": 17, "serial": "ExactAA", "instrument_id": "0000001234", "tracking": "Track4"}],
    lambda: [_receipt(), _receipt(18, tracking="")],
    lambda: [_receipt(), _receipt(2**63)],
    lambda: [_receipt(), _receipt()],
    lambda: [_receipt(i + 10) for i in range(101)],
])
def test_entire_receipt_batch_is_prevalidated_before_lookup(receipts):
    calls = []
    with pytest.raises(ValueError):
        _preview([17], receipts(), lambda *args: calls.append(args))
    assert not calls


@pytest.mark.parametrize("conflicting", [
    lambda: _receipt(18, "ExactAA", "instrument-B", "Track8"),
    lambda: _receipt(18, "ExactBB", "instrument-B", "Track4"),
])
def test_conflicting_receipt_keys_are_held_even_when_the_other_id_is_out_of_scope(conflicting):
    calls = []
    result = _preview([17], [_receipt(), conflicting()], lambda *args: calls.append(args))
    assert result[0].status == "conflict"
    assert result[0].canonical_id is None
    assert not calls


def test_more_than_candidate_limit_is_conflict_not_a_truncated_match():
    yielded = 0

    def many():
        nonlocal yielded
        while True:
            yielded += 1
            yield CanonicalFiling("public-live", "ExactAA", "0000001234", "Track4")
            if yielded > 101:
                raise AssertionError("preview read too many candidates")

    result = _preview([17], [_receipt()], lambda *_: many())
    assert yielded == 101
    assert result[0].status == "conflict"
    assert result[0].canonical_id is None


@pytest.mark.parametrize("returns", [
    [CanonicalFiling("unrelated", "ExactZZ", "instrument-Z", None)],
    [CanonicalFiling("0", "ExactAA", "0000001234", "Track4")],
    [{"canonical_id": "public-a", "serial": "ExactAA", "instrument_id": "0000001234", "tracking": "Track4"}],
])
def test_callback_contract_violations_fail_closed(returns):
    result = _preview([17], [_receipt()], lambda *_: returns)
    assert result[0].status == "conflict"
    assert result[0].canonical_id is None


def test_lookup_error_does_not_leak_private_data_or_guess_a_match():
    def lookup(serial, tracking):
        if serial == "ExactAA":
            raise RuntimeError("synthetic private upstream details")
        return [CanonicalFiling("remaining-id", serial, "instrument-B", tracking)]

    preview = _preview([17, 18], [_receipt(), _receipt(18, "ExactBB", "instrument-B", "Track8")], lookup)
    assert [row.status for row in preview] == ["lookup_failed", "matched"]
    assert "private" not in repr(preview)
    assert preview[0].canonical_id is None
    assert preview[1].canonical_id == "remaining-id"


def test_same_public_id_claimed_by_two_disjoint_receipts_is_ambiguous():
    receipt_a = _receipt()
    receipt_b = _receipt(18, "ExactBB", "instrument-B", "Track8")
    instruments = {receipt_a.serial: receipt_a.instrument_id, receipt_b.serial: receipt_b.instrument_id}
    result = _preview(
        [17, 18], [receipt_a, receipt_b],
        lambda serial, tracking: [CanonicalFiling("same-public-id", serial, instruments[serial], tracking)],
    )
    assert [item.status for item in result] == ["conflict", "conflict"]
    assert all(item.canonical_id is None for item in result)

