from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from brsapi.services.sync_service import BrsApiSyncService, SyncReport
from services.instrument_master_sync import (
    attach_existing_canonical_refs,
    attach_existing_instrument_ids,
    prepare_instrument_master_rows,
    resolve_unique_instrument_refs,
)


def test_master_sync_uses_latest_provider_record_without_merging_snapshots() -> None:
    rows, quarantined = prepare_instrument_master_rows(
        [
            {
                "id": 1,
                "ins_id": "BR-1",
                "symbol": "قدیمی",
                "isin": "IR-1",
                "market": "بورس",
                "fetched_at": datetime(2026, 1, 1, tzinfo=UTC),
            },
            {
                "id": 2,
                "ins_id": "BR-1",
                "symbol": "جدید",
                "isin": "IR-1",
                "market": "بورس",
                "fetched_at": datetime(2026, 1, 2, tzinfo=UTC),
            },
        ]
    )

    assert quarantined == []
    assert len(rows) == 1
    assert rows[0]["id"] == "BR-1"
    assert rows[0]["l18"] == "جدید"
    assert rows[0]["metadata_json"]["source_row_id"] == 2
    assert "l18" in rows[0]["metadata_json"]["conflicting_fields"]
    assert rows[0]["source_updated_at"].tzinfo is None


def test_master_sync_quarantines_rows_without_provider_identity() -> None:
    rows, quarantined = prepare_instrument_master_rows(
        [{"id": 10, "ins_id": None, "symbol": "بدون شناسه"}]
    )

    assert rows == []
    assert quarantined == [{"source_row_id": 10, "reason": "missing_ins_id_or_symbol"}]


def test_master_sync_marks_missing_contract_fields_partial_without_guessing() -> None:
    rows, quarantined = prepare_instrument_master_rows(
        [{"id": 11, "ins_id": "BR-11", "symbol": "نماد", "isin": None}]
    )

    assert quarantined == []
    assert rows[0]["completeness_status"] == "partial"
    assert rows[0]["isin"] is None


def test_snapshot_identity_attachment_uses_only_exact_provider_ids() -> None:
    records = [
        {"ins_id": "BR-1", "symbol": "نماد اول"},
        {"ins_id": "BR-2", "symbol": "نماد دوم"},
        {"ins_id": "", "symbol": "نماد بدون شناسه"},
    ]

    attached = attach_existing_instrument_ids(records, {"BR-1"})

    assert attached[0]["instrument_id"] == "BR-1"
    assert "instrument_id" not in attached[1]
    assert "instrument_id" not in attached[2]


def test_snapshot_identity_attachment_does_not_overwrite_existing_link() -> None:
    records = [{"ins_id": "BR-1", "instrument_id": "legacy-1"}]

    attach_existing_instrument_ids(records, {"BR-1"})

    assert records[0]["instrument_id"] == "legacy-1"


def test_snapshot_identity_attachment_maps_provider_alias_to_canonical_id() -> None:
    records = [{"ins_id": "BR-1", "symbol": "نماد"}]

    attach_existing_canonical_refs(
        records,
        [{"id": "MASTER-1", "brsapi_id": "BR-1"}],
    )

    assert records[0]["instrument_id"] == "MASTER-1"


def test_codal_refs_use_exact_provider_id_and_reject_ambiguous_symbol() -> None:
    refs = resolve_unique_instrument_refs(
        symbols=["X", "Y", "Z"],
        provider_ids_by_symbol={"X": {"P-2"}, "Y": set(), "Z": {"P-9"}},
        master_rows=[
            {"id": "M-1", "l18": "X", "brsapi_id": "P-1"},
            {"id": "M-2", "l18": "X", "brsapi_id": "P-2"},
            {"id": "M-3", "l18": "Y", "brsapi_id": "P-3"},
        ],
    )

    assert refs == {"X": ("P-2", "M-2"), "Y": ("P-3", "M-3")}


@pytest.mark.asyncio
async def test_snapshot_sync_resolves_existing_master_rows_without_symbol_guessing() -> None:
    class _ScalarResult:
        def mappings(self):
            return self

        def all(self):
            return [{"id": "BR-1", "brsapi_id": "BR-1"}]

    class _Session:
        async def execute(self, statement):
            assert "instrument_master" in str(statement)
            return _ScalarResult()

    service = BrsApiSyncService()
    records = [
        {"ins_id": "BR-1", "symbol": "نماد اول"},
        {"ins_id": "BR-2", "symbol": "نماد اول"},
    ]

    await service._attach_existing_master_ids(_Session(), records)

    assert records[0]["instrument_id"] == "BR-1"
    assert "instrument_id" not in records[1]


@pytest.mark.asyncio
async def test_snapshot_sync_resolves_brsapi_alias_to_master_primary_key() -> None:
    class _Result:
        def mappings(self):
            return self

        def all(self):
            return [{"id": "MASTER-1", "brsapi_id": "BR-1"}]

    class _Session:
        async def execute(self, statement):
            assert "brsapi_id" in str(statement)
            return _Result()

    records = [{"ins_id": "BR-1", "symbol": "نماد"}]

    await BrsApiSyncService()._attach_existing_master_ids(_Session(), records)

    assert records[0]["instrument_id"] == "MASTER-1"


@pytest.mark.asyncio
async def test_codal_sync_never_copies_legacy_instrument_ids() -> None:
    class _SnapshotResult:
        def __iter__(self):
            return iter([SimpleNamespace(symbol="X", ins_id="P-2")])

    class _MasterResult:
        def mappings(self):
            return self

        def all(self):
            return [
                {"id": "M-1", "l18": "X", "brsapi_id": "P-1"},
                {"id": "M-2", "l18": "X", "brsapi_id": "P-2"},
                {"id": "M-3", "l18": "Y", "brsapi_id": "P-3"},
            ]

    class _Session:
        def __init__(self):
            self.calls = 0

        async def execute(self, statement):
            self.calls += 1
            if self.calls == 1:
                return _SnapshotResult()
            assert "instrument_master" in str(statement)
            assert '"instruments"' not in str(statement)
            return _MasterResult()

    records = [{"symbol": "X"}, {"symbol": "Y"}, {"symbol": "UNKNOWN"}]
    result = await BrsApiSyncService()._attach_codal_instrument_refs(_Session(), records)

    assert result[0]["ins_id"] == "P-2"
    assert result[0]["instrument_id"] == "M-2"
    assert result[1]["ins_id"] == "P-3"
    assert result[1]["instrument_id"] == "M-3"
    assert result[2]["ins_id"] is None
    assert result[2]["instrument_id"] is None


@pytest.mark.asyncio
async def test_symbol_detail_sync_refreshes_canonical_instrument_master(monkeypatch) -> None:
    service = BrsApiSyncService()
    service._lookup_ins_id = AsyncMock(return_value=None)
    service.sync = AsyncMock(
        return_value=SyncReport(
            endpoint="/Tsetmc/Symbol.php",
            success=True,
            items_count=1,
        )
    )
    master_sync = AsyncMock(return_value={"prepared_rows": 1, "quarantined_rows": 0})
    monkeypatch.setattr(
        "repositories.instrument_master_repository.sync_instrument_master_from_symbol_details",
        master_sync,
    )

    report = await service.sync_symbol_detail(object(), "فملی")

    assert report.success is True
    master_sync.assert_awaited_once()
    assert master_sync.await_args.kwargs["symbols"] == ["فملی"]
