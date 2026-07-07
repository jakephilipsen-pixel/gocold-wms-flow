"""Fixed poll-time math for the wave-manifest scheduler (Australia/Melbourne).

Pure and deterministic — ``now`` is always injected so nothing here reads the
clock; the scheduler in ``poll_service`` supplies the real time.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from analysis.routing import WAVE_POLL_TIMES

MELBOURNE = ZoneInfo("Australia/Melbourne")


def poll_times() -> list[time]:
    return list(WAVE_POLL_TIMES)


def poll_key(t: time) -> str:
    return f"{t.hour:02d}{t.minute:02d}"


def is_final(t: time) -> bool:
    return t == poll_times()[-1]


def _dt(now: datetime, t: time) -> datetime:
    local = now.astimezone(MELBOURNE)
    return local.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)


def passed_polls(now: datetime) -> list[time]:
    local = now.astimezone(MELBOURNE)
    return [t for t in poll_times() if _dt(local, t) <= local]


def next_fire(now: datetime) -> tuple[time, float] | None:
    local = now.astimezone(MELBOURNE)
    for t in poll_times():
        target = _dt(local, t)
        if target > local:
            return t, (target - local).total_seconds()
    return None
