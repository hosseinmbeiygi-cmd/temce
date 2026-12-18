from collections import Counter
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from scripts import screener_qa_5000 as qa


def test_corpus_is_reproducible_and_has_distinct_criteria():
    first, second = qa.corpus(), qa.corpus()
    assert first == second and len(first) == 5000
    assert len({q["question"] for q in first}) == 5000
    assert {q["group"] for q in first} == {"single", "pair", "range"}
    assert Counter(q["logic"] for q in first)["or"] > 1000
    assert len({f["field"] for q in first for f in q["filters"]}) == 14


@pytest.mark.asyncio
async def test_real_screener_chat_route_parses_filter_only_corpus(monkeypatch, tmp_path: Path):
    from apps.api.endpoints import stock_assistant
    from services import query_logger

    class ReadOnlyData:
        async def get_enriched_snapshots(self, **kwargs):
            return []

        async def get_latest_snapshots(self, **kwargs):
            return []

    monkeypatch.setattr(query_logger, "_LOG_DIR", tmp_path)
    monkeypatch.setattr(query_logger, "_LOG_FILE", tmp_path / "queries.jsonl")
    app = FastAPI()
    app.include_router(stock_assistant.router, prefix="/api/v1/stock-assistant")
    app.dependency_overrides[stock_assistant.get_brsapi_query_service] = ReadOnlyData
    cases = qa.corpus()
    representative_cases = [next(q for q in cases if q["group"] == group and q["logic"] == logic)
                            for group, logic in (("single", "and"), ("range", "and"), ("pair", "and"), ("pair", "or"))]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        for case in representative_cases:
            response = await client.post(qa.CHAT_PATH, json={"message": case["question"]})
            assert response.status_code == 200
            assert qa.check_chat(case, response.json()) == []


def test_wrong_logic_and_missing_field_detection():
    case = {"logic": "or", "filters": [
        {"field": "rsi", "operator": "gt", "value": 40},
        {"field": "eps", "operator": "lt", "value": 30},
    ]}
    response = {"success": True, "data": {"type": "screener", "text": "test", "data": {
        "filters": case["filters"][:1], "filter_logic": "and",
    }}}
    assert qa.check_chat(case, response) == ["filter_criteria_mismatch", "filter_logic_mismatch"]
    rows = {"success": True, "data": {"items": [{"symbol": "a", "rsi": 20, "eps": 40},
                                             {"symbol": "b", "rsi": None, "eps": 40}],
                                    "total": 2, "applied_filters": case["filters"]}}
    assert qa.check_rows(case, rows) == {"issues": ["returned_row_violates_filter"], "checked": 1, "unverifiable": 1}


def test_resume_skips_unfinished_calls_and_stops_on_provider_limit(monkeypatch, tmp_path):
    cases = qa.corpus()[:4]
    cx = qa.opened(tmp_path)
    with cx:
        cx.execute("INSERT INTO answer(id,started_at,status) VALUES (?,?,'reserved')", (cases[0]["id"], "test"))
    mock_responses = iter([
        (200, {"success": True, "data": {"text": "test", "type": "screener", "data": {
            "filters": cases[1]["filters"], "filter_logic": cases[1]["logic"]}}}, None),
        (429, {"success": False}, None),
    ])
    actual = []

    def mock_request(base, path, payload, timeout, token):
        assert path == qa.CHAT_PATH
        actual.append(payload["message"])
        return next(mock_responses)

    monkeypatch.setattr(qa, "request", mock_request)
    monkeypatch.setattr(qa.time, "sleep", lambda _: None)
    assert qa.run_cases(cx, cases, "http://127.0.0.1:8000", 4, 2.5, 8, False, None) == 2
    assert actual == [cases[1]["question"], cases[2]["question"]]
    assert dict(cx.execute("SELECT id,status FROM answer")) == {cases[0]["id"]: "reserved",
                                                                  cases[1]["id"]: "answered",
                                                                  cases[2]["id"]: "stopped_on_error"}
    assert qa.summarize(cx, tmp_path / "summary.json")["unattempted"] == 4997
    with pytest.raises(ValueError, match="rate-limit"):
        qa.run_cases(cx, cases, "http://127.0.0.1:8000", 4, 2.5, 8, False, None)
    assert len(actual) == 2
    cx.close()


def test_no_external_origin_or_credentials_in_body():
    for base in ("https://127.0.0.1:8080", "http://example.com:8080", "http://user@localhost:8080",
                 "http://localhost:8080/foo", "http://localhost:8080?key=abc"):
        with pytest.raises(ValueError):
            qa.readonly_local(base)
    assert qa.readonly_local("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert qa.redact({"url": "https://example.com/?key=secretdemo&z=1", "token": "abc"}) == {
        "url": "https://example.com/?key=[REDACTED]&z=1", "token": "[REDACTED]"}

def test_runner_records_real_chat_and_real_filter_in_separate_fields(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from apps.api.endpoints import screener_v2, stock_assistant
    from services import query_logger

    class StubData:
        async def get_latest_snapshots(self, **kwargs):
            return []

    async def market_fixture(limit):
        return ([{"symbol": "FIX", "name": "Synthetic sample", "market": "TSE"}],
                [{"symbol": "FIX", "close": 150.0, "last_price": 151.0,
                  "price_high": 152.0, "price_low": 148.0, "volume": 500_000,
                  "value": 75_000_000}], {})

    monkeypatch.setattr(query_logger, "_LOG_DIR", tmp_path)
    monkeypatch.setattr(query_logger, "_LOG_FILE", tmp_path / "synthetic_query_logs.jsonl")
    monkeypatch.setattr(screener_v2, "_fetch_v2_market_data", market_fixture)
    monkeypatch.setattr(screener_v2, "_CACHE", {})
    monkeypatch.setattr(screener_v2, "_check_rate_limit", lambda _: True)
    monkeypatch.setattr(qa.time, "sleep", lambda _: None)
    app = FastAPI()
    app.include_router(stock_assistant.router, prefix="/api/v1/stock-assistant")
    app.include_router(screener_v2.router, prefix="/api/v1/screener-v2")
    app.dependency_overrides[stock_assistant.get_brsapi_query_service] = StubData
    case = {"id": "SMOKE", "question": "فیلتر نمادها بر اساس این معیار: price>100", "logic": "and",
            "filters": [{"field": "last_price", "operator": "gt", "value": 100}]}
    with TestClient(app) as client, qa.opened(tmp_path) as cx:
        def offline_asgi_adapter(base, path, payload, timeout, token):
            r = client.post(path, json=payload)
            return r.status_code, r.json(), None

        monkeypatch.setattr(qa, "request", offline_asgi_adapter)
        assert qa.run_cases(cx, [case], "http://127.0.0.1:8000", 1, 2.5, 10, True, None) == 1
        status, chat, criteria, rows, checks = cx.execute(
            "SELECT status,response,check_json,filter_response,filter_check_json FROM answer"
        ).fetchone()
    assert status == "answered"
    assert qa.json.loads(chat)["data"]["data"]["symbols"] == []
    assert qa.json.loads(criteria) == []
    assert qa.json.loads(rows)["data"]["items"][0]["symbol"] == "FIX"
    assert qa.json.loads(checks) == {"issues": [], "checked": 1, "unverifiable": 0}


def test_every_corpus_question_matches_the_real_nlu():
    from services.single_symbol_report import explicit_analysis_symbol
    from services.unified_assistant_service import _detect_filter_logic, _extract_screener_filters, detect_intent

    mismatches = []
    for case in qa.corpus():
        question = case["question"]
        if (explicit_analysis_symbol(question) or detect_intent(question)[0] != "screener"
                or qa.signature(_extract_screener_filters(question)) != qa.signature(case["filters"])
                or _detect_filter_logic(question) != case["logic"]):
            mismatches.append(case["id"])
    assert not mismatches, f"Failed {len(mismatches)} cases; first: {mismatches[:12]}"


@pytest.mark.parametrize("question,expected1,expected2", [
    ("فولاد با خودرو", "فولاد", "خودرو"),
    ("مقایسه فولاد با خودرو", "فولاد", "خودرو"),
    ("مقایسه فولاد و خودرو", "فولاد", "خودرو"),
])
def test_true_comparisons_remain_supported(question, expected1, expected2):
    from services.unified_assistant_service import detect_intent

    assert detect_intent(question) == ("compare", {"symbol1": expected1, "symbol2": expected2})


@pytest.mark.parametrize("question", [
    "غربالگر هوشمند: RSI<35",
    "غربالگری بازار: RSI<35",
    "فیلتر سهام با RSI<35",
])
def test_filter_phrases_are_not_comparisons(question):
    from services.unified_assistant_service import detect_intent

    assert detect_intent(question)[0] == "screener"


def test_explicit_pe_range_replaces_only_the_implicit_default():
    from services.unified_assistant_service import _extract_screener_filters

    actual = qa.signature(_extract_screener_filters("فیلتر P/E>=6 و P/E<=9 و ROE>20"))
    assert actual == Counter({("pe_ratio", "gte", 6): 1, ("pe_ratio", "lte", 9): 1, ("roe", "gt", 20): 1})
    assert qa.signature(_extract_screener_filters("فیلتر P/E")) == Counter({("pe_ratio", "lt", 10): 1})
