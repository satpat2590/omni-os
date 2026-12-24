"""Opt-in Dharma publisher. Run once or poll with --watch. No credentials on the command line."""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.calendar_sync import GoogleCalendar, publish


def run_once(env):
    source = env["ATMA_CALENDAR_SOURCE"].strip()
    zone = env["ATMA_CALENDAR_TIMEZONE"].strip()
    calendars = {value.strip() for value in env["ATMA_GOOGLE_CALENDARS"].split(",") if value.strip()}
    if not calendars:
        raise ValueError("No calendars selected")
    failed = 0
    for destination in sorted(calendars):
        calendar = GoogleCalendar(destination, source, env["ATMA_GOOGLE_CLIENT_ID"],
                                  env["ATMA_GOOGLE_CLIENT_SECRET"], env["ATMA_GOOGLE_REFRESH_TOKEN"])
        try:
            publish(calendar, zone)
        except Exception as exc:
            # Provider error bodies, URLs, and database errors may contain private data.
            print(f"Calendar publication failed ({type(exc).__name__})", file=sys.stderr)
            failed += 1
    return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="Repeat every five minutes")
    args = parser.parse_args()
    while True:
        try:
            failed = run_once(os.environ)
        except (ValueError, KeyError):
            sys.exit("Check the Atma calendar environment settings")
        if not args.watch:
            sys.exit(1 if failed else 0)
        time.sleep(300)
