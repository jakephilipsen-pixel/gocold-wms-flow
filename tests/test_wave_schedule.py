from datetime import datetime, time
from zoneinfo import ZoneInfo

from web import wave_schedule as ws

MEL = ZoneInfo("Australia/Melbourne")


def _at(h, m):
    return datetime(2026, 7, 8, h, m, tzinfo=MEL)


def test_poll_key_and_times():
    assert ws.poll_key(time(9, 10)) == "0910"
    assert ws.poll_times()[0] == time(9, 10)
    assert ws.is_final(ws.poll_times()[-1]) is True
    assert ws.is_final(time(9, 10)) is False


def test_passed_polls_midmorning():
    assert ws.passed_polls(_at(10, 15)) == [time(9, 10), time(10, 10)]


def test_next_fire_before_first():
    t, secs = ws.next_fire(_at(8, 0))
    assert t == time(9, 10)
    assert secs == 70 * 60  # 08:00 -> 09:10 is 70 minutes


def test_next_fire_after_last_is_none():
    assert ws.next_fire(_at(13, 30)) is None
