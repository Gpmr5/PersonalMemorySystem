from datetime import timedelta

import pytest

from app.pilot import Observation, record, report, today


def test_report_requires_distinct_days_and_tracks_bad_outcomes(tmp_path):
    log = tmp_path / ".pilot" / "test.jsonl"
    assert report(log)["days_remaining"] == 5
    for offset in range(4):
        record(log, Observation(day=today() - timedelta(days=offset),
                                baseline_seconds=90, jarvis_seconds=30, outcome="correct"))
    record(log, Observation(day=today(), baseline_seconds=40,
                            jarvis_seconds=65, outcome="stale", unnecessary_reminders=2))
    first = report(log)
    assert first["days_recorded"] == 4
    assert not first["complete"]
    assert first["unnecessary_reminders"] == 2
    assert first["stale"] == 1
    assert first["net_seconds_saved"] == 215

    record(log, Observation(day=today() - timedelta(days=4),
                            baseline_seconds=60, jarvis_seconds=30, outcome="correct"))
    completed = report(log)
    assert completed["complete"]
    assert completed["median_paired_seconds_saved"] == 60

    with pytest.raises(ValueError, match="today or earlier"):
        record(log, Observation(day=today() + timedelta(days=1),
                                baseline_seconds=90, jarvis_seconds=30, outcome="missing"))
