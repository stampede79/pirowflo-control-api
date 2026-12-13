from datetime import date

from pre_workout_advisor import (
    _fingerprint,
    _is_in_advice_window,
)


def test_advice_window_allows_today():
    assert _is_in_advice_window(
        date(2026, 11, 5),
        today=date(2026, 11, 5),
    )


def test_advice_window_allows_tomorrow():
    assert _is_in_advice_window(
        date(2026, 11, 6),
        today=date(2026, 11, 5),
    )


def test_advice_window_rejects_later_workout():
    assert not _is_in_advice_window(
        date(2026, 11, 7),
        today=date(2026, 11, 5),
    )


def test_advice_window_rejects_past_workout():
    assert not _is_in_advice_window(
        date(2026, 11, 4),
        today=date(2026, 11, 5),
    )


def test_fingerprint_is_stable():
    data = {
        "workout": {
            "id": 21,
            "work": "30m,95-103w,16-18spm",
        },
        "recovery_context": {
            "hrv": {
                "status": "UNBALANCED",
            },
        },
    }

    first = _fingerprint(data)
    second = _fingerprint(data)

    assert first == second


def test_fingerprint_changes_with_context():
    first = _fingerprint(
        {
            "workout": {"id": 21},
            "recovery": {"status": "good"},
        }
    )

    second = _fingerprint(
        {
            "workout": {"id": 21},
            "recovery": {"status": "watch"},
        }
    )

    assert first != second