from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.result import Result
from services.single_symbol_report import build_single_symbol_report, explicit_analysis_symbol

CODE = "65576885779918210"
LABEL = "مدیر"


class Provider:
    async def search_instruments(self, q):
        return Result.ok({"instrumentSearch": [
            {"insCode": CODE, "lVal18AFC": "مدير", "lVal30": "صندوق نمونه"},
            {"insCode": "99", "lVal18AFC": "ومدیر"},
        ]})

    async def get_closing_price_daily_list(self, code, limit):
        rows = []
        for n in range(220):
            d = date(2025, 1, 1) + timedelta(days=n)
            rows.append({"insCode": code, "dEven": int(d.strftime("%Y%m%d")), "priceFirst": 100+n,
                "priceMax": 103+n, "priceMin": 98+n, "pClosing": 102+n, "pDrCotVal": 103+n,
                "priceYesterday": 101+n, "qTotTran5J": 1000, "qTotCap": 100000})
        return Result.ok({"closingPriceDaily": list(reversed(rows))})

    async def get_client_type_history(self, code):
        return Result.ok({"clientType": []})


@pytest.mark.asyncio
async def test_exact_identity_with_baselines():
    r = await build_single_symbol_report(LABEL, client=Provider())
    assert r["data"]["ins_code"] == CODE
    assert r["data"]["tests_coverage"]["consistent_tail"] == 220
    assert all(k in r["data"] for k in ("metrics", "backtest", "ml"))
    assert "پیش‌بینی" in r["text"] or "آزمایشی" in r["text"]


@pytest.mark.asyncio
async def test_no_guessing_from_near_name():
    r = await build_single_symbol_report("مدیریت", client=Provider())
    assert r["data"]["status"] == "not_found"


@pytest.mark.parametrize("text,answer", [("سهم مدیر رو آنالیز کن","مدیر"), ("تحلیل فولاد", "فولاد"),
    ("نماد فولاد را بررسی کن", "فولاد"), ("سهم مدیر رو کامل تحلیل کن", "مدیر"), ("تحلیل کامل فولاد بده", "فولاد"), ("تحلیل بازار", None), ("مقایسه فولاد و فملی",None)])
def test_request_shape(text,answer):
    assert explicit_analysis_symbol(text) == answer


def test_mounted_query_returns_report(monkeypatch):
    from apps.api.endpoints import stock_assistant
    from services import single_symbol_report
    app = FastAPI()
    app.include_router(stock_assistant.router, prefix="/stock-assistant")
    app.dependency_overrides[stock_assistant.get_brsapi_query_service] = lambda: None
    original = single_symbol_report.build_single_symbol_report
    async def fake(symbol):
        return await original(symbol, client=Provider())
    monkeypatch.setattr(single_symbol_report, "build_single_symbol_report", fake)
    r = TestClient(app).post("/stock-assistant/query",json={"message":"سهم مدیر رو آنالیز کن"})
    assert r.status_code == 200 and r.json()["data"]["data"]["ins_code"] == CODE


def test_raw_accuracy_loss_withholds_forecast():
    from services.single_symbol_report import _publication_gate
    ml = {"status": "experimental_signal", "forecast": {"direction": "up"},
          "evaluation": {"balanced_accuracy_gain": 0.08, "model": {"accuracy": 0.69},
                         "naive": {"accuracy": 0.71}}}
    assert _publication_gate(ml)["forecast"] is None
