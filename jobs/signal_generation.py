"""DEAD MODULE — do not define a job class here.

The real signal-generation job lives in ``jobs/definitions/signal_jobs.py`` as
``SignalGenerationJob`` and is what ``jobs/definitions/__init__.py`` exports and
what ``apps/scheduler/app.py`` schedules.

This module previously declared a second, unrelated ``class SignalGenerationJob``
whose ``execute()`` returned ``Result.ok({"status": "completed", "signals": []})``
— a no-op that always reported success with zero signals. ``JobRegistry.register``
keys jobs by ``__name__``, so if this stub were ever imported into a registered
module it would silently replace the real job and the platform would quietly stop
producing signals while every dashboard still showed the job succeeding.

Nothing imports this file (verified across apps/, services/, jobs/, scripts/ and
tests/). The duplicate class has been removed to eliminate the collision. If you
need the job, import it from ``jobs.definitions.signal_jobs``.
"""

from __future__ import annotations

__all__: list[str] = []
