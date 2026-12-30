"""Exercise the real system clock rules without changing the test runner's timezone."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs system TZ support")
@pytest.mark.parametrize(
    ("zone", "spec", "after", "expected"),
    [
        ("America/New_York", "daily 08:00", "2026-03-07T18:00Z", "2026-03-08T08:00-04:00"),
        ("America/New_York", "daily 08:00", "2026-10-31T18:00Z", "2026-11-01T08:00-05:00"),
        ("America/New_York", "weekdays 07:30", "2026-03-06T18:00Z", "2026-03-09T07:30-04:00"),
        ("America/New_York", "weekly mon 09:00", "2026-03-06T18:00Z", "2026-03-09T09:00-04:00"),
        ("America/New_York", "monthly 1 09:00", "2026-10-05T12:00Z", "2026-11-01T09:00-05:00"),
        ("America/New_York", "daily 08:00", "2026-03-07T12:59:59Z", "2026-03-07T08:00-05:00"),
        ("America/New_York", "daily 08:00", "2026-03-07T13:00Z", "2026-03-08T08:00-04:00"),
        ("America/New_York", "daily 01:30", "2026-11-01T05:00Z", "2026-11-01T01:30-04:00"),
        ("America/New_York", "daily 01:30", "2026-11-01T05:45Z", "2026-11-02T01:30-05:00"),
        ("America/New_York", "daily 01:30", "2026-11-01T06:05Z", "2026-11-01T01:30-05:00"),
        ("America/New_York", "daily 02:30", "2026-03-07T18:00Z", "2026-03-08T03:30-04:00"),
        ("America/New_York", "daily 02:30", "2026-03-08T07:05Z", "2026-03-09T02:30-04:00"),
        ("UTC", "daily 08:00", "2026-03-07T18:00Z", "2026-03-08T08:00+00:00"),
        ("Asia/Shanghai", "daily 08:00", "2026-03-07T18:00Z", "2026-03-08T08:00+08:00"),
    ],
)
def test_check_in_uses_the_scheduled_dates_offset(zone, spec, after, expected):
    script = """
import sys, time
from datetime import datetime
from nanomuse.goals.store import next_check_in

time.tzset()
start = datetime.fromisoformat(sys.argv[2])
result = next_check_in(sys.argv[1], start)
assert result > start
print(result.astimezone().isoformat(timespec="minutes"))
"""
    local = subprocess.check_output(
        [sys.executable, "-c", script, spec, after],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        env={**os.environ, "TZ": zone},
    )
    assert local.strip() == expected
