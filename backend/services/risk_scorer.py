"""Server-side risk scorer for in-browser proctoring events.

Computes a tamper-proof integrity and risk score solely from stored database events.
Never trusts any client-provided score.
"""

import logging
from typing import Any, Dict, List, Tuple

from backend.services.proctoring_config import (
    DEFAULT_VIOLATION_WEIGHTS,
    MAX_EPISODES_PER_TYPE,
    MAX_RISK_SCORE,
    resolve_severity,
)

logger = logging.getLogger(__name__)


def calculate_proctoring_risk(
    events: List[Dict[str, Any]],
    weights: Dict[str, int] | None = None,
    max_episodes: int = MAX_EPISODES_PER_TYPE,
    max_score: int = MAX_RISK_SCORE,
) -> Tuple[int, str, Dict[str, Any]]:
    """Calculates proctoring risk score and severity from an event sequence.

    Args:
        events: List of raw proctor event records.
        weights: Custom weights mapping (defaults to DEFAULT_VIOLATION_WEIGHTS).
        max_episodes: Maximum episodes per event type counted toward penalty.
        max_score: Maximum score cap (defaults to 100).

    Returns:
        (risk_score, severity, summary_dict)
        - risk_score: int in [0, max_score]
        - severity: 'SAFE' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL'
        - summary: breakdown of episode counts, points per violation type, total flags
    """
    rule_weights = weights or DEFAULT_VIOLATION_WEIGHTS
    episode_map: Dict[tuple[str, str], Dict[str, Any]] = {}
    safe_events = events or []

    for idx, ev in enumerate(safe_events):
        event_type = str(ev.get("event_type") or ev.get("type") or "").upper().strip()
        kind = str(ev.get("kind") or "violation").lower().strip()
        # Stored events use `timestamp`; in-flight payloads may use `started_at`.
        started_at = str(ev.get("started_at") or ev.get("timestamp") or "")
        meta = ev.get("metadata") or ev.get("meta") or {}
        raw_update = ev.get("is_update", meta.get("is_update", False))
        is_update = raw_update is True or str(raw_update).lower() in {"true", "1", "yes"}

        # Non-violations (like routine interval webcam snapshots or detector announcements) do not carry penalty
        if kind in {"interval", "system"} and event_type not in {"TAB_SWITCH", "FULLSCREEN_EXIT", "PERMISSION_LOST"}:
            continue

        if not event_type:
            continue

        # Collapse repeated/updated records of the same episode into one.
        # The rule engine assigns an episode id that both the start and the
        # episode-ended update carry, so dedupe survives a client timestamp bug
        # or a legacy 1970 timestamp. Timestamp remains the fallback for older
        # stored records that predate episode ids.
        episode_id = meta.get("episode_id") if isinstance(meta, dict) else None
        ep_key = (
            event_type,
            str(episode_id).strip() if episode_id else (started_at or f"__anon_{idx}"),
        )
        existing = episode_map.get(ep_key)
        if existing is None:
            episode_map[ep_key] = ev
            continue

        try:
            existing_duration = float(existing.get("duration_seconds") or 0.0)
        except (TypeError, ValueError):
            existing_duration = 0.0
        try:
            new_duration = float(ev.get("duration_seconds") or 0.0)
        except (TypeError, ValueError):
            new_duration = 0.0

        # Keep the most complete record for the episode: explicit updates
        # win, otherwise retain the longer observed duration.
        if is_update or new_duration >= existing_duration:
            merged = dict(ev)
            # An end update does not re-observe the object; it must not raise
            # the confidence of the original detection.
            try:
                if existing.get("confidence") is not None and ev.get("confidence") is not None:
                    merged["confidence"] = max(
                        float(existing["confidence"]), float(ev["confidence"])
                    )
            except (TypeError, ValueError):
                pass
            episode_map[ep_key] = merged

    episodes_by_type: Dict[str, List[Dict[str, Any]]] = {}
    for (event_type, _key), ev in episode_map.items():
        episodes_by_type.setdefault(event_type, []).append(ev)

    raw_score = 0
    breakdown: Dict[str, Dict[str, Any]] = {}
    total_violations_count = 0

    for event_type, episode_list in episodes_by_type.items():
        count = len(episode_list)
        total_violations_count += count
        weight = rule_weights.get(event_type, 10)  # Default 10 for unlisted violations
        counted = min(count, max_episodes)
        points = counted * weight
        raw_score += points

        breakdown[event_type] = {
            "total_count": count,
            "counted_episodes": counted,
            "weight": weight,
            "points": points,
            "durations": [float(ep.get("duration_seconds") or 0.0) for ep in episode_list],
        }

    capped_score = min(max_score, max(0, raw_score))
    severity = resolve_severity(capped_score)

    summary = {
        "risk_score": capped_score,
        "raw_score": raw_score,
        "severity": severity,
        "total_flags": total_violations_count,
        "breakdown": breakdown,
    }

    return capped_score, severity, summary

