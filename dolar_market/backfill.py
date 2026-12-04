"""Fill in the sources missing from the latest reading, querying them from this machine.

Usage: python -m dolar_market.backfill

Some sites refuse connections from GitHub's servers. This script is meant to run
on a computer in Bolivia after each scheduled reading: it queries only the sources
that reading lacks and appends them with the reading's own timestamp, so they join
it. It does nothing when the reading is complete or belongs to an earlier slot (a
quote taken after the next scheduled time would describe a different reading).

Exits with status 2 when sources are still missing after querying them, so the
caller can try again later.
"""

import sys
from collections.abc import Sequence
from datetime import datetime

from .analysis import missing_sources
from .models import Row
from .scrape import BOLIVIA, in_current_slot, query_all, report_line, slot_start, to_rows
from .sources import SOURCES
from .storage import append_rows, read_readings

INCOMPLETE = 2  # exit status: some sources did not answer, worth retrying later


def exit_status(missing: Sequence[str], rows: Sequence[Row]) -> int:
    return 0 if len(rows) == len(missing) else INCOMPLETE


def main() -> int:
    latest = read_readings()[-1]
    missing = missing_sources(latest, SOURCES)
    if not missing:
        print(f"Reading {latest.timestamp} is complete; nothing to backfill.")
        return 0
    now = datetime.now(BOLIVIA)
    if not in_current_slot(latest, now):
        print(f"Reading {latest.timestamp} is from before {slot_start(now):%H:%M}; not backfilling {', '.join(missing)}.")
        return 0
    results = query_all({name: SOURCES[name] for name in missing})
    rows = to_rows(latest.timestamp, results)
    append_rows(rows)
    print("\n".join(map(report_line, results)))
    print(f"\n{len(rows)}/{len(missing)} missing sources added to reading {latest.timestamp}")
    return exit_status(missing, rows)


if __name__ == "__main__":
    sys.exit(main())
