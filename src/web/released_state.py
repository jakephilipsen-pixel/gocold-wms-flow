"""Per-day persistence of released order ids + poll PDFs.

Each poll re-pulls ALL open orders (we never write status back to CC), so
correctness of the "new waves only" delta comes from this per-day released set.
Survives a mid-day app restart; a new date starts a fresh state.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class PollRecord:
    poll: str
    wave_ids: list[str]
    order_ids: list[str]
    pdf_path: str
    n_waves: int
    at: str


@dataclass
class DayState:
    date: str
    released: set[str] = field(default_factory=set)
    polls: list[PollRecord] = field(default_factory=list)

    def add_poll(self, rec: PollRecord) -> None:
        self.polls.append(rec)
        self.released.update(rec.order_ids)

    def latest(self) -> PollRecord | None:
        return self.polls[-1] if self.polls else None


def state_path(base: Path, date: str) -> Path:
    return Path(base) / date / "state.json"


def load(base: Path, date: str) -> DayState:
    path = state_path(base, date)
    if not path.exists():
        return DayState(date=date)
    data = json.loads(path.read_text())
    return DayState(
        date=data["date"],
        released=set(data.get("released", [])),
        polls=[PollRecord(**p) for p in data.get("polls", [])],
    )


def save(base: Path, state: DayState) -> None:
    path = state_path(base, state.date)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "date": state.date,
        "released": sorted(state.released),
        "polls": [vars(p) for p in state.polls],
    }, indent=2))
