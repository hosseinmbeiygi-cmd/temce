"""Canonical classification rules for Iranian investment funds.

This module is intentionally below the HTTP layer so API endpoints and service
facades share one deterministic taxonomy without importing each other.
"""

from __future__ import annotations


def infer_fund_type(name: str | None, symbol: str | None = None) -> str:
    """Infer a product category from its Persian name and trading symbol."""
    text = f"{name or ''} {symbol or ''}"
    # Order matters: the most specific categories must win first.
    if "نقره" in text:
        return "نقره"
    if any(keyword in text for keyword in ("طلا", "زر")):
        return "طلا"
    if "اهرم" in text:
        return "اهرمی"
    if "تضمین" in text:
        return "تضمین سرمایه"
    if any(keyword in text for keyword in ("درآمد", "ثابت", "بازده", "بانک", "اوراق")):
        return "درآمد ثابت"
    if any(keyword in text for keyword in ("املاک", "ملک")):
        return "املاک"
    if any(keyword in text for keyword in ("کالایی", "کالا")):
        return "کالایی"
    if any(keyword in text for keyword in ("فراصندوق", "فرا صندوق", "صندوق‌درصندوق")):
        return "فراصندوق"
    if "خصوصی" in text:
        return "خصوصی"
    if any(keyword in text for keyword in ("جسورانه", "خلاق", "خلق")):
        return "جسورانه"
    if any(keyword in text for keyword in ("شاخص", "هم‌وزن")):
        return "سهامی شاخصی"
    if any(keyword in text for keyword in ("سهام", "سهامی")):
        return "سهامی عادی"
    if any(keyword in text for keyword in ("مختلط", "متنوع")):
        return "مختلط"
    if "اختصاصی" in text:
        return "اختصاصی"
    if "بخشی" in text:
        return "بخشی"
    return "سهامی عادی"
