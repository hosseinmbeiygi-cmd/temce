"""Dependency-light outcome contract shared by registries and sync services."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SyncReport:
    """Outcome of a single sync operation."""
    endpoint: str
    success: bool
    items_count: int = 0
    duration_ms: float = 0.0
    error: str | None = None
    # One of :data:`SyncOutcome`. ``success`` says whether anything went wrong;
    # ``outcome`` says what actually happened (empty vs unreadable vs blocked).
    outcome: str = "unknown"
    skipped: bool = False       # True when dedup prevented a fetch or a write
    failed_symbols: list[str] = field(default_factory=list)  # Symbols that failed during batch sync
    # Batch-only breakdown of the "nothing was written" outcomes. ``success``
    # stays True for these (the fetch itself worked), but they must be
    # distinguishable from a run that actually stored rows — otherwise a
    # source that only serves stale/empty payloads looks like a healthy sync.
    skipped_symbols: list[str] = field(default_factory=list)  # already had today's NAV
    no_data_symbols: list[str] = field(default_factory=list)  # fetched OK, source returned nothing new
    # TSETMC duplicate-name twins (``ابتکار2``) folded onto their base symbol
    # (``ابتکار``) before any API call. They are not failures: the NAV source
    # only knows the base name.
    normalized_symbols: list[str] = field(default_factory=list)  # mapped onto a base symbol
    not_applicable_symbols: list[str] = field(default_factory=list)  # no confirmed fund identity
