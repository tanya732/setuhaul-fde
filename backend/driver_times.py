"""Read driver arrival statements and receiving-window preferences separately."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


CLOCK_PATTERN = (
    r"(?P<hour>[01]?\d|2[0-3])(?::(?P<minute>[0-5]\d))?"
    r"(?:[ \t]*(?P<meridiem>[ap]\.?m)\b\.?)?(?![\w:])"
)
CLOCK = re.compile(r"(?<![\w:])" + CLOCK_PATTERN, re.IGNORECASE)
DATE_AND_CLOCK = r"(?:(?P<date>\d{4}-\d{2}-\d{2})(?:T| +(?:at +)?))?" + CLOCK_PATTERN
DISPLAY_DATE = re.compile(r"\b(\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))\b,?",
                          re.IGNORECASE)
ARRIVAL_PREFIX = (
    r"\b(?:earliest(?: arrival| i can (?:reach|arrive)|(?= (?:about|around|\d)))|"
    r"(?:i (?:can|will|should)|i['’]ll|i expect to) (?:reach|arrive|roll into)|"
    r"reaching|arriving|(?:my )?(?:new )?eta(?:[ :]|$))"
)
ARRIVAL_INTENT = re.compile(ARRIVAL_PREFIX, re.IGNORECASE)
ARRIVAL_CLOCK = re.compile(
    ARRIVAL_PREFIX + r"[: ]*(?:is\s+|at\s+|by\s+)?(?:(?:around|about)\s+)?"
    + DATE_AND_CLOCK + r"(?:\s+(?P<zone>IST))?\s*$",
    re.IGNORECASE,
)
WINDOW_CLOCK = re.compile(r"(?<![\w:])" + DATE_AND_CLOCK, re.IGNORECASE)
BARE_WINDOW = re.compile(DATE_AND_CLOCK + r"(?:\s+IST)?", re.IGNORECASE)
WINDOW_REQUEST = re.compile(
    r"\b(?:slot|appointment|window|reschedule|rebook|availability|"
    r"anything after|anytime after|(?:can|could|may) (?:i|we) (?:get|have|take|book|do)|"
    r"(?:can|could) you (?:check|offer)|(?:i|we) (?:want|prefer|need|would like)|i['’]d like|works)\b",
    re.IGNORECASE,
)
EXISTING_WINDOW = re.compile(r"\b(?:missed|current|old|previous|existing|already booked)\b", re.IGNORECASE)
FLEXIBLE_WINDOW = re.compile(
    r"\b(?:any time (?:works|is fine)|any other (?:slot|window|option)|"
    r"other (?:slots|windows|options)|whenever)\b", re.IGNORECASE,
)
TOMORROW = re.compile(r"\b(?:tomorrow|(?:the )?next day)\b", re.IGNORECASE)
TODAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening))\b", re.IGNORECASE)
CLAUSES = re.compile(r"[,;!?\n]|\.(?=\s|$)|\b(?:but|and)\b", re.IGNORECASE)
AFTER = re.compile(r"\bafter\s*$", re.IGNORECASE)


def without_day(clause: str) -> str:
    return " ".join(TODAY.sub("", TOMORROW.sub("", clause)).split())


def normalize_dates(message: str, reference: datetime) -> str:
    def as_iso(match: re.Match) -> str:
        try:
            day = datetime.strptime(f"{match[1]} {reference.year}", "%d %b %Y").date()
        except ValueError:
            return match[0]
        return day.isoformat()

    return DISPLAY_DATE.sub(as_iso, message)


def clock_time(match: re.Match, *, allow_hour_only: bool = False) -> time | None:
    hour, minute = int(match["hour"]), match["minute"]
    meridiem = match["meridiem"]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem[0].lower() == "p" else 0)
    elif minute is None and not allow_hour_only:
        return None
    return time(hour, int(minute or 0))


def declared_arrival(message: str, base: datetime, *, earlier_tolerance: timedelta = timedelta()) -> datetime | None:
    for clause in CLAUSES.split(normalize_dates(message, base)):
        match = ARRIVAL_CLOCK.search(without_day(clause))
        if not match:
            continue
        clock = clock_time(match)
        if clock is None or (match["zone"] and base.tzname() != "IST" and
                             base.utcoffset() != timedelta(hours=5, minutes=30)):
            continue
        try:
            day = date.fromisoformat(match["date"]) if match["date"] else base.date()
        except ValueError:
            continue
        if not match["date"] and TOMORROW.search(clause):
            day += timedelta(days=1)
        eta = datetime.combine(day, clock, base.tzinfo)
        if not (match["date"] or TODAY.search(clause) or TOMORROW.search(clause)) and eta < base - earlier_tolerance:
            eta += timedelta(days=1)
        if -timedelta(hours=2) <= eta - base <= timedelta(hours=72):
            return eta
    return None


def arrival_evidence(message: str) -> str | None:
    """Extract an arrival statement for the model to interpret, when rules can't parse its time."""
    return next((clause.strip() for clause in CLAUSES.split(message)
                 if ARRIVAL_INTENT.search(clause) and not WINDOW_REQUEST.search(clause)), None)


@dataclass(frozen=True)
class SlotPreference:
    start: datetime
    exact: bool
    same_day: bool

    def allows(self, start: datetime) -> bool:
        if self.exact:
            return start == self.start
        local = start.astimezone(self.start.tzinfo)
        return local >= self.start and (not self.same_day or local.date() == self.start.date())

    @property
    def label(self) -> str:
        if self.exact:
            return f"{self.start:%d %b, %H:%M %Z}"
        if self.same_day:
            if self.start.time() == time():
                return f"{self.start:%d %b}"
            return f"{self.start:%d %b} from {self.start:%H:%M %Z}"
        return f"from {self.start:%d %b, %H:%M %Z}"


def slot_preference(message: str, reference: datetime, arrival: datetime | None) -> SlotPreference | None:
    for raw in CLAUSES.split(normalize_dates(message, reference)):
        clause = without_day(raw)
        asks_for_window = WINDOW_REQUEST.search(clause) or clause.lower().startswith("after ")
        if EXISTING_WINDOW.search(clause) or (ARRIVAL_INTENT.search(raw) and not asks_for_window):
            continue
        tomorrow = bool(TOMORROW.search(raw))
        same_day = tomorrow or bool(TODAY.search(raw))
        day = reference.date() + timedelta(days=tomorrow)
        bare = BARE_WINDOW.fullmatch(clause)
        if asks_for_window:
            candidates = WINDOW_CLOCK.finditer(clause)
        else:
            candidates = (bare,) if bare else ()
        for match in candidates:
            lower_bound = bool(AFTER.search(clause[:match.start()]))
            clock = clock_time(match, allow_hour_only=lower_bound)
            if clock is None:
                continue
            try:
                requested_day = date.fromisoformat(match["date"]) if match["date"] else day
            except ValueError:
                continue
            starts = datetime.combine(requested_day, clock, reference.tzinfo)
            # For unqualified "after 7" on the arrival day, prefer the next 7 o'clock.
            if (lower_bound and not match["minute"] and not match["meridiem"] and clock.hour < 12
                    and arrival and starts < arrival
                    and starts.date() == arrival.astimezone(reference.tzinfo).date()):
                starts += timedelta(hours=12)
            return SlotPreference(starts, exact=not lower_bound, same_day=same_day or bool(match["date"]))
        if same_day:
            return SlotPreference(datetime.combine(day, time(), reference.tzinfo), exact=False, same_day=True)
    return None


def latest_slot_preference(messages: Iterable[str], reference: datetime,
                           arrival: datetime | None) -> SlotPreference | None:
    for message in messages:
        preference = slot_preference(message, reference, arrival)
        if preference is not None or FLEXIBLE_WINDOW.search(message):
            return preference
    return None
