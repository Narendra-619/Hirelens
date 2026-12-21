"""Proctoring configuration for in-browser monitoring and server risk scoring."""

from typing import Dict, List, Tuple

# Weights per confirmed violation episode
DEFAULT_VIOLATION_WEIGHTS: Dict[str, int] = {
    "FACE_MISSING": 30,
    "MULTIPLE_PERSONS": 40,
    "PHONE_DETECTED": 50,
    "LAPTOP_DETECTED": 40,
    "GAZE_AWAY": 15,
    "SUSPICIOUS_OBJECT": 35,
    "TAB_SWITCH": 10,
    "FULLSCREEN_EXIT": 5,
    "PERMISSION_LOST": 20,
    "DETECTOR_UNAVAILABLE": 0,
}

# Maximum episodes per type that contribute toward total risk score (diminishing repeats)
MAX_EPISODES_PER_TYPE: int = 2

# Cap for total proctoring risk score
MAX_RISK_SCORE: int = 100

# Severity thresholds (inclusive upper bound -> label)
SEVERITY_BANDS: List[Tuple[int, str]] = [
    (20, "SAFE"),
    (40, "LOW"),
    (60, "MEDIUM"),
    (80, "HIGH"),
    (100, "CRITICAL"),
]


def resolve_severity(score: int) -> str:
    """Resolves an integer score [0, 100] to a severity label."""
    if score <= 0:
        return "SAFE"
    for threshold, label in SEVERITY_BANDS:
        if score <= threshold:
            return label
    return "CRITICAL"


# Event-level severity is derived from the event type on the server. The client
# value is audit data only: a candidate-controlled browser could otherwise
# label a phone detection as SAFE or a tab switch as CRITICAL.
EVENT_SEVERITIES: Dict[str, str] = {
    "PHONE_DETECTED": "HIGH",
    "MULTIPLE_PERSONS": "HIGH",
    "LAPTOP_DETECTED": "HIGH",
    "SUSPICIOUS_OBJECT": "MEDIUM",
    "FACE_MISSING": "MEDIUM",
    "PERMISSION_LOST": "MEDIUM",
    "GAZE_AWAY": "LOW",
    "TAB_SWITCH": "LOW",
    "FULLSCREEN_EXIT": "LOW",
    "DETECTOR_UNAVAILABLE": "LOW",
}

# These event types remain violations even when they arrive with a direct or
# system kind because they describe candidate behaviour, not telemetry noise.
_BEHAVIOURAL_EVENT_TYPES = {
    "TAB_SWITCH",
    "FULLSCREEN_EXIT",
    "PERMISSION_LOST",
}


def derive_event_severity(event_type: str, kind: str = "violation") -> str:
    """Returns the server-authoritative severity for a stored event."""
    event = str(event_type or "").upper().strip()
    event_kind = str(kind or "violation").lower().strip()
    if event_kind in {"interval", "system"} and event not in _BEHAVIOURAL_EVENT_TYPES:
        return "SAFE"
    return EVENT_SEVERITIES.get(event, "LOW")

