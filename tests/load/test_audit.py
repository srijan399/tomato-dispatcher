from pathlib import Path

import pytest


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from load import audit

    return audit


def test_capacity_is_per_rider_and_reusable_at_release(audit):
    slots = [("a", 2, 1, 5), ("a", 2, 2, 6), ("a", 2, 5, 7), ("b", 1, 3, 4)]
    assert audit.peak_slots(slots) == 2


def test_short_overbooking_is_detected_even_after_release(audit):
    slots = [("a", 2, 1, 5), ("a", 2, 2, 6), ("a", 2, 4, 7)]
    with pytest.raises(AssertionError, match="exceeded capacity"):
        audit.peak_slots(slots)


@pytest.mark.parametrize("end", [None, 3, 4])
def test_invalid_reservation_fails(audit, end):
    with pytest.raises(AssertionError, match="Invalid reservation"):
        audit.peak_slots([("a", 1, 4, end)])


def test_nearest_rank_latency_in_milliseconds(audit, capsys):
    audit.latency("assignment", [i / 1000 for i in range(100, 0, -1)])
    assert capsys.readouterr().out.strip() == (
        "assignment n=100 p50=50.0ms p95=95.0ms p99=99.0ms max=100.0ms"
    )
