#!/usr/bin/env python3
"""Turn a work-schedule HTML export into a calendar (.ics), a visual page (.html)
and optionally a PDF.

The .html page and the --pdf use the desktop app's own stylesheet, read from
index.html, so the command line and the app cannot drift apart.

The desktop app (index.html) also reads PDFs, .ics files, spreadsheets, Word
documents and plain text; this script is the command-line path for the HTML
export only.

Usage:
    python3 build_schedule.py export.html
    python3 build_schedule.py export.html --tz America/New_York --pdf
    python3 build_schedule.py export.html --out ~/Documents/schedule --tz Europe/London

No third-party packages: only the Python standard library (3.9+ for zoneinfo).
PDF output uses a headless Chrome/Chromium/Edge if one is installed.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception

HERE = Path(__file__).resolve().parent
APP_PAGE = HERE / "index.html"
STYLE_RE = re.compile(r"<style>([\s\S]*?)</style>", re.I)
ICS_NAME = "calendar.ics"

_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
MONTHS = {name: i + 1 for i, name in enumerate(_MONTH_NAMES)}
MONTHS.update({name[:3]: i + 1 for i, name in enumerate(_MONTH_NAMES)})
MONTHS["sept"] = 9

# A day cell in the export starts with this marker.
DAY_MARKER = re.compile(r"""id\s*=\s*["']dayContainer["']""", re.I)
DATE_RE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})")
# "11:45A - 06:15P", "9:45 AM – 1:00 PM", "10:45-12:00" (24h)
SHIFT_RE = re.compile(
    r"(\d{1,2}:\d{2})\s*([AaPp][Mm]?)?\s*(?:-|–|—|−|\bto\b)\s*(\d{1,2}:\d{2})\s*([AaPp][Mm]?)?",
    re.I,
)
STORE_RE = re.compile(r"@\s*([A-Za-z0-9][A-Za-z0-9_-]*)")
TITLE_RE = re.compile(
    r"""title-format[\s\S]{0,600}?>\s*([A-Za-z]{3,9})\s+(\d{4})\s*<""", re.I
)


class ScheduleError(Exception):
    pass


@dataclass(frozen=True)
class Zone:
    """A timezone to pin shifts to, plus the name the user gave it."""

    name: str
    rule: ZoneInfo


# --------------------------------------------------------------------------- parsing


def to_minutes(hhmm: str, meridiem: str | None) -> int:
    h, m = (int(x) for x in hhmm.split(":"))
    if m > 59:
        raise ScheduleError(f"bad minutes in time {hhmm!r}")
    if meridiem:
        mer = meridiem[0].upper()
        if h > 12:
            raise ScheduleError(f"time {hhmm}{mer} is not a valid 12-hour clock time")
        h %= 12
        if mer == "P":
            h += 12
    elif h > 23:
        raise ScheduleError(f"bad hour in time {hhmm!r}")
    return h * 60 + m


def anchor_date(text: str) -> tuple[int, int]:
    """Month/year the export is *for* (the grid can spill into other months)."""
    for pattern in (TITLE_RE, re.compile(r"([A-Za-z]{3,9})\s+(\d{4})")):
        m = pattern.search(text)
        if m and m.group(1).lower() in MONTHS:
            return MONTHS[m.group(1).lower()], int(m.group(2))
    raise ScheduleError(
        "could not find the month/year heading (e.g. 'December 2026') in the export"
    )


def resolve_year(
    month: int, day: int, anchor_month: int, anchor_year: int
) -> date | None:
    """Pick the year that puts this MM/DD closest to the export's month.

    Grids show neighbouring months, so a December export can contain 11/29 of the
    previous year and 01/02 of the next one.
    """
    anchor = date(anchor_year, anchor_month, 1)
    best: tuple[int, date] | None = None
    for y in (anchor_year - 1, anchor_year, anchor_year + 1):
        try:
            cand = date(y, month, day)
        except ValueError:
            continue
        delta = abs((cand - anchor).days)
        if best is None or delta < best[0]:
            best = (delta, cand)
    return best[1] if best else None


def parse_export(text: str) -> tuple[list[dict], str]:
    anchor_month, anchor_year = anchor_date(text)
    title = f"{date(anchor_year, anchor_month, 1):%B} {anchor_year}"

    chunks = DAY_MARKER.split(text)[1:]
    if not chunks:
        raise ScheduleError(
            "no day cells found — is this a work-schedule export HTML file?"
        )

    shifts: list[dict] = []
    for chunk in chunks:
        dm = DATE_RE.search(chunk)
        if not dm:
            continue
        month, day = int(dm.group(1)), int(dm.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        d = resolve_year(month, day, anchor_month, anchor_year)
        if d is None:
            continue

        found = []
        for sm in SHIFT_RE.finditer(chunk):
            # the store number, when present, follows the time range
            store_m = STORE_RE.search(chunk[sm.end() : sm.end() + 80])
            found.append(
                {
                    "date": d,
                    "start_min": to_minutes(sm.group(1), sm.group(2)),
                    "end_min": to_minutes(sm.group(3), sm.group(4)),
                    "store": store_m.group(1) if store_m else "",
                }
            )
        if not found:
            continue

        for s in found:
            span = s["end_min"] - s["start_min"]
            if span <= 0:
                span += 24 * 60  # shift runs past midnight
            if span > 16 * 60:
                print(
                    f"  warning: {d.isoformat()} shift {s['start_min'] // 60:02d}:"
                    f"{s['start_min'] % 60:02d} is {span / 60:g} h long — check the export",
                    file=sys.stderr,
                )
            s["span"] = span

        shifts.extend(found)

    shifts.sort(key=lambda s: (s["date"], s["start_min"]))
    if not shifts:
        raise ScheduleError("no shifts found in the export")
    return shifts, title


# --------------------------------------------------------------------------- ics


def fold(line: str, limit: int = 75) -> list[str]:
    """RFC 5545 line folding: <=75 octets, continuations start with a space."""
    if len(line.encode("utf-8")) <= limit:
        return [line]
    out: list[str] = []
    buf = ""
    for ch in line:
        if len((buf + ch).encode("utf-8")) > limit:
            out.append(buf)
            buf = " " + ch
        else:
            buf += ch
    out.append(buf)
    return out


def escape_ics(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def fmt_clock(minutes: int) -> str:
    h, m = divmod(minutes % (24 * 60), 60)
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def hours_text(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h}h" if m == 0 else f"{h}h {m:02d}m"


def merge_by_day(shifts: list[dict]) -> list[dict]:
    """One event per working day: earliest start to latest end, with any breaks noted."""
    days: dict[date, dict] = {}
    for s in shifts:
        day = days.setdefault(s["date"], {"date": s["date"], "store": "", "parts": []})
        day["store"] = day["store"] or s["store"]
        day["parts"].append((s["start_min"], s["start_min"] + s["span"]))

    merged = []
    for d in sorted(days):
        day = days[d]
        parts = sorted(day["parts"])
        gaps = [
            (prev_end, next_start)
            for (_, prev_end), (next_start, _) in zip(parts, parts[1:])
            if next_start > prev_end
        ]
        merged.append(
            {
                "date": d,
                "store": day["store"],
                "start": parts[0][0],
                "end": max(end for _, end in parts),
                "gaps": gaps,
            }
        )
    return merged


def build_ics(
    shifts: list[dict], title: str, store: str, zone: Zone | None, calendar_name: str
) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:-//Shift2Cal//{ICS_NAME}//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_ics(calendar_name)}",
        f"X-WR-CALDESC:{escape_ics(f'Work shifts for {title}.')}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT12H",
        "X-PUBLISHED-TTL:PT12H",
    ]
    if zone:
        lines.append(f"X-WR-TIMEZONE:{zone.name}")

    for day in merge_by_day(shifts):
        d: date = day["date"]
        span = day["end"] - day["start"]
        start_dt = datetime(d.year, d.month, d.day) + timedelta(minutes=day["start"])
        end_dt = start_dt + timedelta(minutes=span)
        if zone:
            start_local = start_dt.replace(tzinfo=zone.rule)
            end_local = end_dt.replace(tzinfo=zone.rule)
            dtstart = start_local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            dtend = end_local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            zone_note = f"{zone.name} ({start_local.tzname() or ''})"
        else:
            dtstart = start_dt.strftime("%Y%m%dT%H%M%S")
            dtend = end_dt.strftime("%Y%m%dT%H%M%S")
            zone_note = "local time"

        location = day["store"] or store
        summary = f"{fmt_clock(day['start'])} - {fmt_clock(day['end'])}"
        desc = f"Shift at store {location}" if location else "Shift"
        desc += f".\\n{summary} ({hours_text(span)} start to finish, {zone_note})."
        if day["gaps"]:
            breaks = ", ".join(
                f"{fmt_clock(a)} - {fmt_clock(b)} ({hours_text(b - a)})"
                for a, b in day["gaps"]
            )
            label = "Breaks" if len(day["gaps"]) > 1 else "Break"
            desc += f"\\n{label} {breaks}."

        lines += [
            "BEGIN:VEVENT",
            f"UID:{d:%Y%m%d}-{location or 'shift'}@shift2cal",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{dtstart}",
            f"DTEND:{dtend}",
            f"SUMMARY:{escape_ics(summary)}",
        ]
        if location:
            lines.append(f"LOCATION:{escape_ics(location)}")
        lines += [
            f"DESCRIPTION:{desc}",
            "STATUS:CONFIRMED",
            "TRANSP:OPAQUE",
            "END:VEVENT",
        ]

    lines.append("END:VCALENDAR")
    return "\r\n".join(f for line in lines for f in fold(line)) + "\r\n"


# --------------------------------------------------------------------------- html


MON_S = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def app_style() -> str:
    """The app's own stylesheet, so the page and its PDF look like the desktop app."""
    try:
        page = APP_PAGE.read_text(encoding="utf-8")
    except OSError:
        raise ScheduleError(f"missing app page: {APP_PAGE} (it holds the stylesheet)")
    match = STYLE_RE.search(page)
    if not match:
        raise ScheduleError(f"{APP_PAGE.name} has no <style> block to reuse")
    return match.group(1).strip()


def fmt_short(minutes: int) -> str:
    h, m = divmod(minutes % (24 * 60), 60)
    return f"{h % 12 or 12}:{m:02d}{'a' if h < 12 else 'p'}"


def hours_short(minutes: float) -> str:
    text = f"{round(minutes / 60, 2):.2f}".rstrip("0").rstrip(".")
    return f"{text or '0'}h"


def _day_row(day: dict) -> str:
    """One line: date, times, hours, and any break, as the app draws it."""
    d: date = day["date"]
    if day["gaps"]:
        gap_min = sum(b - a for a, b in day["gaps"])
        times = ", ".join(f"{fmt_short(a)}–{fmt_short(b)}" for a, b in day["gaps"])
        label = "breaks" if len(day["gaps"]) > 1 else "break"
        brk = f"{label} {times} ({hours_text(gap_min)})"
    else:
        brk = ""
    return (
        f'<div class="row {"am" if day["start"] < 12 * 60 else "pm"}">'
        f'<span class="d">{MON_S[d.month - 1]} {d.day}</span>'
        f'<span class="t">{fmt_short(day["start"])} – {fmt_short(day["end"])}</span>'
        f'<span class="h">{hours_short(day["end"] - day["start"])}</span>'
        f'<span class="b" title="{html.escape(brk)}">{html.escape(brk)}</span>'
        "</div>"
    )


def build_html(
    shifts: list[dict], title: str, zone: Zone | None, source_name: str, style: str
) -> str:
    """One dense row per working day, in Sunday-start weeks — the app's own page."""
    days = merge_by_day(shifts)
    first, last = shifts[0]["date"], shifts[-1]["date"]
    per_day = Counter(s["date"] for s in shifts)
    total_min = sum(s["span"] for s in shifts)
    spans = [day["end"] - day["start"] for day in days]
    busiest = days[spans.index(max(spans))]

    weeks: dict[date, dict] = {}
    for day in days:
        start = day["date"] - timedelta(days=(day["date"].weekday() + 1) % 7)
        week = weeks.setdefault(start, {"days": [], "min": 0})
        week["days"].append(day)
        week["min"] += day["end"] - day["start"]

    sections = []
    for start in sorted(weeks):
        week = weeks[start]
        count = sum(per_day[day["date"]] for day in week["days"])
        sections.append(
            '<section class="wk">'
            f'<h2 class="wk-h"><span>Week of {MON_S[start.month - 1]} {start.day}</span>'
            f'<em>{count} shift{"" if count == 1 else "s"}</em>'
            f'<b>{hours_short(week["min"])}</b></h2>'
            + "".join(_day_row(day) for day in week["days"])
            + "</section>"
        )

    abbrev = ""
    if zone:
        abbrev = datetime(first.year, first.month, first.day, tzinfo=zone.rule).tzname() or ""
    sub = (
        f"{MON_S[first.month - 1]} {first.day} – "
        f"{MON_S[last.month - 1]} {last.day}, {last.year}"
    )
    if zone:
        sub += (
            f'<span class="tzbadge" title="{html.escape(zone.name)}">'
            f"{html.escape(abbrev)}</span>"
        )
    else:
        sub += "  &middot;  floating local times"

    stats = "  &middot;  ".join([
        f"<b>{len(shifts)}</b> shifts",
        f"<b>{len(days)}</b> of {(last - first).days + 1} days",
        f"<b>{hours_short(total_min)}</b> total",
        f"avg <b>{hours_short(total_min / len(shifts))}</b>",
        f"longest <b>{MON_S[busiest['date'].month - 1]} {busiest['date'].day}"
        f" &middot; {hours_short(max(spans))}</b>",
    ])

    if zone:
        note = (
            f"Pinned to <b>{html.escape(zone.name)}</b> ({html.escape(abbrev)}), so the "
            ".ics stores exact UTC instants and each shift lands at the right moment "
            "in any calendar app."
        )
    else:
        note = (
            "Times are exactly as printed and stored as <b>floating local times</b>, "
            "so they read the same in every calendar app."
        )
    note += (
        f" Import <b>{ICS_NAME}</b> for <b>{len(shifts)}</b> events, or print this page."
        f" Built from <b>{html.escape(source_name)}</b>."
    )

    return "\n".join([
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>Shift2Cal — {html.escape(title)}</title>",
        "<style>",
        style,
        "</style>",
        "</head>",
        "<body>",
        '<div class="wrap">',
        '<header class="head">',
        f"<h1>{html.escape(title)}</h1>",
        f'<p class="sub">{sub}</p>',
        f'<p class="stats">{stats}</p>',
        "</header>",
        '<div class="sched">',
        *sections,
        "</div>",
        f'<p class="note">{note}</p>',
        "</div>",
        "</body>",
        "</html>",
        "",
    ])


# --------------------------------------------------------------------------- pdf


CHROME_CANDIDATES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
    "brave-browser",
)


def _is_binary(candidate: str) -> bool:
    return Path(candidate).exists() or bool(shutil.which(candidate))


def find_chrome(explicit: str | None) -> str | None:
    for candidate in (explicit, os.environ.get("CHROME"), os.environ.get("CHROME_BIN")):
        if candidate and _is_binary(candidate):
            return candidate
    for name in CHROME_CANDIDATES:
        found = shutil.which(name)
        if found:
            return found
    return None


def print_pdf(html_path: Path, pdf_path: Path, chrome: str) -> None:
    with tempfile.TemporaryDirectory(prefix="sched-pdf-") as profile:
        cmd = [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            f"--user-data-dir={profile}",
            "--run-all-compositor-stages-before-draw",
            "--virtual-time-budget=6000",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_path}",
            html_path.resolve().as_uri(),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            raise ScheduleError("PDF printing timed out after 120s")

    if proc.returncode != 0 and not pdf_path.exists():
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = "\n".join(detail[-6:]) if detail else "no output"
        raise ScheduleError(f"{Path(chrome).name} failed to print the PDF:\n{tail}")
    if not pdf_path.exists() or pdf_path.stat().st_size < 1000:
        raise ScheduleError("PDF was not produced (empty output)")
    if pdf_path.open("rb").read(5) != b"%PDF-":
        raise ScheduleError("PDF output is malformed (missing %PDF header)")


# --------------------------------------------------------------------------- self-check

FIXTURE = HERE / "merge-cases.json"


def _unfold(ics: str) -> list[str]:
    """Undo RFC 5545 line folding so every property is on one line."""
    out: list[str] = []
    for line in ics.split("\r\n"):
        if not line:
            continue
        if line.startswith(" ") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _events(ics: str) -> list[dict]:
    events: list[dict] = []
    cur: dict | None = None
    for line in _unfold(ics):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, _, value = line.partition(":")
            cur[key.split(";")[0]] = value
    return events


def _unescape_ics(value: str) -> str:
    return value.replace("\\,", ",").replace("\\;", ";").replace("\\n", "\n")


def check(fixture: Path = FIXTURE) -> int:
    """Run merge-cases.json against merge_by_day and build_ics (0 = all pass)."""
    data = json.loads(fixture.read_text(encoding="utf-8"))
    failures = 0
    for case in data["cases"]:
        shifts = [
            {
                "date": date.fromisoformat(s["date"]),
                "start_min": s["start_min"],
                "span": s["span"],
                "store": s.get("store", ""),
            }
            for s in case["shifts"]
        ]
        expect = case["expect"]
        problems: list[str] = []

        days = merge_by_day(shifts)
        if len(days) != 1:
            problems.append(f"expected 1 merged day, got {len(days)}")
        else:
            day = days[0]
            if day["date"].isoformat() != expect["date"]:
                problems.append(
                    f"date: expected {expect['date']}, got {day['date'].isoformat()}"
                )
            for key in ("start", "end", "store"):
                if day[key] != expect[key]:
                    problems.append(f"{key}: expected {expect[key]!r}, got {day[key]!r}")
            if [list(g) for g in day["gaps"]] != expect["gaps"]:
                problems.append(
                    f"gaps: expected {expect['gaps']}, got {[list(g) for g in day['gaps']]}"
                )

        events = _events(
            build_ics(shifts, data.get("title", "Check 2026"), "", None, "Check")
        )
        if len(events) != 1:
            problems.append(f"expected 1 event, got {len(events)}")
        else:
            ev = events[0]
            summary = ev.get("SUMMARY", "")
            desc = _unescape_ics(ev.get("DESCRIPTION", ""))
            if summary != expect["summary"]:
                problems.append(
                    f"summary: expected {expect['summary']!r}, got {summary!r}"
                )
            if desc != expect["description"]:
                problems.append(
                    f"description: expected {expect['description']!r}, got {desc!r}"
                )

        if problems:
            failures += 1
            print(f"FAIL {case['name']}")
            for problem in problems:
                print(f"     {problem}")
        else:
            print(f"ok   {case['name']}")

    total = len(data["cases"])
    print(f"\n{total - failures}/{total} merge cases passed")
    return 0 if failures == 0 else 1


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="build_schedule.py",
        description="Build calendar.ics, schedule.html (and optionally schedule.pdf) "
        "from a work-schedule HTML export.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  python3 build_schedule.py export.html
  python3 build_schedule.py export.html --tz America/New_York --pdf
  python3 build_schedule.py export.html --out ~/calendars --name "Store 4321 shifts"
""",
    )
    ap.add_argument(
        "export", type=Path, nargs="?", default=None,
        help="work-schedule HTML export",
    )
    ap.add_argument(
        "--out", type=Path, default=None,
        help="output directory (default: next to the export file)",
    )
    ap.add_argument(
        "--tz", metavar="AREA/CITY", default=None,
        help="IANA timezone to pin shifts to, e.g. America/New_York. "
        "Omit to keep floating local times.",
    )
    ap.add_argument("--pdf", action="store_true", help="also render schedule.pdf")
    ap.add_argument("--chrome", default=None, help="path to a Chrome/Chromium binary for --pdf")
    ap.add_argument("--name", default=None, help="calendar name shown in calendar apps")
    ap.add_argument("--store", default="", help="default store number if the export omits @NNNN")
    ap.add_argument("--quiet", action="store_true", help="only print errors")
    ap.add_argument(
        "--check", action="store_true",
        help="run the shared merge cases (merge-cases.json) and exit",
    )
    args = ap.parse_args(argv)

    def say(msg: str = "") -> None:
        if not args.quiet:
            print(msg)

    if args.check:
        return check()

    if args.export is None:
        print("error: an export HTML file is required (unless you use --check)", file=sys.stderr)
        return 2
    if not args.export.is_file():
        print(f"error: no such file: {args.export}", file=sys.stderr)
        return 2
    try:
        style = app_style()
    except ScheduleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    zone = None
    if args.tz:
        if ZoneInfo is None:
            print("error: --tz needs Python 3.9+ with zoneinfo", file=sys.stderr)
            return 2
        try:
            zone = Zone(args.tz, ZoneInfo(args.tz))
        except (ZoneInfoNotFoundError, ValueError):
            print(
                f"error: unknown timezone {args.tz!r}. Use an IANA name such as "
                "America/New_York, Europe/London, America/Chicago.",
                file=sys.stderr,
            )
            return 2

    out_dir: Path = args.out or args.export.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        shifts, title = parse_export(args.export.read_text(encoding="utf-8", errors="replace"))
    except ScheduleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    stores = sorted({s["store"] for s in shifts if s["store"]})
    store = stores[0] if stores else args.store
    if len(stores) > 1:
        say(f"note: multiple store numbers found: {', '.join(stores)}")

    calendar_name = args.name or f"Work Schedule ({title})"
    tz_label = f"{args.tz} (pinned)" if zone else "floating local time"
    ics_path = out_dir / ICS_NAME
    ics_path.write_text(
        build_ics(shifts, title, store, zone, calendar_name), encoding="utf-8", newline=""
    )

    html_path = out_dir / "schedule.html"
    html_path.write_text(
        build_html(shifts, title, zone, args.export.name, style), encoding="utf-8"
    )

    work_days = len({s["date"] for s in shifts})
    say(f"{title}: {len(shifts)} shifts on {work_days} days, "
        f"{hours_text(sum(s['span'] for s in shifts))} total")
    say(f"timezone: {tz_label}")
    say(f"  wrote {ics_path}")
    say(f"  wrote {html_path}")

    if args.pdf:
        pdf_path = out_dir / "schedule.pdf"
        chrome = find_chrome(args.chrome)
        if not chrome:
            print(
                "error: --pdf needs Chrome, Chromium or Edge on PATH "
                "(or pass --chrome /path/to/chrome, or set $CHROME)",
                file=sys.stderr,
            )
            return 2
        try:
            print_pdf(html_path, pdf_path, chrome)
        except ScheduleError as exc:
            print(f"error: {exc}", file=sys.stderr)
            print("       the .ics and .html were still written.", file=sys.stderr)
            return 1
        say(f"  wrote {pdf_path}  (via {Path(chrome).name})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
