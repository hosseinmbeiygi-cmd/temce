"""
اسکریپت تست دستی BrsApi - ذخیره مستقیم در دیتابیس
====================================================
با استفاده از مدل‌ها و parserهای موجود، داده‌ها مستقیماً
در جداول PostgreSQL ذخیره می‌شوند.

نحوه اجرا:
    python test_brsapi_manual.py                          # تست اتصال
    python test_brsapi_manual.py --all                    # همه بخش‌ها
    python test_brsapi_manual.py --section commodity      # فقط کامودیتی
    python test_brsapi_manual.py --section crypto         # فقط کریپتو
    python test_brsapi_manual.py --section gold_coin      # فقط طلا و سکه
    python test_brsapi_manual.py --section currency       # فقط نرخ ارز
    python test_brsapi_manual.py --section tsetmc         # فقط TSETMC
    python test_brsapi_manual.py --section codal          # فقط کدال
    python test_brsapi_manual.py --section ime            # فقط بورس کالا
    python test_brsapi_manual.py --list                   # لیست بخش‌ها
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

# When executed as ``python tests/test_brsapi_manual.py`` Python puts only the
# tests directory on sys.path.  Add the repository root so this documented
# operator tool resolves the same packages as the application and pytest.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv

load_dotenv()

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# ── Config ──────────────────────────────────────
from brsapi.config import BrsApiEndpoints
from brsapi.models.codal import CodalAnnouncementModel

# ── Models ──────────────────────────────────────
from brsapi.models.commodity import (
    CommodityPriceModel,
    CurrencyPriceModel,
    GoldCoinPriceModel,
    GoldCurrencyProPriceModel,
)
from brsapi.models.crypto import CryptoPriceModel
from brsapi.models.ime import (
    ImeCertificateModel,
    ImeFundModel,
    ImeFutureModel,
    ImeOptionModel,
    ImePhysicalTradeModel,
)
from brsapi.models.tsetmc import (
    IndexValueModel,
    OptionSnapshotModel,
    SymbolSnapshotModel,
)
from brsapi.parsers.codal import CodalParser

# ── Parsers ─────────────────────────────────────
from brsapi.parsers.commodity import (
    CommodityParser,
    CurrencyParser,
    GoldCoinParser,
    GoldCurrencyProParser,
)
from brsapi.parsers.crypto import CryptoParser
from brsapi.parsers.ime import ImeParser
from brsapi.parsers.tsetmc import TsetmcParser
from core.time import utc_now_naive

# ── DB URL ──────────────────────────────────────
# No hardcoded credentials — read from env, fall back to a credential-free URL
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+asyncpg://localhost:5432/market")
API_KEY = os.environ.get("BRSAPI_API_KEY", "")
BASE_URL = "https://Api.BrsApi.ir"


# ============================================
#  Section Registry
# ============================================

SECTIONS = {
    "commodity": {
        "name": "کامودیتی‌ها",
        "endpoint": BrsApiEndpoints.COMMODITY,
        "model": CommodityPriceModel,
        "parser": CommodityParser.parse,
        "category": "commodity",
    },
    "crypto": {
        "name": "ارزهای دیجیتال",
        "endpoint": BrsApiEndpoints.CRYPTOCURRENCY,
        "model": CryptoPriceModel,
        "parser": CryptoParser.parse,
        "category": "cryptocurrency",
    },
    "gold_coin": {
        "name": "طلا و سکه",
        "endpoint": BrsApiEndpoints.GOLD_COIN,
        "model": GoldCoinPriceModel,
        "parser": GoldCoinParser.parse,
        "category": "commodity",
    },
    # gold_24h removed — endpoint /Market/Gold24h.php returns HTTP 404.
    # Data available via Gold_Currency.php endpoint.
    "gold_currency_pro": {
        "name": "Gold & Currency Pro (gold section)",
        "endpoint": BrsApiEndpoints.GOLD_CURRENCY_PRO,
        "model": GoldCurrencyProPriceModel,
        "parser": GoldCurrencyProParser.parse_gold,
        "category": "commodity",
        "extra_params": {"section": "gold"},
    },
    "currency": {
        "name": "نرخ ارز",
        "endpoint": BrsApiEndpoints.CURRENCY,
        "model": CurrencyPriceModel,
        "parser": CurrencyParser.parse,
        "category": "commodity",
    },
    # currency_24h removed — endpoint /Market/Currency24h.php returns HTTP 404.
    # Data available via Gold_Currency.php endpoint.
    "symbols": {
        "name": "تمامی نمادها",
        "endpoint": BrsApiEndpoints.ALL_SYMBOLS,
        "model": SymbolSnapshotModel,
        "parser": TsetmcParser.parse_all_symbols,
        "category": "tsetmc",
        "extra_params": {"type": "1"},
    },
    "index": {
        "name": "شاخص‌ها",
        "endpoint": BrsApiEndpoints.INDEX,
        "model": IndexValueModel,
        "parser": TsetmcParser.parse_index,
        "category": "tsetmc",
        "extra_params": {"type": "1"},
    },
    "option": {
        "name": "آپشن‌ها",
        "endpoint": BrsApiEndpoints.OPTION,
        "model": OptionSnapshotModel,
        "parser": TsetmcParser.parse_options,
        "category": "tsetmc",
    },
    "codal": {
        "name": "اطلاعیه‌های کدال",
        "endpoint": BrsApiEndpoints.CODAL_ANNOUNCEMENT,
        "model": CodalAnnouncementModel,
        "parser": CodalParser.parse_announcements_only,
        "category": "codal",
    },
    "ime_futures": {
        "name": "آتی بورس کالا",
        "endpoint": BrsApiEndpoints.IME_FUTURES,
        "model": ImeFutureModel,
        "parser": ImeParser.parse_futures,
        "category": "ime",
    },
    "ime_options": {
        "name": "اختیار بورس کالا",
        "endpoint": BrsApiEndpoints.IME_OPTION,
        "model": ImeOptionModel,
        "parser": ImeParser.parse_options,
        "category": "ime",
    },
    "ime_certificates": {
        "name": "گواهی سپرده کالایی",
        "endpoint": BrsApiEndpoints.IME_CERTIFICATE,
        "model": ImeCertificateModel,
        "parser": ImeParser.parse_certificates,
        "category": "ime",
    },
    "ime_funds": {
        "name": "صندوق‌های کالایی",
        "endpoint": BrsApiEndpoints.IME_FUND,
        "model": ImeFundModel,
        "parser": ImeParser.parse_funds,
        "category": "ime",
    },
    "ime_physical": {
        "name": "معاملات فیزیکی",
        "endpoint": BrsApiEndpoints.IME_PHYSICAL,
        "model": ImePhysicalTradeModel,
        "parser": ImeParser.parse_physical_trades,
        "category": "ime",
    },
}


# ============================================
#  Helpers
# ============================================


def pr(msg):
    print(msg)


def ok(msg):
    pr(f"  [OK] {msg}")


def err(msg):
    pr(f"  [ERR] {msg}")


def info(msg):
    pr(f"  [..] {msg}")


def header(title):
    pr("\n" + "=" * 60)
    pr(f"  {title}")
    pr("=" * 60)


# ============================================
#  Fetch data from API
# ============================================


def fetch_api(endpoint_path: str, extra_params: dict = None) -> dict | list | None:
    url = f"{BASE_URL}{endpoint_path}"
    params = {"key": API_KEY}
    if extra_params:
        params.update(extra_params)

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    try:
        resp = httpx.get(url, params=params, headers=headers, timeout=30)
        if resp.status_code == 200:
            return resp.json()
        err(f"HTTP {resp.status_code}")
        return None
    except Exception as e:
        err(f"Connection error: {e}")
        return None


# ============================================
#  Save parsed records to database
# ============================================


async def save_records(session: AsyncSession, model_class, records: list[dict]) -> int:
    if not records:
        return 0
    objs = [model_class(**r) for r in records]
    session.add_all(objs)
    await session.flush()
    return len(objs)


# ============================================
#  Sync a single section
# ============================================


async def sync_section(session: AsyncSession, section_id: str, cfg: dict) -> int:
    """
    Fetch from API → Parse → Save to DB.
    Returns number of saved records.
    """
    endpoint = cfg["endpoint"]
    parser = cfg["parser"]
    model_class = cfg["model"]
    extra = cfg.get("extra_params")

    # 1. Fetch
    raw = fetch_api(endpoint.path, extra)
    if raw is None:
        return 0

    # 2. Parse
    try:
        records = parser(raw)
    except Exception as e:
        err(f"Parse error: {e}")
        return 0

    if not records:
        info("No records parsed")
        return 0

    # 3. Save
    count = await save_records(session, model_class, records)
    await session.commit()
    return count


# ============================================
#  CLI commands
# ============================================


async def cmd_test_connection():
    header("Testing API Connection")
    data = fetch_api(BrsApiEndpoints.COMMODITY.path)
    if data is None:
        err("Cannot connect to BrsApi!")
        return

    total = 0
    if isinstance(data, dict):
        for _k, v in data.items():
            if isinstance(v, list):
                total += len(v)
    elif isinstance(data, list):
        total = len(data)

    ok(f"Connected! Received {total} items")


async def cmd_sync_all():
    header("Syncing ALL sections to database")
    engine = create_async_engine(DATABASE_URL, echo=False)
    async_session = async_sessionmaker(engine, expire_on_commit=False)

    async with async_session() as session:
        total_saved = 0
        for section_id, cfg in SECTIONS.items():
            pr(f"\n  [{section_id}] {cfg['name']} ...")
            try:
                count = await sync_section(session, section_id, cfg)
                total_saved += count
                if count > 0:
                    ok(f"Saved {count} records")
                else:
                    info("No data")
            except Exception as e:
                err(f"Failed: {e}")
            await asyncio.sleep(2)

    await engine.dispose()
    header(f"DONE - Total saved: {total_saved} records")


async def cmd_sync_section(section_id: str):
    if section_id not in SECTIONS:
        err(f"Unknown section: {section_id}")
        pr(f"  Available: {', '.join(SECTIONS.keys())}")
        return

    cfg = SECTIONS[section_id]
    header(f"Syncing: {cfg['name']} ({section_id})")

    engine = create_async_engine(DATABASE_URL, echo=False)
    async_session = async_sessionmaker(engine, expire_on_commit=False)

    async with async_session() as session:
        count = await sync_section(session, section_id, cfg)
        if count > 0:
            ok(f"Saved {count} records to {cfg['model'].__tablename__}")
        else:
            info("No data received from API")

    await engine.dispose()


async def cmd_list_sections():
    header("Available BrsApi Sections")
    pr("")
    for sid, cfg in SECTIONS.items():
        table = cfg["model"].__tablename__
        pr(f"  {sid:<20} | {cfg['name']:<25} | {table}")
    pr("")
    pr("Usage:")
    pr("  python test_brsapi_manual.py --section <id>")
    pr("  python test_brsapi_manual.py --all")


# ============================================
#  Main
# ============================================


def main():
    parser = argparse.ArgumentParser(description="BrsApi manual test tool")
    parser.add_argument("--test", action="store_true", help="Test API connection")
    parser.add_argument("--all", action="store_true", help="Sync all sections to DB")
    parser.add_argument("--section", type=str, help="Sync a specific section")
    parser.add_argument("--list", action="store_true", help="List all sections")

    args = parser.parse_args()

    header("BrsApi.ir - Manual Sync Tool")
    pr(f"  Date: {utc_now_naive().strftime('%Y-%m-%d %H:%M:%S')}")
    pr(f"  Database: {DATABASE_URL.split('@')[-1] if '@' in DATABASE_URL else DATABASE_URL}")

    if args.test:
        asyncio.run(cmd_test_connection())
    elif args.all:
        asyncio.run(cmd_sync_all())
    elif args.section:
        asyncio.run(cmd_sync_section(args.section))
    elif args.list:
        asyncio.run(cmd_list_sections())
    else:
        asyncio.run(cmd_test_connection())
        pr("\n  Usage:")
        pr("    python test_brsapi_manual.py --test          # Test connection")
        pr("    python test_brsapi_manual.py --list           # List sections")
        pr("    python test_brsapi_manual.py --section crypto # Sync one section")
        pr("    python test_brsapi_manual.py --all            # Sync everything")


if __name__ == "__main__":
    main()
