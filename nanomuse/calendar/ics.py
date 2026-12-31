"""A small iCalendar (RFC 5545) reader: the events in a feed, expanded over a window.

Every calendar people use can hand out a private ``.ics`` link — Google, Outlook, iCloud,
Fastmail, Nextcloud — and reading one needs no OAuth dance, which is why this is the
connector. What is read: VEVENT summary, times (with TZID, UTC and all-day forms),
location, description, RRULE with EXDATE, RDATE and RECURRENCE-ID overrides, CANCELLED
status. What is not: RDATE's PERIOD form (an occurrence that carries its own end), VTODO,
VJOURNAL, alarms, attendees.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rruleset, rrulestr

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
# Windows / Outlook time zone names, the ones that show up in real feeds.
_TZ_ALIASES = {
    "china standard time": "Asia/Shanghai",
    "tokyo standard time": "Asia/Tokyo",
    "pacific standard time": "America/Los_Angeles",
    "eastern standard time": "America/New_York",
    "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver",
    "gmt standard time": "Europe/London",
    "w. europe standard time": "Europe/Berlin",
    "central europe standard time": "Europe/Budapest",
    "romance standard time": "Europe/Paris",
    "india standard time": "Asia/Kolkata",
    "singapore standard time": "Asia/Singapore",
    "aus eastern standard time": "Australia/Sydney",
    "utc": "UTC",
    "z": "UTC",
}


@dataclass
class Event:
    """One event as written in the feed (a recurring one is one Event with a rule)."""

    uid: str
    summary: str
    start: datetime
    end: datetime
    all_day: bool = False
    location: str = ""
    description: str = ""
    rrule: str = ""
    exdates: list[datetime] = field(default_factory=list)
    rdates: list[datetime] = field(default_factory=list)
    recurrence_id: datetime | None = None  # this VEVENT replaces one occurrence of ``uid``
    calendar: str = ""
    cancelled: bool = False
    transparent: bool = False
    sequence: int = 0
    revision_time: datetime | None = None
    duration_value: str = ""  # raw DURATION text, when the feed used DURATION instead of DTEND

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


@dataclass(order=True)
class Occurrence:
    """An event on a particular day: what the agenda is made of."""

    start: datetime
    end: datetime
    summary: str = field(compare=False)
    all_day: bool = field(default=False, compare=False)
    location: str = field(default="", compare=False)
    description: str = field(default="", compare=False)
    calendar: str = field(default="", compare=False)
    uid: str = field(default="", compare=False)
    transparent: bool = field(default=False, compare=False)

    def to_dict(self) -> dict[str, object]:
        return {
            "uid": self.uid,
            "summary": self.summary,
            "start": self.start.isoformat(timespec="minutes"),
            "end": self.end.isoformat(timespec="minutes"),
            "all_day": self.all_day,
            "location": self.location,
            "description": self.description,
            "calendar": self.calendar,
        }


# ---------------------------------------------------------------------------- parsing
def unfold(text: str) -> list[str]:
    """Content lines: a line that starts with a space or tab continues the one before."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def unescape(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _split_unquoted(raw: str, separator: str) -> list[str] | None:
    """Split on a delimiter that is outside double quotes, or return None if a quote is open."""
    parts: list[str] = []
    start = 0
    quoted = False
    for index, char in enumerate(raw):
        if char == '"':
            quoted = not quoted
        elif char == separator and not quoted:
            parts.append(raw[start:index])
            start = index + 1
    if quoted:
        return None
    parts.append(raw[start:])
    return parts


def _content_line(line: str) -> tuple[str, str, str] | None:
    """Split ``name[;params]:value`` without treating colons inside quoted params as delimiters."""
    end = 0
    while end < len(line) and line[end].isascii() and (line[end].isalnum() or line[end] == "-"):
        end += 1
    if end == 0 or end == len(line):
        return None
    if line[end] == ":":
        return line[:end], "", line[end + 1 :]
    if line[end] != ";":
        return None
    quoted = False
    for index in range(end, len(line)):
        char = line[index]
        if char == '"':
            quoted = not quoted
        elif char == ":" and not quoted:
            return line[:end], line[end:index], line[index + 1 :]
    return None


def _params(raw: str) -> dict[str, str]:
    params: dict[str, str] = {}
    parts = _split_unquoted(raw.lstrip(";"), ";")
    if parts is None:
        return params
    for part in parts:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return params


def zone(name: str | None, default: tzinfo) -> tzinfo:
    """The tzinfo for a TZID, falling back to ``default`` for names we cannot place."""
    if not name:
        return default
    alias = _TZ_ALIASES.get(name.strip().lower())
    for candidate in (alias, name, name.split("/", 1)[-1] if "/" in name else None):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return default


def parse_dt(value: str, params: dict[str, str], default_tz: tzinfo) -> tuple[datetime, bool]:
    """An iCalendar DATE or DATE-TIME → (aware datetime, is_date).

    Floating times (no Z, no TZID) are read in ``default_tz`` — the user's zone — which is
    what every calendar app does with them too.
    """
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or (len(value) == 8 and value.isdigit()):
        if not re.fullmatch(r"[0-9]{8}", value):
            raise ValueError(f"bad DATE: {value!r}")
        d = datetime.strptime(value, "%Y%m%d")
        return d.replace(tzinfo=default_tz), True
    if not re.fullmatch(r"[0-9]{8}[Tt][0-9]{6}(?:[Zz])?", value):
        raise ValueError(f"bad DATE-TIME: {value!r}")
    utc = value[-1] in "Zz"
    core = value[:-1] if utc else value
    dt = datetime.strptime(core.upper(), "%Y%m%dT%H%M%S")
    if utc:
        return dt.replace(tzinfo=ZoneInfo("UTC")), False
    return dt.replace(tzinfo=zone(params.get("TZID"), default_tz)), False


def _duration_parts(value: str) -> tuple[int, timedelta]:
    m = _DURATION_RE.match(value.strip())
    if not m:
        raise ValueError(f"bad DURATION: {value!r}")
    g = {k: int(v) for k, v in m.groupdict().items() if v and k != "sign"}
    sign = -1 if m.group("sign") == "-" else 1
    days = sign * (g.get("weeks", 0) * 7 + g.get("days", 0))
    clock = sign * timedelta(
        hours=g.get("hours", 0),
        minutes=g.get("minutes", 0),
        seconds=g.get("seconds", 0),
    )
    return days, clock


def parse_duration(value: str) -> timedelta:
    days, clock = _duration_parts(value)
    return timedelta(days=days) + clock


def _add_duration(start: datetime, value: str) -> datetime:
    """Apply nominal days on the local clock, then exact hours, minutes and seconds in UTC."""
    days, clock = _duration_parts(value)
    shifted = start + timedelta(days=days) if days else start
    if clock:
        shifted = (shifted.astimezone(UTC) + clock).astimezone(start.tzinfo)
    return shifted


def parse_ics(text: str, default_tz: tzinfo, calendar: str = "") -> list[Event]:
    """The VEVENTs in ``text``. Malformed events are skipped, not fatal."""
    events: list[Event] = []
    props: list[tuple[str, dict[str, str], str]] | None = None
    depth = 0  # nesting inside a VEVENT (VALARM is a child component we ignore)
    components: list[list[tuple[str, dict[str, str], str]]] = []
    cancellation = False

    def finish_calendar() -> None:
        for component in components:
            ev = _event(component, default_tz, calendar, cancellation)
            if ev is not None:
                events.append(ev)
        components.clear()

    for line in unfold(text):
        parsed = _content_line(line)
        if parsed is None:
            continue
        raw_name, raw_params, value = parsed
        name, params = raw_name.upper(), _params(raw_params)
        if name == "METHOD" and props is None:
            cancellation = value.upper().strip() == "CANCEL"
        if name == "BEGIN":
            if value.upper() == "VEVENT" and props is None:
                props = []
            elif props is not None:
                depth += 1
            continue
        if name == "END":
            if props is not None and depth:
                depth -= 1
            elif value.upper() == "VEVENT" and props is not None:
                components.append(props)
                props = None
            elif value.upper() == "VCALENDAR":
                finish_calendar()
                cancellation = False
            continue
        if props is not None and not depth:
            props.append((name, params, value))
    finish_calendar()
    return events


def _event(
    props: list[tuple[str, dict[str, str], str]], tz: tzinfo, calendar: str, cancellation: bool
) -> Event | None:
    fields: dict[str, tuple[dict[str, str], str]] = {}
    exdates: list[datetime] = []
    rdates: list[datetime] = []
    for name, params, value in props:
        if name in ("EXDATE", "RDATE"):
            # RDATE is dated on its own line, so it carries its own TZID and may sit in
            # another zone than DTSTART. A PERIOD value ("19970101T180000Z/PT5H30M") gives
            # that one occurrence its own length, which this reader does not keep: it is
            # skipped rather than added with the event's duration, which would be wrong.
            into = exdates if name == "EXDATE" else rdates
            if params.get("VALUE", "").upper() == "PERIOD":
                continue
            for part in value.split(","):
                try:
                    entry = parse_dt(part, params, tz)[0]
                    entry.astimezone(UTC)  # Only keep dates we can compare in the window.
                    into.append(entry)
                except (ValueError, OverflowError):
                    continue
        else:
            fields.setdefault(name, (params, value))
    cancelled = cancellation or fields.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED"
    duration_value = ""
    origin = fields.get("DTSTART")
    if origin is None:
        if not cancelled or "UID" not in fields:
            return None
        # Cancellation messages need only identify the series and, for an exception,
        # the original recurrence. A cancelled master has no display time.
        origin = fields.get("RECURRENCE-ID", ({}, "19700101T000000Z"))
    try:
        start, all_day = parse_dt(origin[1], origin[0], tz)
        if "DTEND" in fields:
            end, _ = parse_dt(fields["DTEND"][1], fields["DTEND"][0], tz)
        elif "DURATION" in fields:
            duration_value = fields["DURATION"][1].strip()
            end = _add_duration(start, duration_value)
        else:
            end = start + (timedelta(days=1) if all_day else timedelta(0))
        if end.astimezone(UTC) < start.astimezone(UTC):
            end = start
        rec_id = None
        if "RECURRENCE-ID" in fields:
            rec_id = parse_dt(fields["RECURRENCE-ID"][1], fields["RECURRENCE-ID"][0], tz)[0]
            rec_id = rec_id.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    try:
        sequence = max(int(fields.get("SEQUENCE", ({}, "0"))[1]), 0)
    except ValueError:
        sequence = 0
    revision_time = None
    stamp = fields.get("LAST-MODIFIED") or fields.get("DTSTAMP")
    if stamp:
        try:
            revision_time = parse_dt(stamp[1], stamp[0], tz)[0].astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    text = lambda key: unescape(fields[key][1]).strip() if key in fields else ""  # noqa: E731
    return Event(
        uid=text("UID") or f"{start.isoformat()}-{text('SUMMARY')}",
        summary=text("SUMMARY") or "(untitled)",
        start=start,
        end=end,
        all_day=all_day,
        location=text("LOCATION"),
        description=text("DESCRIPTION"),
        rrule=fields["RRULE"][1].strip() if "RRULE" in fields else "",
        exdates=exdates,
        rdates=rdates,
        recurrence_id=rec_id,
        calendar=calendar,
        cancelled=cancelled,
        sequence=sequence,
        revision_time=revision_time,
        duration_value=duration_value,
        transparent=text("TRANSP").upper() == "TRANSPARENT",
    )


# ---------------------------------------------------------------------------- expansion
def _overlaps(occ_start: datetime, occ_end: datetime, start: datetime, end: datetime) -> bool:
    # Clocks can show the same local time at both ends of a one-hour meeting.
    occ_start, occ_end = occ_start.astimezone(UTC), occ_end.astimezone(UTC)
    if occ_start == occ_end:
        # A zero-duration VEVENT is an instant: it belongs to the half-open window that
        # contains it, including one starting exactly at the window's left edge.
        return start <= occ_start < end
    return occ_start < end and occ_end > start


def expand(events: list[Event], start: datetime, end: datetime) -> list[Occurrence]:
    """Every occurrence that overlaps [start, end), with revisions and exceptions applied."""
    # An exception identifies the exact original start, in its own subscription. A
    # cancellation and the component it replaces need not be adjacent or in order.
    # Compare instants even when the local clock repeats an hour.
    try:
        start, end = start.astimezone(UTC), end.astimezone(UTC)
    except OverflowError:
        raise ValueError("calendar window cannot be represented in UTC") from None
    components: dict[tuple[str, str, datetime | None], Event] = {}
    oldest = datetime.min.replace(tzinfo=UTC)

    def revision(ev: Event) -> tuple[int, datetime, bool]:
        return ev.sequence, ev.revision_time or oldest, ev.cancelled

    for ev in events:
        original = ev.recurrence_id.astimezone(UTC) if ev.recurrence_id else None
        key = (ev.calendar, ev.uid, original)
        previous = components.get(key)
        if previous is None or revision(ev) >= revision(previous):
            components[key] = ev

    out: list[Occurrence] = []
    for (calendar, uid, original), ev in components.items():
        if ev.cancelled:
            continue
        if original is not None:
            master = components.get((calendar, uid, None))
            if master and master.cancelled:
                continue
            if _overlaps(ev.start, ev.end, start, end):
                out.append(_occurrence(ev, ev.start, ev.end))
            continue
        for occ_start in _starts(ev, start, end):
            try:
                if (calendar, uid, occ_start.astimezone(UTC)) in components:
                    continue
                occ_end = _occurrence_end(ev, occ_start)
                if _overlaps(occ_start, occ_end, start, end):
                    out.append(_occurrence(ev, occ_start, occ_end))
            except OverflowError:
                # A recurrence can run past the representable end even if its master fits.
                continue
    out.sort(key=lambda o: (o.start.astimezone(UTC), o.end.astimezone(UTC)))
    return out


def _occurrence_end(ev: Event, occ_start: datetime) -> datetime:
    """The occurrence's end: nominal DURATION, exact DTEND, or whole all-day dates."""
    if ev.duration_value:
        finish = _add_duration(occ_start, ev.duration_value)
        return occ_start if finish.astimezone(UTC) < occ_start.astimezone(UTC) else finish
    if ev.all_day:
        return occ_start + ev.duration
    if occ_start.astimezone(UTC) == ev.start.astimezone(UTC):
        return ev.end
    exact = ev.end.astimezone(UTC) - ev.start.astimezone(UTC)
    return (occ_start.astimezone(UTC) + exact).astimezone(occ_start.tzinfo)


def _lookback(ev: Event) -> timedelta:
    """How far before a window an occurrence may start and still overlap it."""
    if ev.duration_value:
        days, clock = _duration_parts(ev.duration_value)
        extra = timedelta(days=1) if days else timedelta(0)
        return abs(timedelta(days=days)) + abs(clock) + extra
    if ev.all_day:
        return max(ev.duration, timedelta(0)) + timedelta(days=1)
    exact = abs(ev.end.astimezone(UTC) - ev.start.astimezone(UTC))
    return max(exact, ev.duration, timedelta(0))


def _occurrence(ev: Event, start: datetime, end: datetime) -> Occurrence:
    return Occurrence(
        start=start,
        end=end,
        summary=ev.summary,
        all_day=ev.all_day,
        location=ev.location,
        description=ev.description,
        calendar=ev.calendar,
        uid=ev.uid,
        transparent=ev.transparent,
    )


def _starts(ev: Event, start: datetime, end: datetime) -> list[datetime]:
    if not ev.rrule and not ev.rdates:
        return [] if ev.start in ev.exdates else [ev.start]
    # Occurrences that begin before the window but run into it still count. At the
    # minimum representable date there is no earlier instant to subtract into.
    try:
        earliest = start - _lookback(ev)
    except OverflowError:
        earliest = datetime.min.replace(tzinfo=start.tzinfo)
    rules = rruleset()
    if ev.rrule:
        try:
            text, anchor = _window_rule(_rrule_for(ev), ev.start, earliest)
            rule = rrulestr(text, dtstart=anchor)
        except (ValueError, TypeError, OverflowError):
            # A rule we cannot read still leaves the event itself on the calendar.
            rules.rdate(ev.start)
        else:
            rules.rrule(rule)  # type: ignore[arg-type]
    else:
        # No rule: DTSTART is the one occurrence, and RDATE adds the others.
        rules.rdate(ev.start)
    for rd in ev.rdates:
        rules.rdate(rd if not ev.all_day else rd.replace(tzinfo=ev.start.tzinfo))
    for ex in ev.exdates:
        rules.exdate(ex if not ev.all_day else ex.replace(tzinfo=ev.start.tzinfo))
    try:
        starts = rules.between(earliest, end, inc=True)
    except (ValueError, TypeError, OverflowError):
        return sorted({ev.start, *ev.rdates} - set(ev.exdates))
    # An RDATE may land on an occurrence the rule already made: once, not twice.
    return sorted(set(starts))


def _window_rule(text: str, anchor: datetime, earliest: datetime) -> tuple[str, datetime]:
    """Fast-forward a plain fixed interval without replaying years of past appointments."""
    parts = dict(part.split("=", 1) for part in text.upper().removeprefix("RRULE:").split(";"))
    interval = int(parts.get("INTERVAL", "1"))
    if interval < 1:
        raise ValueError("RRULE INTERVAL must be positive")
    seconds = {"SECONDLY": 1, "MINUTELY": 60, "HOURLY": 3600}.get(parts.get("FREQ", ""))
    if seconds is None or parts.keys() - {"FREQ", "INTERVAL", "COUNT", "UNTIL"}:
        return text, anchor
    # dateutil advances these rules on the event's local clock, including over DST.
    stride = timedelta(seconds=interval * seconds)
    skipped = (earliest.astimezone(anchor.tzinfo) - anchor) // stride
    if skipped <= 0:
        return text, anchor
    if "COUNT" in parts:
        parts["COUNT"] = str(max(0, int(parts["COUNT"]) - skipped))
    return "RRULE:" + ";".join(f"{k}={v}" for k, v in parts.items()), anchor + skipped * stride


def _rrule_for(ev: Event) -> str:
    """The RRULE with an UNTIL that dateutil accepts next to an aware dtstart."""
    rule = ev.rrule if ev.rrule.upper().startswith("RRULE:") else f"RRULE:{ev.rrule}"
    m = re.search(r"UNTIL=(\d{8}(?:T\d{6}Z?)?)", rule, re.IGNORECASE)
    if m:
        raw = m.group(1).upper()
        if len(raw) == 8:
            # a date-only UNTIL: the end of that day in the event's zone
            until = datetime.combine(
                datetime.strptime(raw, "%Y%m%d").date(), time(23, 59, 59), tzinfo=ev.start.tzinfo
            )
        elif raw.endswith("Z"):
            until = datetime.strptime(raw[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=ZoneInfo("UTC"))
        else:
            until = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=ev.start.tzinfo)
        until = until.astimezone(ZoneInfo("UTC"))
        rule = rule.replace(m.group(0), f"UNTIL={until.year:04d}{until:%m%dT%H%M%SZ}")
    return rule


# ---------------------------------------------------------------------------- writing
def _escape(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Content lines are at most 75 octets; longer ones continue on the next line with a space."""
    out: list[str] = []
    data = line.encode("utf-8")
    while len(data) > 74:
        cut = 74
        while cut > 0 and (data[cut] & 0xC0) == 0x80:  # do not split a UTF-8 sequence
            cut -= 1
        out.append(data[:cut].decode("utf-8"))
        data = b" " + data[cut:]
    out.append(data.decode("utf-8"))
    return "\r\n".join(out)


def make_ics(
    summary: str,
    start: datetime,
    end: datetime,
    *,
    all_day: bool = False,
    location: str = "",
    description: str = "",
    uid: str = "",
) -> str:
    """One VEVENT as a file a phone or desktop calendar can import."""
    now = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    uid = uid or f"{now}-{abs(hash((summary, start.isoformat()))) % 10**8:08d}@nanomuse"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//nanoMuse//EN",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{now}",
    ]
    if all_day:
        lines.append(f"DTSTART;VALUE=DATE:{start.year:04d}{start:%m%d}")
        lines.append(f"DTEND;VALUE=DATE:{end.year:04d}{end:%m%d}")
    else:
        for name, dt in (("DTSTART", start), ("DTEND", end)):
            suffix = ""
            if dt.tzinfo is not None:
                dt = dt.astimezone(UTC)
                suffix = "Z"
            lines.append(f"{name}:{dt.year:04d}{dt:%m%dT%H%M%S}{suffix}")
    lines.append(f"SUMMARY:{_escape(summary)}")
    if location:
        lines.append(f"LOCATION:{_escape(location)}")
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def day_bounds(day: date, tz: tzinfo) -> tuple[datetime, datetime]:
    """The half-open interval [start, end) covering ``day`` in ``tz``."""
    start = datetime.combine(day, time.min, tzinfo=tz)
    try:
        end = start + timedelta(days=1)
    except OverflowError:
        raise ValueError(
            f"calendar day {day.isoformat()} cannot be represented: its exclusive end "
            "is after 9999-12-31"
        ) from None
    if day == date.min and (start.utcoffset() or timedelta()) > timedelta():
        raise ValueError(f"calendar day {day.isoformat()} cannot be represented in UTC")
    return start, end


__all__ = [
    "Event",
    "Occurrence",
    "day_bounds",
    "expand",
    "make_ics",
    "parse_dt",
    "parse_duration",
    "parse_ics",
    "unescape",
    "unfold",
    "zone",
]
