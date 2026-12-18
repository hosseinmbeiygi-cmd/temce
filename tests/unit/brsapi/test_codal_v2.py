"""Unit tests for the BrsApi Codal v2 pipeline.

Covers the v2 envelope mapping, Jalali date normalization (legacy rows used
Persian digits and slashes), the sync-log path overrides for the combined
Gold_Currency jobs, and the announcements→codal_reports bridge mapping.
"""

from __future__ import annotations

from brsapi.models.codal import CodalAnnouncementModel
from brsapi.parsers.codal import CodalParser, normalize_jalali_date
from services.codal_reports_bridge import _report_id, _report_type, _to_report

# ── normalize_jalali_date ─────────────────────────────────────────────────────


def test_normalize_persian_digits_and_slashes():
    assert normalize_jalali_date("۱۴۰۵/۰۹/۰۳") == "1405-09-03"
    assert normalize_jalali_date("۱۴۰۵-۹-۳") == "1405-09-03"


def test_normalize_latin_date_is_canonical():
    assert normalize_jalali_date("1405-9-3") == "1405-09-03"
    assert normalize_jalali_date("1405-09-03") == "1405-09-03"


def test_normalize_none_and_garbage():
    assert normalize_jalali_date(None) == ""
    assert normalize_jalali_date("") == ""
    assert normalize_jalali_date("not-a-date") == "not-a-date"


# ── CodalParser v2 envelope ──────────────────────────────────────────────────


def _v2_payload() -> dict:
    return {
        "code_http": 200,
        "successful": True,
        "status": "success",
        "message_error": None,
        "count_announcement": 2,
        "count_page": 1,
        "page": 1,
        "date_field": "date_send",
        "account": {"usage_today": 3},
        "request": {"l18": "فولاد"},
        "data": [
            {
                "tracing_no": "1618277",
                "l18": "فولاد",
                "l30": "فولاد مبارکه اصفهان",
                "title": "افزایش سرمایه (حسابرسی شده)",
                "code": "ن-26",
                "date_title": None,
                "date_send": "۱۴۰۵/۰۹/۰۵",
                "time_send": "14:40:53",
                "date_publish": "۱۴۰۵/۰۹/۰۵",
                "time_publish": "14:40:53",
                "link": "https://codal.ir/Reports/Decision.aspx?x=1",
                "link_pdf": "https://codal.ir/DownloadFile.aspx?x=1",
                "link_excel": None,
                "link_attachment": None,
            },
            {
                "tracing_no": "1585001",
                "l18": "فولاد",
                "l30": "فولاد مبارکه اصفهان",
                "title": "توضیحات",
                "code": "ن-26",
                "date_title": None,
                "date_send": "1405-05-27",
                "time_send": "09:29:54",
                "date_publish": None,
                "time_publish": "09:29:54",
                "link": "https://codal.ir/Reports/Decision.aspx?x=2",
                "link_pdf": None,
                "link_excel": None,
                "link_attachment": None,
            },
        ],
    }


def test_parser_v2_counts_and_rows():
    parsed = CodalParser.parse(_v2_payload())
    assert parsed["count_announcement"] == 2
    assert parsed["count_page"] == 1
    assert len(parsed["announcements"]) == 2


def test_parser_v2_maps_and_normalizes_fields():
    first, second = CodalParser.parse_announcements_only(_v2_payload())
    assert first["symbol"] == "فولاد"
    assert first["company_name"] == "فولاد مبارکه اصفهان"
    assert first["date_publish"] == "1405-09-05"
    assert first["date_title"] == ""  # null → empty string
    assert first["link_excel"] == ""
    assert first["audit_status"] == "audited"
    # Raw provider dates remain independent; the report bridge applies the
    # effective-date fallback when it projects to the reporting table.
    assert second["date_publish"] == ""
    assert first["tracing_no"] == "1618277"


def test_codal_query_validation_normalizes_dates_and_rejects_invalid_ranges():
    from brsapi.services.sync_service import validate_codal_query

    assert validate_codal_query(
        date_start="۱۴۰۵/۰۸/۰۱",
        date_end="1405-08-14",
        date_field="date_publish",
        page=2,
    ) == {
        "date_start": "1405-08-01",
        "date_end": "1405-08-14",
        "date_field": "date_publish",
        "page": 2,
    }

    import pytest

    with pytest.raises(ValueError, match="date_field"):
        validate_codal_query(date_field="invalid_date")
    with pytest.raises(ValueError, match="date_end"):
        validate_codal_query(date_start="1405-08-14", date_end="1405-08-01")
    with pytest.raises(ValueError, match="page"):
        validate_codal_query(page=0)


def test_parser_content_hash_is_date_format_independent():
    payload = _v2_payload()
    latin = CodalParser.parse_announcements_only(payload)[0]["content_hash"]
    payload["data"][0]["date_publish"] = "1405-09-05"  # same date, Latin digits
    latin2 = CodalParser.parse_announcements_only(payload)[0]["content_hash"]
    assert latin == latin2


# ── Sync-log path overrides ──────────────────────────────────────────────────


def test_sync_log_path_uses_combined_endpoint_names():
    from apps.api.endpoints.brsapi import SECTIONS, _sync_log_path

    assert _sync_log_path("gold-coin", SECTIONS["gold-coin"]) == "Gold_Currency/gold"
    assert _sync_log_path("currency", SECTIONS["currency"]) == "Gold_Currency/currency"
    # Unrelated sections keep their configured endpoint path.
    assert _sync_log_path("symbols", SECTIONS["all-symbols"]).startswith("/")


# ── Bridge mapping ───────────────────────────────────────────────────────────


def _announcement(**overrides) -> CodalAnnouncementModel:
    values = {
        "symbol": "فولاد",
        "company_name": "فولاد مبارکه اصفهان",
        "title": "گزارش فعالیت ماهانه دوره ۱ ماهه منتهی به ۱۴۰۵/۰۸/۳۰",
        "code": "ن-۲۶",
        "date_publish": "۱۴۰۵/۰۹/۰۳",
        "time_publish": "14:40:53",
        "link": "https://codal.ir/x",
        "link_attachment": "https://codal.ir/a.pdf",
        "audit_status": "audited",
        "instrument_id": "inst-1",
    }
    return CodalAnnouncementModel(**{**values, **overrides})


def test_bridge_maps_title_into_type_year_and_period():
    report = _to_report(_announcement())
    assert report["publish_date"] == "1405-09-03"
    assert report["report_type"] == "monthly_activity"
    assert report["fiscal_year"] == "1405"
    assert report["period"] == "۱ ماهه"
    assert report["attachment_url"] == "https://codal.ir/a.pdf"
    assert report["data_source"] == "brsapi"
    assert report["id"].startswith("cod_")


def test_report_type_fallback_and_capital_increase():
    assert _report_type(None) == "announcement"
    assert _report_type("افزایش سرمایه از محل سود انباشته") == "capital_increase"


def test_report_id_stable_across_date_formats():
    latin = _announcement(date_publish="1405-09-03")
    persian = _announcement(date_publish="۱۴۰۵/۰۹/۰۳")
    assert _report_id(latin) == _report_id(persian)
