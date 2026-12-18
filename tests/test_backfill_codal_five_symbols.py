from datetime import date
import json

import pytest

from scripts import backfill_codal_five_symbols as focus


START = date(2023, 12, 9)
END = date(2026, 12, 9)
SCOPE = [(code, ticker, "Issuer "+code) for code, ticker in focus.FIVE.items()]


def letter(trace, ticker, issuer):
    return {"TracingNo": trace, "Symbol": ticker, "CompanyName": issuer,
            "PublishDateTime": focus.public.jalali(END)+" 11:00:00",
            "Url": "/Reports/Decision.aspx?sample=1"}


def response(letters=(), total=None, pages=None, challenge=False):
    return json.dumps({"IsAttacker": challenge, "Letters": list(letters),
                       "Total": len(letters) if total is None else total,
                       "Page": 1 if pages is None else pages}).encode()


def test_scope_and_budget_resume(tmp_path):
    archive = focus.connect(tmp_path/"five.sqlite")
    shared = focus.public.connect(tmp_path/"all.sqlite")
    seen = []

    def fake(start, end, page, *, ticker):
        seen.append((start, end, page, ticker))
        code, _, issuer = next(ident for ident in SCOPE if ident[1] == ticker)
        return response([letter(1, ticker, issuer), letter(2, ticker, issuer+" other"),
                         letter(3, ticker+"2", issuer)])
    with pytest.raises(focus.public.RequestBudget):
        focus.run(archive, shared, START, END, SCOPE, budget=3, fetch_page=fake)
    focus.run(archive, shared, START, END, SCOPE, budget=2, fetch_page=fake)
    assert seen == [(START, END, 1, t) for _, t, _ in SCOPE]
    assert archive.execute("SELECT COUNT(*) FROM notices").fetchone() == (5,)
    assert archive.execute("SELECT SUM(held) FROM captured_pages").fetchone() == (10,)
    assert shared.execute("SELECT COUNT(*) FROM disclosures").fetchone() == (0,)
    assert shared.execute("SELECT COUNT(*) FROM raw_pages").fetchone() == (0,)


@pytest.mark.parametrize(("failure", "key"), [
    (focus.public.RateLimited("120"), "retry_not_before"),
    (response(challenge=True), "manual_review"),
])
def test_shared_guard(tmp_path, failure, key):
    archive = focus.connect(tmp_path/"five.sqlite")
    shared = focus.public.connect(tmp_path/"all.sqlite")
    calls = []
    def mock(*args, **kwargs):
        calls.append(args)
        if isinstance(failure, Exception):
            raise failure
        return failure
    with pytest.raises(focus.public.StopArchive):
        focus.run(archive, shared, START, END, SCOPE, fetch_page=mock)
    assert shared.execute("SELECT value FROM crawl_control WHERE key=?", (key,)).fetchone()
    with pytest.raises(focus.public.StopArchive, match="Shared Codal archive is on hold"):
        focus.run(archive, shared, START, END, SCOPE, fetch_page=mock)
    assert len(calls) == 1
    assert archive.execute("SELECT COUNT(*) FROM captured_pages").fetchone() == (0,)


def test_atomic_duplicate_rejection(tmp_path):
    archive = focus.connect(tmp_path/"five.sqlite")
    shared = focus.public.connect(tmp_path/"all.sqlite")
    _, ticker, issuer = SCOPE[0]
    body = response([letter(1, ticker, issuer), letter(1, ticker, issuer)])
    with pytest.raises(focus.public.StopArchive, match="Inconsistent focused pagination"):
        focus.run(archive, shared, START, END, SCOPE, fetch_page=lambda *a, **k: body)
    assert archive.execute("SELECT COUNT(*) FROM notices").fetchone() == (0,)
    assert archive.execute("SELECT DISTINCT next_page FROM scope").fetchall() == [(1,)]


def test_valid_range_and_boundaries():
    assert focus.valid_range(START, END, END)
    assert not focus.valid_range(date(2023, 12, 8), END, END)
    assert not focus.valid_range(START, END, date(2026, 12, 8))
    assert focus.canonical("\u064a\u0643\u200c \u064a\u0643") == "\u06cc\u06a9 \u06cc\u06a9"
