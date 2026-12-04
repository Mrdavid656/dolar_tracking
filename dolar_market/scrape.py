"""Query every source and append one row per bank to data/rates.csv.

Usage: python -m dolar_market.scrape [--if-older-than MINUTES] [--once-per-slot] [--scheduled-by CRON]

With --if-older-than the reading is taken only when the latest saved one is older
than that. It lets two schedulers back each other up (GitHub's and a computer's)
without both saving a reading for the same slot.

With --once-per-slot the reading is taken only when none was saved since the start
of the current slot (the latest of READING_TIMES). The backup computer uses it: when
it starts late, the slot's reading is already there and it only fills in sources.

With --scheduled-by, the cron expression that started the run (in UTC, as GitHub
gives it), no reading is taken when the run started over MAX_DELAY after the time
that expression names. GitHub sometimes delivers a scheduled run many hours late,
and its reading would land between two slots and make the next one be skipped.
"""

import argparse
import sys
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from .models import Quote, Reading, Row
from .sources import SOURCES, Source
from .storage import CSV_PATH, append_rows, read_readings

BOLIVIA = timezone(timedelta(hours=-4))  # Bolivia has no daylight saving time
VALID_RANGE = (5, 50)  # Bs per dollar; anything outside means the site changed
ATTEMPTS = 2
MAX_DELAY = timedelta(hours=1)  # how late a scheduled run may start and still take its reading
# Bolivia time at which each scheduled reading's slot begins; the clocks (rates.yml,
# apps_script/triggers.gs) fire a few minutes after these.
READING_TIMES = ((7, 0), (19, 0))


class Result(NamedTuple):
    """What a source returned: its quote or the reason it failed."""

    bank: str
    quote: Quote | None = None
    error: str | None = None


# --- Pure functions ------------------------------------------------------------


def problem(quote: Quote) -> str | None:
    """Return why the quote is not credible, or None if it is valid."""
    present = tuple(v for v in quote if v is not None)
    out_of_range = tuple(v for v in present if not VALID_RANGE[0] <= v <= VALID_RANGE[1])
    if not present:
        return "no value found on the page"
    if out_of_range:
        return f"values out of range: {list(out_of_range)}"
    return None


def is_recent(reading: Reading, now: datetime, max_age: timedelta) -> bool:
    return now - datetime.fromisoformat(reading.timestamp) <= max_age


def slot_start(now: datetime, times: Iterable[tuple[int, int]] = READING_TIMES) -> datetime:
    """When the current slot began: the latest scheduled reading time at or before now."""
    today = (now.replace(hour=hour, minute=minute, second=0, microsecond=0) for hour, minute in times)
    return max(t if t <= now else t - timedelta(days=1) for t in today)


def in_current_slot(reading: Reading, now: datetime) -> bool:
    return datetime.fromisoformat(reading.timestamp) >= slot_start(now)


def skip_reason(latest: Reading | None, now: datetime, max_age: int | None, per_slot: bool) -> str | None:
    """Why no reading should be taken now, or None to take it."""
    if latest is None:
        return None
    if max_age is not None and is_recent(latest, now, timedelta(minutes=max_age)):
        return f"Reading {latest.timestamp} is under {max_age} minutes old; not taking another."
    if per_slot and in_current_slot(latest, now):
        return f"Reading {latest.timestamp} already covers the slot that began at {slot_start(now):%H:%M}; not taking another."
    return None


def delay(cron: str, now: datetime) -> timedelta:
    """How long ago the daily time named by a "minute hour * * *" expression last came."""
    minute, hour = map(int, cron.split()[:2])
    return (now - now.replace(hour=hour, minute=minute, second=0, microsecond=0)) % timedelta(days=1)


def to_rows(timestamp: str, results: Iterable[Result]) -> tuple[Row, ...]:
    return tuple(Row(timestamp, r.bank, r.quote) for r in results if r.quote)


def report_line(result: Result) -> str:
    if result.quote is None:
        return f"FAIL  {result.bank:22} {result.error}"
    q = result.quote
    return f"OK    {result.bank:22} buy={q.buy} sell={q.sell} official={q.official}"


# --- Effects: network, clock and disk -------------------------------------------


def attempt(bank: str, get_quote: Source) -> Result:
    """Query a source once. Never raises."""
    try:
        quote = get_quote()
    except Exception as e:  # one broken source must not take down the others
        return Result(bank, error=f"{type(e).__name__}: {e}")
    error = problem(quote)
    return Result(bank, error=error) if error else Result(bank, quote)


def query(bank: str, get_quote: Source, attempts: int = ATTEMPTS) -> Result:
    """Query a source, retrying while it fails and attempts remain."""
    result = attempt(bank, get_quote)
    if result.quote or attempts <= 1:
        return result
    return query(bank, get_quote, attempts - 1)


def query_all(sources: Mapping[str, Source]) -> tuple[Result, ...]:
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        return tuple(pool.map(lambda pair: query(*pair), sources.items()))


def now_in_bolivia() -> str:
    return datetime.now(BOLIVIA).replace(microsecond=0).isoformat()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Take a reading of every source.")
    parser.add_argument("--if-older-than", type=int, metavar="MINUTES", help="skip when the latest reading is newer")
    parser.add_argument("--scheduled-by", metavar="CRON", help="skip when this daily UTC schedule came long ago")
    parser.add_argument("--once-per-slot", action="store_true", help="skip when a reading exists since 07:00 or 19:00")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    late_by = delay(args.scheduled_by, datetime.now(timezone.utc)) if args.scheduled_by else timedelta(0)
    if late_by > MAX_DELAY:
        print(f"This run was scheduled by '{args.scheduled_by}' and started {late_by} late; not taking a reading.")
        return 0
    checks_latest = args.if_older_than is not None or args.once_per_slot
    readings = read_readings() if checks_latest and CSV_PATH.exists() else ()
    reason = skip_reason(readings[-1] if readings else None, datetime.now(BOLIVIA), args.if_older_than, args.once_per_slot)
    if reason:
        print(reason)
        return 0
    results = query_all(SOURCES)
    rows = to_rows(now_in_bolivia(), results)
    append_rows(rows)
    print("\n".join(map(report_line, results)))
    print(f"\n{len(rows)}/{len(SOURCES)} sources saved to {CSV_PATH}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
