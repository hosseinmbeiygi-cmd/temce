from __future__ import annotations

import pytest

from services.codal_projection_plan import CanonicalFiling, VerifiedOfficialFiling, assess_projection


def item(archive_id: int = 41) -> VerifiedOfficialFiling:
    return VerifiedOfficialFiling(archive_id, "Example==", "000123", "00077")


def test_preserves_existing_public_identifier() -> None:
    existing = CanonicalFiling("existing-bookmark", "Example==", "000123", "00077")
    assert assess_projection(item(), [existing]).canonical_id == "existing-bookmark"
    assert assess_projection(item(), [existing]).status == "matched"


def test_absence_is_not_an_insert_or_a_guessed_id() -> None:
    decision = assess_projection(item(), [CanonicalFiling("other", "Other==", "000123", "88")])
    assert (decision.status, decision.canonical_id) == ("unmatched", None)


@pytest.mark.parametrize(
    "rows",
    [
        [CanonicalFiling("a", "Example==", "123", "00077")],
        [CanonicalFiling("a", "Example==", "000123", "77")],
        [CanonicalFiling("a", "Other==", "000123", "00077")],
        [
            CanonicalFiling("a", "Example==", "000123", "00077"),
            CanonicalFiling("b", "Example==", "000123", "00077"),
        ],
        [
            CanonicalFiling("a", "Example==", "000123", None),
            CanonicalFiling("b", "Example==", "00123", None),
        ],
    ],
)
def test_conflicts_never_choose_a_public_id(rows: list[CanonicalFiling]) -> None:
    result = assess_projection(item(), rows)
    assert (result.status, result.canonical_id) == ("conflict", None)


def test_tracing_can_be_missing_on_single_exact_canonical_match() -> None:
    row = CanonicalFiling("existing-bookmark", "Example==", "000123", None)
    assert assess_projection(item(), [row]).canonical_id == "existing-bookmark"


@pytest.mark.parametrize(
    "bad",
    [
        VerifiedOfficialFiling(0, "Example==", "000123", "00077"),
        VerifiedOfficialFiling(True, "Example==", "000123", "00077"),
        VerifiedOfficialFiling(41, " Example==", "000123", "00077"),
        VerifiedOfficialFiling(41, "Example==", "", "00077"),
        VerifiedOfficialFiling(41, "Example==", "000123", ""),
    ],
)
def test_incomplete_or_noncanonical_proof_is_rejected(bad: VerifiedOfficialFiling) -> None:
    with pytest.raises(ValueError):
        assess_projection(bad, [])
