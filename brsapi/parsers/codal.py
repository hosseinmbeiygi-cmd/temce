"""
Codal announcement parser (BrsApi Codal v2).

Maps the ``/Codal/v2/Announcement.php`` JSON response to structured
announcement records suitable for ``brsapi_codal_announcements`` and the
domain ``codal_reports`` table.

Documented response shape::

    {
      "code_http": 200, "successful": true, "status": "success",
      "message_error": null,
      "account": {...}, "request": {...},
      "count_announcement": N, "count_page": P, "page": 1,
      "date_field": "date_send",
      "data": [ {tracing_no, l18, l30, title, code, date_title,
                 date_send, time_send, date_publish, time_publish,
                 link, link_pdf, link_excel, link_attachment}, ... ]
    }

Dates are Jalali ``YYYY-MM-DD``; each page carries at most 20 rows.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

from brsapi.parsers.errors import BrsApiParseError, ensure_payload, is_no_data

# ── Audit status patterns ────────────────────────────
# Detect audit status from Persian announcement titles.

_AUDITED_PATTERN = re.compile(r"\(\s*حسابرسی\s*شده\s*\)")
_UNAUDITED_PATTERN = re.compile(r"\(\s*حسابرسی\s*نشده\s*\)")

# Jalali dates arrive as ``1405-09-05`` from the v2 API, but older rows in the
# DB were stored as ``۱۴۰۵/۰۹/۰۳`` (Persian digits, slashes). Text comparisons
# (``>=``, ``ORDER BY``) treat those two formats as different universes, which
# broke freshness/stop-date logic and put stale rows at the top of the UI.
_PERSIAN_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
)


def normalize_jalali_date(value: Any) -> str:
    """Return a canonical Jalali ``YYYY-MM-DD`` string (or ``""``)."""
    if value is None:
        return ""
    text = str(value).strip().translate(_PERSIAN_DIGITS).replace("/", "-")
    match = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if not match:
        return text
    return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"


def detect_audit_status(title: str) -> str:
    """
    Detect audit status from a Codal announcement title.

    Returns one of:
    - ``"audited"``   — title contains "(حسابرسی شده)"
    - ``"unaudited"`` — title contains "(حسابرسی نشده)"
    - ``""``           — unknown
    """
    if not title:
        return ""
    if _UNAUDITED_PATTERN.search(title):
        return "unaudited"
    if _AUDITED_PATTERN.search(title):
        return "audited"
    return ""


class CodalParser:
    """
    Parses BrsApi Codal announcement responses.

    The API returns a dict with:
    - ``count_announcement``: total announcements in current response
    - ``count_page``: total pages
    - ``announcements``: list of announcement dicts (or directly a list)

    Each announcement has:
    ``l18``, ``l30``, ``title``, ``code``, ``date_title``, ``date_send``,
    ``time_send``, ``date_publish``, ``time_publish``, ``link``,
    ``link_pdf``, ``link_excel``, ``link_attachment``.
    """

    @classmethod
    def parse(cls, data: Any) -> dict[str, Any]:
        """
        Parse the codal announcements response.

        Returns::
            {
                "count_announcement": int,
                "count_page": int,
                "announcements": [ {...}, ... ],
            }

        Raises ``BrsApiParseError`` when the payload cannot be read; a no-data
        answer (``{}`` / ``{"status": "no_data"}``) returns an empty page.
        """
        result: dict[str, Any] = {
            "count_announcement": 0,
            "count_page": 0,
            "announcements": [],
        }

        ensure_payload(data, "Codal")
        if isinstance(data, dict) and "page" in data and "data" in data:
            return cls._parse_v2(data)
        if is_no_data(data):
            return result

        if isinstance(data, dict):
            try:
                result["count_announcement"] = int(data.get("count_announcement") or 0)
                result["count_page"] = int(data.get("count_page") or 0)
            except (TypeError, ValueError) as exc:
                raise BrsApiParseError(
                    f"Codal: page counters are not integers ({exc})",
                    code="unexpected_shape",
                ) from exc

            key = next(
                (
                    k
                    for k in ("announcement", "announcements", "data", "items")
                    if k in data
                ),
                None,
            )
            if key is None:
                raise BrsApiParseError(
                    f"Codal: unrecognised envelope keys {sorted(data)[:5]}",
                    code="unrecognised_envelope",
                )
            raw_announcements = data[key]
            if not isinstance(raw_announcements, list):
                raise BrsApiParseError(
                    f"Codal: '{key}' must be a list, got "
                    f"{type(raw_announcements).__name__}",
                    code="unexpected_shape",
                )
            result["announcements"] = [
                cls._parse_item(a) for a in raw_announcements if isinstance(a, dict)
            ]

        elif isinstance(data, list):
            result["count_announcement"] = len(data)
            result["announcements"] = [cls._parse_item(a) for a in data if isinstance(a, dict)]

        else:
            raise BrsApiParseError(
                f"Codal: expected a list or object, got {type(data).__name__}",
                code="unexpected_shape",
            )

        return result

    @classmethod
    def _parse_v2(cls, envelope: dict[str, Any]) -> dict[str, Any]:
        total, pages, page = (envelope.get(k) for k in ("count_announcement", "count_page", "page"))
        rows = envelope["data"]
        status = envelope.get("status")
        field = envelope.get("date_field")
        if (
            envelope.get("code_http") != 200 or envelope.get("successful") is not True
            or status not in {"success", "no_data"}
            or field not in {"date_send", "date_publish", "date_title"}
            or any(type(n) is not int for n in (total, pages, page))
            or total < 0 or page < 1 or pages != (total + 19) // 20
            or (status == "no_data") != (total == 0)
            or not isinstance(rows, list)
            or len(rows) != min(20, max(0, total - 20 * (page - 1)))
            or any(
                not isinstance(row, dict)
                or not isinstance(row.get("tracing_no"), str)
                or not row["tracing_no"].strip()
                for row in rows
            )
            or len({row["tracing_no"] for row in rows}) != len(rows)
        ):
            raise BrsApiParseError("Codal: inconsistent v2 status or page metadata")
        return {
            "count_announcement": total,
            "count_page": pages,
            "page": page,
            "date_field": field,
            "status": status,
            "code_http": 200,
            "request": {
                key: envelope["request"][key][:500]
                for key in ("time", "l18", "l30", "title", "date_start", "date_end", "date_field")
                if isinstance(envelope.get("request"), dict)
                and isinstance(envelope["request"].get(key), str)
            },
            "account": {
                key: envelope["account"][key]
                for key in ("type", "exp", "usage_today", "usage_today_limit",
                            "usage_5min", "usage_5min_limit", "request_block")
                if isinstance(envelope.get("account"), dict)
                and key in envelope["account"]
                and type(envelope["account"][key]) in (int, str, type(None))
            },
            "announcements": [cls._parse_item(row) for row in rows],
        }

    @classmethod
    def parse_announcements_only(cls, data: Any) -> list[dict[str, Any]]:
        """Convenience: return just the list of parsed announcements."""
        parsed = cls.parse(data)
        return parsed["announcements"]

    @classmethod
    def _content_hash(cls, item: dict[str, Any]) -> str:
        """Stable hash for idempotency across sync runs."""
        payload = "|".join([
            str(item.get("l18", "")),
            str(item.get("code", "")),
            normalize_jalali_date(item.get("date_publish")),
            str(item.get("time_publish", "")),
            str(item.get("title", "")),
            str(item.get("link", "")),
        ])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def _parse_item(cls, item: dict[str, Any]) -> dict[str, Any]:
        def s(key: str) -> str:
            """Coerce nullable API fields to strings (v2 sends null for absent)."""
            value = item.get(key)
            return "" if value is None else str(value)

        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{datetime.now(UTC).microsecond // 1000:03d}Z"
        title = s("title")
        # Keep provider date fields independent.  Downstream report projection
        # applies the documented ``date_publish or date_send`` effective-date
        # fallback without mutating the raw announcement contract.
        date_send = normalize_jalali_date(s("date_send"))
        date_publish = normalize_jalali_date(s("date_publish"))
        return {
            "tracing_no": s("tracing_no"),
            "symbol": s("l18"),
            "company_name": s("l30"),
            "title": title,
            "code": s("code"),
            "date_title": normalize_jalali_date(s("date_title")),
            "date_send": date_send,
            "time_send": s("time_send"),
            "date_publish": date_publish,
            "time_publish": s("time_publish"),
            "link": s("link"),
            "link_pdf": s("link_pdf"),
            "link_excel": s("link_excel"),
            "link_attachment": s("link_attachment"),
            "audit_status": detect_audit_status(title),
            "content_hash": cls._content_hash(item),
            "fetched_at": now,
            "raw_json": json.dumps(item, ensure_ascii=False),
        }
