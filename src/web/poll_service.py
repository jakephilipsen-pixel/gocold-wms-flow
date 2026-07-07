"""Fires one read-only wave poll per scheduled time and holds the latest result
for the dashboard. Fixed timed task — never an agent loop; never writes to CC.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from cc_client import CartonCloudClient

from . import released_state as rs
from . import wave_manifest
from . import wave_schedule as ws
from output.manifest_pdf import build_manifest_pdf

log = logging.getLogger("wave_poll")


def date_label(now: datetime) -> str:
    return now.astimezone(ws.MELBOURNE).strftime("%a %-d %b")


class PollService:
    def __init__(self, settings, manifests_base: Path, *,
                 client_factory=CartonCloudClient.from_env,
                 run_poll_fn=wave_manifest.run_poll, logo_path: Path | None = None):
        self.settings = settings
        self.base = Path(manifests_base)
        self.client_factory = client_factory
        self.run_poll_fn = run_poll_fn
        self.logo_path = logo_path

    def _today(self, now: datetime) -> str:
        return now.astimezone(ws.MELBOURNE).strftime("%Y-%m-%d")

    def run_once(self, now: datetime) -> rs.PollRecord | None:
        passed = ws.passed_polls(now)
        if not passed:
            return None
        poll_time = passed[-1]
        poll = ws.poll_key(poll_time)
        date = self._today(now)
        try:
            state = rs.load(self.base, date)
            client = self.client_factory()
            waves = self.run_poll_fn(
                self.settings, client, poll=poll, final=ws.is_final(poll_time),
                already_released=state.released)
            if not waves:
                return None
            pdf_path = self.base / date / f"poll_{poll}.pdf"
            build_manifest_pdf(waves, pdf_path, date_label=date_label(now),
                               logo_path=self.logo_path)
            order_ids = [o.so_id for w in waves for o in w.orders]
            rec = rs.PollRecord(
                poll=poll, wave_ids=[w.name for w in waves],
                order_ids=order_ids, pdf_path=str(pdf_path),
                n_waves=len(waves), at=now.isoformat())
            state.add_poll(rec)
            rs.save(self.base, state)
            return rec
        except Exception:  # noqa: BLE001
            log.exception("wave poll %s failed", poll)
            return None

    def status(self, now: datetime) -> dict:
        date = self._today(now)
        state = rs.load(self.base, date)
        latest = state.latest()
        done = {p.poll for p in state.polls}
        schedule = [{"poll": ws.poll_key(t), "label": f"{t.hour:02d}:{t.minute:02d}",
                     "done": ws.poll_key(t) in done} for t in ws.poll_times()]
        return {
            "ready": latest is not None and latest.n_waves > 0,
            "latest": ({"poll": latest.poll, "n_waves": latest.n_waves}
                       if latest else None),
            "schedule": schedule,
            "polls": [{"poll": p.poll, "n_waves": p.n_waves} for p in state.polls],
        }

    async def run_scheduler(self):
        while True:
            now = datetime.now(ws.MELBOURNE)
            nxt = ws.next_fire(now)
            if nxt is None:
                # past the final poll — sleep to just after midnight, new day
                await asyncio.sleep(600)
                continue
            _poll_time, secs = nxt
            await asyncio.sleep(max(1.0, secs) + 2)
            try:
                self.run_once(datetime.now(ws.MELBOURNE))
            except Exception:  # noqa: BLE001
                log.exception("wave poll scheduler tick failed")
