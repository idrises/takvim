from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException

from ..api.routes.clinic import (
    _expand_google_calendar_id,
    _google_calendar_service,
    _google_event_start_to_local_naive,
    _to_google_dt,
    import_enabled_registry_items,
    sync_google_calendar_changes,
)
from ..db.session import SessionLocal
from ..models.user import User, UserRole
from .config import settings
from .google_sync_execution import google_sync_execution_lock

logger = logging.getLogger(__name__)

_SYNC_THREAD: threading.Thread | None = None
_SYNC_STOP_EVENT: threading.Event | None = None
_SYNC_LOCK = threading.Lock()
_BACKFILL_CURSOR_DATE: date | None = None
_LAST_INCREMENTAL_UPDATED_MIN_UTC: datetime | None = None


def _sync_actor(db_session) -> User | None:
    return (
        db_session.query(User)
        .filter(User.role.in_([UserRole.SUPER_ADMIN, UserRole.ADMIN]))
        .order_by(User.id.asc())
        .first()
    )


def _sync_window_start_date() -> date:
    raw = (settings.google_calendar_auto_sync_start_date or "").strip()
    if not raw:
        return date(2011, 1, 1)
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except Exception:
        logger.warning(
            "Invalid GOOGLE_CALENDAR_AUTO_SYNC_START_DATE=%r, fallback to 2011-01-01",
            raw,
        )
        return date(2011, 1, 1)


def _auto_sync_ranges() -> list[tuple[date, date]]:
    """Build short sync windows so auto-sync does not monopolize the lock."""
    global _BACKFILL_CURSOR_DATE

    start_date = _sync_window_start_date()
    days_forward = max(0, int(settings.google_calendar_auto_sync_days_forward))
    today = datetime.now().date()
    window_end = (datetime.now() + timedelta(days=days_forward)).date()

    # Always keep near-future / recent updates fresh.
    recent_days = 45
    recent_start = max(start_date, today - timedelta(days=recent_days))
    ranges: list[tuple[date, date]] = [(recent_start, window_end)]

    # Historical backfill runs in chunks and cycles.
    history_end = recent_start - timedelta(days=1)
    if history_end < start_date:
        return ranges

    chunk_days = 31
    # Scan history from newest to oldest so recent historical edits are picked up
    # quickly after restart.
    if (
        _BACKFILL_CURSOR_DATE is None
        or _BACKFILL_CURSOR_DATE < start_date
        or _BACKFILL_CURSOR_DATE > history_end
    ):
        _BACKFILL_CURSOR_DATE = history_end

    chunk_end = _BACKFILL_CURSOR_DATE
    chunk_start = max(start_date, chunk_end - timedelta(days=chunk_days - 1))
    ranges.append((chunk_start, chunk_end))

    next_cursor = chunk_start - timedelta(days=1)
    _BACKFILL_CURSOR_DATE = history_end if next_cursor < start_date else next_cursor
    return ranges


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _collect_incremental_sync_ranges() -> list[tuple[date, date]]:
    """Collect exact day windows for events changed since last incremental run."""
    global _LAST_INCREMENTAL_UPDATED_MIN_UTC

    registry_items = import_enabled_registry_items()
    if not registry_items:
        _LAST_INCREMENTAL_UPDATED_MIN_UTC = _utc_now()
        return []

    updated_min = _LAST_INCREMENTAL_UPDATED_MIN_UTC
    if updated_min is None:
        # First incremental run: a small lookback window avoids missing very recent edits.
        updated_min = _utc_now() - timedelta(minutes=20)
    upper_bound = _utc_now()

    api = _google_calendar_service()
    changed_days: set[date] = set()

    for registry_item in registry_items:
        calendar_id = _expand_google_calendar_id(registry_item.id or "")
        if not calendar_id:
            continue

        page_token = ""
        seen_page_tokens: set[str] = set()
        while True:
            list_kwargs: dict[str, Any] = {
                "calendarId": calendar_id,
                "singleEvents": True,
                "showDeleted": True,
                "maxResults": 2500,
                "updatedMin": _to_google_dt(updated_min),
            }
            if page_token:
                list_kwargs["pageToken"] = page_token

            effective_time_zone = (settings.google_calendar_timezone or "").strip()
            if effective_time_zone:
                list_kwargs["timeZone"] = effective_time_zone

            payload = api.events().list(**list_kwargs).execute()
            for event in payload.get("items") or []:
                start_dt = _google_event_start_to_local_naive(event.get("start"))
                if start_dt is None:
                    continue
                changed_days.add(start_dt.date())

            next_page_token = str(payload.get("nextPageToken") or "").strip()
            if not next_page_token or next_page_token in seen_page_tokens:
                break
            seen_page_tokens.add(next_page_token)
            page_token = next_page_token

    # Commit watermark only after all calendars have been processed.
    _LAST_INCREMENTAL_UPDATED_MIN_UTC = upper_bound - timedelta(seconds=2)

    # Keep newest days first and cap to avoid monopolizing sync loop.
    ordered_days = sorted(changed_days, reverse=True)[:60]
    return [(day, day) for day in ordered_days]


def _sync_once() -> None:
    key_path = (settings.google_calendar_service_account_json_path or "").strip()
    if not key_path:
        logger.debug("Google auto sync skipped: service account path is empty")
        return

    db = SessionLocal()
    try:
        actor = _sync_actor(db)
        if actor is None:
            logger.warning("Google auto sync skipped: no admin user found")
            return

        ranges = _collect_incremental_sync_ranges()
        if not ranges:
            ranges = _auto_sync_ranges()
        for range_start, range_end in ranges:
            with google_sync_execution_lock(timeout_seconds=3) as acquired:
                if not acquired:
                    logger.info(
                        "Google auto sync skipped: another sync is already running"
                    )
                    return
                result = sync_google_calendar_changes(
                    user=actor,
                    db=db,
                    days_back=0,
                    days_forward=0,
                    max_appointments=0,
                    auto_import_new=True,
                    calendar_ids=[],
                    window_start_date=range_start,
                    window_end_date=range_end,
                )
            logger.info(
                (
                    "Google auto sync completed (%s - %s): scanned=%s imported_new=%s "
                    "synced=%s updated=%s cancelled=%s unchanged=%s missing=%s "
                    "skipped=%s errors=%s"
                ),
                range_start.isoformat(),
                range_end.isoformat(),
                result.scanned,
                result.imported_new,
                result.synced,
                result.updated,
                result.cancelled,
                result.unchanged,
                result.missing,
                result.skipped,
                len(result.errors or []),
            )
    except HTTPException as exc:
        logger.warning("Google auto sync failed with HTTP error: %s", exc.detail)
        db.rollback()
    except Exception:
        logger.exception("Google auto sync failed")
        db.rollback()
    finally:
        db.close()


def _auto_sync_runner(stop_event: threading.Event) -> None:
    interval = max(1, int(settings.google_calendar_auto_sync_interval_seconds))
    logger.info(
        (
            "Google auto sync runner started "
            "(interval=%ss, start_date=%s, days_forward=%s, max_appointments=0, chunked_backfill=true)"
        ),
        interval,
        _sync_window_start_date().isoformat(),
        max(0, int(settings.google_calendar_auto_sync_days_forward)),
    )

    while not stop_event.is_set():
        started = time.monotonic()
        _sync_once()
        elapsed = time.monotonic() - started
        wait_seconds = max(0.0, interval - elapsed)
        if stop_event.wait(wait_seconds):
            break

    logger.info("Google auto sync runner stopped")


def start_google_auto_sync() -> None:
    global _SYNC_THREAD, _SYNC_STOP_EVENT

    with _SYNC_LOCK:
        if not settings.google_calendar_auto_sync_enabled:
            logger.info("Google auto sync disabled by config")
            return
        if _SYNC_THREAD is not None and _SYNC_THREAD.is_alive():
            return

        _SYNC_STOP_EVENT = threading.Event()
        _SYNC_THREAD = threading.Thread(
            target=_auto_sync_runner,
            args=(_SYNC_STOP_EVENT,),
            daemon=True,
            name="google-auto-sync",
        )
        _SYNC_THREAD.start()


def stop_google_auto_sync() -> None:
    global _SYNC_THREAD, _SYNC_STOP_EVENT

    with _SYNC_LOCK:
        if _SYNC_STOP_EVENT is not None:
            _SYNC_STOP_EVENT.set()
        thread = _SYNC_THREAD
        _SYNC_THREAD = None
        _SYNC_STOP_EVENT = None

    if thread is not None and thread.is_alive():
        thread.join(timeout=3.0)
