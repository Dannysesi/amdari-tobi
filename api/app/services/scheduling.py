from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import phonenumbers
from phonenumbers import timezone as pn_timezone

LAGOS_TZ = ZoneInfo("Africa/Lagos")

# Regions mapped per ISO country code for the Nigerian-time window.
NA_COUNTRIES = frozenset({"US", "CA"})
EU_COUNTRIES = frozenset(
    {
        "GB",
        "IE",
        "FR",
        "DE",
        "ES",
        "IT",
        "NL",
        "BE",
        "PT",
        "AT",
        "CH",
        "SE",
        "NO",
        "DK",
        "FI",
        "PL",
        "CZ",
        "GR",
        "RO",
        "HU",
        "BG",
        "HR",
        "SK",
        "SI",
        "LT",
        "LV",
        "EE",
        "LU",
        "CY",
        "MT",
        "IS",
    }
)

LOCAL_WINDOW_START = time(9, 0)
LOCAL_WINDOW_END = time(20, 0)


@dataclass(frozen=True)
class ParsedPhone:
    valid: bool
    e164: str | None
    country: str | None
    region: str
    timezones: list[str]


def region_for_country(country: str | None) -> str:
    if not country:
        return "OTHER"
    code = country.strip().upper()
    if code in NA_COUNTRIES:
        return "NA"
    if code in EU_COUNTRIES:
        return "EU"
    return "OTHER"


def parse_phone(raw_phone: str | None, default_country: str | None = None) -> ParsedPhone:
    fallback_country = default_country.strip().upper() if default_country else None
    fallback_region = region_for_country(fallback_country)
    if not raw_phone or not raw_phone.strip():
        return ParsedPhone(
            valid=False, e164=None, country=fallback_country, region=fallback_region, timezones=[]
        )

    cleaned = raw_phone.strip()
    region_hint = fallback_country if fallback_country and len(fallback_country) == 2 else None
    try:
        parsed = phonenumbers.parse(cleaned, region_hint)
    except phonenumbers.NumberParseException:
        return ParsedPhone(
            valid=False, e164=None, country=fallback_country, region=fallback_region, timezones=[]
        )

    if not phonenumbers.is_valid_number(parsed):
        return ParsedPhone(
            valid=False, e164=None, country=fallback_country, region=fallback_region, timezones=[]
        )

    e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    detected_country = phonenumbers.region_code_for_number(parsed) or fallback_country
    tz_names = [
        tz
        for tz in pn_timezone.time_zones_for_number(parsed)
        if tz and tz != "Etc/Unknown"
    ]
    # Keep deterministic ordering while removing duplicates.
    deduped_tz = list(dict.fromkeys(tz_names))
    return ParsedPhone(
        valid=True,
        e164=e164,
        country=detected_country,
        region=region_for_country(detected_country),
        timezones=deduped_tz,
    )


def _window_for_region(region: str, settings: object) -> tuple[time, time]:
    if region == "NA":
        return settings.na_start, settings.na_end  # type: ignore[attr-defined]
    # EU and OTHER both use the EU window.
    return settings.eu_start, settings.eu_end  # type: ignore[attr-defined]


def _time_in_window(current: time, start: time, end: time) -> bool:
    return start <= current < end


def _all_zones_open(dt_utc: datetime, tz_names: list[str]) -> bool:
    for name in tz_names:
        local_dt = dt_utc.astimezone(ZoneInfo(name))
        if not _time_in_window(local_dt.time(), LOCAL_WINDOW_START, LOCAL_WINDOW_END):
            return False
    return True


def is_within_calling_hours(
    dt_utc: datetime,
    region: str,
    tz_names: list[str],
    settings: object,
) -> bool:
    if not tz_names:
        return False
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)
    lagos_dt = dt_utc.astimezone(LAGOS_TZ)
    win_start, win_end = _window_for_region(region, settings)
    if not _time_in_window(lagos_dt.time(), win_start, win_end):
        return False
    return _all_zones_open(dt_utc, tz_names)


def next_allowed_time(
    dt_utc: datetime,
    region: str,
    tz_names: list[str],
    settings: object,
    max_days: int = 14,
) -> datetime:
    """Return the earliest UTC timestamp >= dt_utc that satisfies both calling-hour rules.

    Rule 1: Nigeria (Africa/Lagos) window for region (EU/OTHER or NA).
    Rule 2: 09:00-20:00 local time in every timezone mapped to the phone number.
    """
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)
    else:
        dt_utc = dt_utc.astimezone(UTC)

    if not tz_names:
        return dt_utc

    if is_within_calling_hours(dt_utc, region, tz_names, settings):
        return dt_utc

    win_start, win_end = _window_for_region(region, settings)
    zones = [ZoneInfo(name) for name in tz_names]

    # Walk forward in 1-minute steps across candidate windows only.
    # For DST transitions and multi-timezone countries, jumping straight to the next
    # boundary keeps this both exact and very fast (typically < 10 iterations).
    candidate = dt_utc.replace(second=0, microsecond=0)
    if candidate < dt_utc:
        candidate += timedelta(minutes=1)

    horizon = dt_utc + timedelta(days=max_days)
    while candidate <= horizon:
        lagos_dt = candidate.astimezone(LAGOS_TZ)
        if lagos_dt.time() < win_start:
            next_lagos = lagos_dt.replace(
                hour=win_start.hour, minute=win_start.minute, second=0, microsecond=0
            )
            candidate = next_lagos.astimezone(UTC)
            continue
        if lagos_dt.time() >= win_end:
            next_day = (lagos_dt + timedelta(days=1)).replace(
                hour=win_start.hour, minute=win_start.minute, second=0, microsecond=0
            )
            candidate = next_day.astimezone(UTC)
            continue

        # Inside Lagos window: check every local timezone and jump past the latest 09:00
        # or to tomorrow's 09:00 if any timezone is already at/past 20:00.
        jump_to: datetime | None = None
        for tz in zones:
            local_dt = candidate.astimezone(tz)
            if local_dt.time() < LOCAL_WINDOW_START:
                target = local_dt.replace(
                    hour=LOCAL_WINDOW_START.hour,
                    minute=LOCAL_WINDOW_START.minute,
                    second=0,
                    microsecond=0,
                ).astimezone(UTC)
                if jump_to is None or target > jump_to:
                    jump_to = target
            elif local_dt.time() >= LOCAL_WINDOW_END:
                target = (local_dt + timedelta(days=1)).replace(
                    hour=LOCAL_WINDOW_START.hour,
                    minute=LOCAL_WINDOW_START.minute,
                    second=0,
                    microsecond=0,
                ).astimezone(UTC)
                if jump_to is None or target > jump_to:
                    jump_to = target

        if jump_to is None:
            return candidate
        # Ensure strictly forward progress across unusual DST fall-back moments.
        candidate = max(jump_to, candidate + timedelta(minutes=1))

    return candidate


def format_local_time(dt_utc: datetime, tz_names: list[str]) -> str:
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)
    tz_name = tz_names[0] if tz_names else "UTC"
    local_dt = dt_utc.astimezone(ZoneInfo(tz_name))
    return local_dt.strftime("%Y-%m-%d %H:%M %Z")


def next_day_different_slot(
    now_utc: datetime,
    region: str,
    tz_names: list[str],
    settings: object,
) -> datetime:
    """Schedule a No-answer retry for the next day at a different time of day."""
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)
    lagos_now = now_utc.astimezone(LAGOS_TZ)
    win_start, win_end = _window_for_region(region, settings)
    start_minutes = win_start.hour * 60 + win_start.minute
    end_minutes = win_end.hour * 60 + win_end.minute
    span = max(60, end_minutes - start_minutes)
    midpoint = start_minutes + span // 2
    now_minutes = lagos_now.hour * 60 + lagos_now.minute

    # If called early in the window, try later the next day; otherwise try earlier.
    target_minutes = (
        start_minutes + int(span * 0.7) if now_minutes < midpoint else start_minutes + 30
    )
    target_hour, target_min = divmod(min(target_minutes, end_minutes - 30), 60)
    next_lagos = (lagos_now + timedelta(days=1)).replace(
        hour=target_hour, minute=target_min, second=0, microsecond=0
    )
    candidate_utc = next_lagos.astimezone(UTC)
    if not tz_names:
        return candidate_utc
    return next_allowed_time(candidate_utc, region, tz_names, settings)


def parse_callback_at(
    callback_at_str: str | None,
    tz_names: list[str],
    region: str,
    settings: object,
    now_utc: datetime,
) -> datetime | None:
    """Parse YYYY-MM-DD HH:MM in the lead's primary timezone.

    Returns a UTC datetime within permitted hours if valid and within 14 days, else None.
    """
    if not callback_at_str or not callback_at_str.strip() or not tz_names:
        return None
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    raw = callback_at_str.strip()
    try:
        naive = datetime.strptime(raw, "%Y-%m-%d %H:%M")
    except ValueError:
        return None

    local_dt = naive.replace(tzinfo=ZoneInfo(tz_names[0]))
    utc_dt = local_dt.astimezone(UTC)
    if utc_dt <= now_utc:
        return None
    if utc_dt > now_utc + timedelta(days=14):
        return None
    return next_allowed_time(utc_dt, region, tz_names, settings)
