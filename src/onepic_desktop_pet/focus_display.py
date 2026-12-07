"""验证当天只读区间，延后显示尚未开始的记录，过滤过期实时状态。

Read-only cross-device focus display projection.

This module is deliberately separate from the existing focus statistics and
sync paths.  It accepts the immutable interval facts that are already present
in the client, clips them to the current Beijing calendar day and returns the
union length.  It never writes a fact, updates a cache, calls an RPC or
changes a timer.  Callers can therefore use it for the two live display
surfaces without changing reports, weekly statistics or leaderboard values.
Closed intervals whose end accidentally runs ahead of the local clock are
clipped to the current display moment in a new in-memory value only; the
durable FocusSession fact remains unchanged and the strict shared aggregator
continues to report the data-quality error. An interval starting ahead of the
clock contributes only after its start, while other intervals keep advancing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import Any

from .focus_segments import (
    BEIJING_TIMEZONE,
    FocusSegment,
    aggregate_focus_time,
    as_beijing,
    segment_from_record,
)
from .time_service import parse_server_datetime


class CrossDeviceDisplayDataError(ValueError):
    """The read-only interval payload cannot be trusted for display."""


def _is_bucket_rounding_mismatch(error: str) -> bool:
    """Recognise aggregate-only bucket rounding diagnostics.

    ``aggregate_focus_time`` calculates the union total from each merged
    interval, then independently truncates every hour/day fragment to whole
    seconds.  A fractional-second interval crossing a bucket boundary can
    therefore produce e.g. ``13575!=13576`` even though the underlying union
    is valid.  This is a projection diagnostic, not a bad interval fact.
    """

    return error.startswith(("hourly_mismatch:", "daily_mismatch:"))


def _payload_rows(session_rows: Any) -> list[Any]:
    """Extract rows from the response shape used by ``lili_sync_focus_segments``."""

    if isinstance(session_rows, Mapping):
        if "segments" not in session_rows:
            raise CrossDeviceDisplayDataError("focus display payload missing segments")
        session_rows = session_rows.get("segments")
    if not isinstance(session_rows, (list, tuple)):
        raise CrossDeviceDisplayDataError("focus display payload is not a list")
    return list(session_rows)


def _display_safe_segment(segment: FocusSegment, moment: datetime) -> FocusSegment:
    """Return a display-only safe copy of one parsed interval.

    A closed record can occasionally arrive with an end time ahead of the
    local clock when a timer checkpoint and a pause/idle transition race.
    Cap the end at ``moment`` only after the interval has started, so a
    future interval keeps its original bounds.
    """

    if segment.start_at <= moment and segment.validation_error(moment) == "future_end":
        return replace(segment, end_at=moment)
    return segment


def _normalise_rows(
    user_id: str,
    session_rows: Any,
    *,
    now: datetime,
    clip_future_ends: bool = True,
) -> list[FocusSegment]:
    """Validate without mutating the supplied rows or FocusSegment objects."""

    account_id = str(user_id or "").strip()
    if not account_id:
        raise CrossDeviceDisplayDataError("focus display requires an account id")
    rows: list[FocusSegment] = []
    for index, raw in enumerate(_payload_rows(session_rows)):
        if isinstance(raw, FocusSegment):
            # FocusSegment.normalized() returns a new immutable value.
            try:
                normalized = raw.normalized()
                rows.append(_display_safe_segment(normalized, now) if clip_future_ends else normalized)
            except (TypeError, ValueError, OverflowError) as exc:
                raise CrossDeviceDisplayDataError(
                    f"invalid focus display interval:{index}"
                ) from exc
            continue
        if not isinstance(raw, Mapping):
            raise CrossDeviceDisplayDataError(f"invalid focus display row:{index}")
        row_user_id = str(raw.get("user_id") or "").strip()
        if row_user_id and row_user_id != account_id:
            raise CrossDeviceDisplayDataError(f"focus display account mismatch:{index}")
        parsed = segment_from_record(dict(raw), index)
        if parsed is None:
            raise CrossDeviceDisplayDataError(f"invalid focus display interval:{index}")
        rows.append(_display_safe_segment(parsed, now) if clip_future_ends else parsed)
    return rows


def prepare_today_display_rows(
    user_id: str, now: datetime, session_rows: Iterable[FocusSegment | Mapping[str, Any]],
) -> list[FocusSegment]:
    """Validate ALL history before retaining only today's overlapping rows.

    Keep future end timestamps intact: the existing per-tick projection clips
    them at each new moment. Retain structurally valid future starts for the
    same day so they can enter the union later without refreshing history.
    Date filtering still follows validation of account ownership and shape.
    """
    moment = as_beijing(now)
    rows = _normalise_rows(user_id, session_rows, now=moment, clip_future_ends=False)
    for segment in rows:
        error = segment.validation_error(max(moment, segment.start_at))
        if error and error != "future_end":
            raise CrossDeviceDisplayDataError(f"focus display interval validation failed: {error}")
    start = datetime.combine(moment.date(), time.min, tzinfo=BEIJING_TIMEZONE)
    end = start + timedelta(days=1)
    return [segment for segment in rows if segment.start_at < end
            and (segment.end_at is None or segment.end_at > start)]


def live_projection_rows(
    user_id: str,
    projection: Any,
    *,
    now: datetime,
) -> list[FocusSegment]:
    """Validate the small per-device live projection for display only.

    Active rows remain open intervals and recently stopped rows carry a
    display-only ``end_at`` bridge.  The result is made of immutable
    ``FocusSegment`` values in memory; it is never merged into the local
    analytics ledger or uploaded as a FocusSession fact.
    """

    if not isinstance(projection, Mapping) or "devices" not in projection:
        raise CrossDeviceDisplayDataError("focus live projection missing devices")
    devices = projection.get("devices")
    if not isinstance(devices, (list, tuple)):
        raise CrossDeviceDisplayDataError("focus live projection devices is not a list")
    account_id = str(user_id or "").strip()
    if not account_id:
        raise CrossDeviceDisplayDataError("focus live projection requires an account id")
    moment = as_beijing(now)
    freshness: int | None = None
    if "server_timestamp" in projection and "fresh_for_seconds" in projection:
        try:
            raw_freshness = projection["fresh_for_seconds"]
            if isinstance(raw_freshness, bool):
                raise ValueError("boolean freshness")
            freshness = min(120, int(raw_freshness))
            if freshness <= 0 or parse_server_datetime(projection["server_timestamp"]) is None:
                raise ValueError("invalid freshness metadata")
        except (TypeError, ValueError, OverflowError) as exc:
            raise CrossDeviceDisplayDataError("invalid focus live freshness metadata") from exc
    rows: list[FocusSegment] = []
    seen_devices: set[str] = set()
    for index, raw in enumerate(devices):
        if not isinstance(raw, Mapping):
            raise CrossDeviceDisplayDataError(f"invalid focus live projection row:{index}")
        row_user_id = str(raw.get("user_id") or "").strip()
        if row_user_id and row_user_id != account_id:
            raise CrossDeviceDisplayDataError(f"focus live projection account mismatch:{index}")
        device_id = str(raw.get("device_id") or "").strip()
        if not device_id or device_id in seen_devices:
            raise CrossDeviceDisplayDataError(f"invalid focus live projection device:{index}")
        seen_devices.add(device_id)
        session_id = str(raw.get("session_id") or "").strip()
        if not session_id:
            raise CrossDeviceDisplayDataError(f"invalid focus live projection session:{index}")
        is_live = bool(raw.get("live", raw.get("working", False)))
        end_at = None if is_live else raw.get("end_at")
        if not is_live and not end_at:
            raise CrossDeviceDisplayDataError(f"stopped focus live projection missing end:{index}")
        if freshness is not None:
            evidence = parse_server_datetime(raw.get("last_seen_at") if is_live else end_at)
            if evidence is None:
                raise CrossDeviceDisplayDataError(f"invalid focus live freshness evidence:{index}")
            if (moment - evidence).total_seconds() > freshness:
                continue
        candidate = {
            "user_id": account_id,
            "segment_id": f"display-live-device:{device_id}",
            "session_id": session_id,
            "start_at": raw.get("start_at") or raw.get("session_started_at"),
            "end_at": end_at,
            "device_id": device_id,
        }
        parsed = segment_from_record(candidate, index)
        if parsed is None:
            raise CrossDeviceDisplayDataError(f"invalid focus live projection interval:{index}")
        rows.append(_display_safe_segment(parsed, moment))
    return rows


def get_cross_device_today_display_seconds(
    user_id: str,
    now: datetime,
    session_rows: Iterable[FocusSegment | Mapping[str, Any]] | Mapping[str, Any],
    *,
    active_session: FocusSegment | Mapping[str, Any] | None = None,
) -> int:
    """Return today's account-wide display seconds from immutable intervals.

    ``session_rows`` is normally the already-fetched server interval payload
    (or the account-scoped local copy of those facts).  The half-open window is
    Beijing local ``[00:00, now)``.  Overlapping intervals from two devices
    are counted once.  A current local session can be supplied separately and
    is clipped at ``now`` without persisting an end timestamp.

    The function is intentionally pure with respect to application state.  A
    malformed row, foreign-account row or invalid interval raises
    :class:`CrossDeviceDisplayDataError`; the UI caller must then keep its
    existing stable value.
    """

    moment = as_beijing(now)
    day_start = datetime.combine(moment.date(), time.min, tzinfo=BEIJING_TIMEZONE)
    rows = _normalise_rows(user_id, session_rows, now=moment)
    if active_session is not None:
        active_rows = _normalise_rows(user_id, [active_session], now=moment)
        rows.extend(active_rows)

    started_rows = (segment for segment in rows if segment.start_at <= moment)
    aggregate = aggregate_focus_time(started_rows, day_start, moment, now=moment)
    # Closed future-end rows were clipped to ``moment`` by the
    # display-only normalizer above.  Only the derived bucket sums are
    # tolerated here: the display must use the union total, rather than
    # falling back to a stale cached value when subsecond truncation makes a
    # bucket sum differ by a second.  FocusSession and the shared aggregator
    # remain untouched.
    errors = tuple(
        error
        for error in aggregate.errors
        if not _is_bucket_rounding_mismatch(error)
    )
    if errors:
        raise CrossDeviceDisplayDataError(
            "focus display interval validation failed: "
            + ",".join(errors[:4])
        )
    return max(0, int(aggregate.total_seconds))


__all__ = [
    "CrossDeviceDisplayDataError",
    "prepare_today_display_rows",
    "get_cross_device_today_display_seconds",
    "live_projection_rows",
]
