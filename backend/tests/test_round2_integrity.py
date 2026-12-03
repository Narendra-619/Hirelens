"""Round 2 integrity signals must come from server-stored telemetry.

The submission body is candidate-controlled, so a missing or zeroed
``proctoring_log`` must not erase flags the server already recorded.
"""

from backend.services.quiz_service import _integrity_counts_from_events


def test_counts_known_event_types():
    events = [
        {"event_type": "TAB_SWITCH"},
        {"event_type": "tab_switch"},
        {"event_type": "TAB_BLUR"},
        {"event_type": "FULLSCREEN_EXIT"},
        {"event_type": "PHONE_DETECTED"},
        {"event_type": "MULTIPLE_PERSONS"},
        {"event_type": "FACE_MISSING"},
        {"event_type": "FACE_MISSING"},
        {"event_type": "GAZE_AWAY"},
    ]

    counts = _integrity_counts_from_events(events)

    assert counts["tab_switches"] == 3
    assert counts["fullscreen_exits"] == 1
    assert counts["phone_detected_count"] == 1
    assert counts["multiple_persons_count"] == 1
    assert counts["face_missing_count"] == 2
    assert counts["paste_events"] == 0


def test_ignores_malformed_events_without_raising():
    counts = _integrity_counts_from_events(
        [None, "TAB_SWITCH", 42, {}, {"event_type": None}, {"event_type": "UNKNOWN"}]
    )

    assert counts == {
        "tab_switches": 0,
        "paste_events": 0,
        "fullscreen_exits": 0,
        "phone_detected_count": 0,
        "multiple_persons_count": 0,
        "face_missing_count": 0,
    }


def test_non_list_payload_is_treated_as_empty():
    for payload in (None, {}, "TAB_SWITCH", 7):
        counts = _integrity_counts_from_events(payload)
        assert counts["tab_switches"] == 0
