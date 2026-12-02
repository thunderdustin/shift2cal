# Shift2Cal

Turn an emailed work schedule — in almost any format — into one compact list, then export it as `.ics` or `.pdf`.

Shift2Cal is a single self-contained `index.html`. Open it in a browser, drop in the schedule, and it builds the
calendar inside the page: nothing is uploaded, and there is no server or build step. The same layout is available
from the command line for scripting and for making `.ics` files in bulk.

## What it does

- **Reads whatever the employer sends:** the portal's `.html` export, PDF, `.ics`, `.xlsx` / `.csv` / `.tsv`,
  `.docx`, or text you paste by hand (including lines like `Mon 12/1 10:45 AM – 8:15 PM`).
- **One line per day**, with split shifts merged into a single event. Each title is just the shift times,
  the duration reads start to finish, and breaks are listed with their length.
- **Pins shifts to a real timezone** (`America/Chicago`, `Europe/London`, …) instead of floating local times,
  so the calendar is correct across DST changes.
- **Exports a `.ics`** that imports cleanly into Google Calendar, Apple Calendar or Outlook, plus a print/PDF view
  laid out on a single A4 page.
- **Reusable every month** — the schedule is parsed fresh each time; nothing is hard-coded to one month.

## Use the app

Open `index.html` in any modern browser, drop the file on the page (or paste the text), pick the timezone and hit
**Build**. Then use **Download .ics** or **Print / PDF**.

## Use the command line

```bash
python3 build_schedule.py export-2026-12.html --tz America/Chicago
python3 build_schedule.py export-2026-12.html --tz America/Chicago --pdf
python3 build_schedule.py export-2026-12.html --out ~/calendars --name "December shifts"
```

It writes `calendar.ics` and `schedule.html` (plus `schedule.pdf` with `--pdf`) next to the export, or into `--out`.
The HTML uses the app's own stylesheet, so both front ends always look the same. `--pdf` needs Chrome or Chromium;
pass `--chrome /path/to/chrome` if it is not found automatically.

## Install as a desktop app (Debian / Ubuntu)

```bash
bash linux/build-deb.sh
sudo dpkg -i dist/shift2cal_3.1.0_all.deb
```

That installs `/usr/lib/shift2cal/index.html`, the `shift2cal` launcher and a **Shift2Cal** entry in the
applications menu.

## Checks

```bash
node check_merge.mjs              # shift-merging rules (shared with the app)
node check_formats.mjs            # format detection and parsing
python3 build_schedule.py --check # the same merge cases, through the CLI
```

`merge-cases.json` is the shared fixture set: the browser app and the Python CLI are both checked against it, so
they cannot drift apart.

## Layout

| Path | What it is |
| --- | --- |
| `index.html` | the whole app: styles, UI, parsers, `.ics` and print output |
| `build_schedule.py` | command-line builder, renders the app's stylesheet |
| `check_merge.mjs`, `check_formats.mjs`, `merge-cases.json` | test fixtures and harnesses |
| `export-2026-12.html` | a sample schedule export used by the tests |
| `linux/` | launcher, `.desktop` entry, Debian control files, build script |

## License

MIT — see [LICENSE](LICENSE).
