#!/usr/bin/env node
// Runs the format sniffers in index.html against one sample of each shape, so a
// change to the loose-text reader cannot quietly stop reading a whole format.
//
//   node check_formats.mjs
//
// Same vm setup as check_merge.mjs: the inline <script> is evaluated with bare
// window/document stubs and the trailing wire() call removed.

import { readFileSync } from "node:fs";
import vm from "node:vm";

const here = new URL("./", import.meta.url);
const html = readFileSync(new URL("index.html", here), "utf8");
const match = html.match(/<script>([\s\S]*?)<\/script>/);
if (!match) {
  console.error("error: no inline <script> found in index.html");
  process.exit(2);
}
const code = match[1].replace(/\nwire\(\);\s*$/, "\n");

const stub = new Proxy(function () {}, {
  get: (target, key) => {
    if (key === "options") return [];
    if (key === "value" || key === "textContent") return "";
    if (key === "hidden") return true;
    return stub;
  },
  set: () => true,
  apply: () => stub,
});

const sandbox = {
  window: {},
  document: { title: "", getElementById: () => stub, createElement: () => stub, body: stub },
  console,
  TextEncoder,
  TextDecoder,
  Intl,
  Date,
  Blob,
  Response,
  DecompressionStream,
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "index.html" });

const { parseAny, detectText, mergeByDay } = sandbox;
if (typeof parseAny !== "function" || typeof detectText !== "function") {
  console.error("error: parseAny/detectText not found in index.html");
  process.exit(2);
}

const CASES = [
  {
    name: "portal html export",
    file: "export-2026-12.html",
    text: readFileSync(new URL("export-2026-12.html", here), "utf8"),
    kind: "html",
    shifts: 42,
    first: { date: "2026-11-29", start: 705, span: 390 },
    title: "December 2026",
  },
  {
    name: "plain text, split shift over two lines",
    kind: "text",
    text: [
      "DECEMBER 2026",
      "Mon 12/1   10:45 AM - 12:00 PM",
      "           1:00 PM - 8:15 PM",
      "Tue 12/2    9:00 AM - 5:00 PM",
      "Sat 12/5   11:30a - 4:30p",
    ].join("\n"),
    shifts: 4,
    first: { date: "2026-12-01", start: 645, span: 75 },
    gaps: [[720, 780]],
  },
  {
    name: "csv with a header row",
    kind: "csv",
    text: ["Date,Start,End,Store", "12/1/2026,10:45 AM,8:15 PM,0690", "12/2/2026,9:00,17:00,0690"].join("\n"),
    shifts: 2,
    first: { date: "2026-12-01", start: 645, span: 570 },
    store: "0690",
  },
  {
    name: "ics with UTC and floating events",
    kind: "ics",
    tzName: "America/Chicago",
    text: [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "BEGIN:VEVENT",
      "UID:a",
      "DTSTART:20261201T154500Z",
      "DTEND:20261202T001500Z",
      "SUMMARY:10:45 AM - 8:15 PM",
      "LOCATION:0690",
      "END:VEVENT",
      "BEGIN:VEVENT",
      "UID:b",
      "DTSTART:20261205T113000",
      "DTEND:20261205T163000",
      "END:VEVENT",
      "END:VCALENDAR",
    ].join("\r\n"),
    shifts: 2,
    first: { date: "2026-12-01", start: 585, span: 510 },
  },
  {
    name: "html table from an email",
    kind: "html",
    text:
      "<html><body><table>" +
      "<tr><td>Mon</td><td>12/1</td><td>10:45 AM - 12:00 PM</td></tr>" +
      "<tr><td>Tue</td><td>12/2</td><td>9:00 AM - 5:00 PM</td></tr>" +
      "</table></body></html>",
    shifts: 2,
    first: { date: "2026-12-01", start: 645, span: 75 },
  },
  {
    name: "word document text",
    kind: "docx",
    // The .docx reader supplies the kind; the text itself is plain, like any document body.
    checkDetect: false,
    text: "December 2026\nMon 12/1\n\t10:45 AM - 8:15 PM\nTue 12/2\t9:00 AM - 5:00 PM\n",
    shifts: 2,
    first: { date: "2026-12-01", start: 645, span: 570 },
  },
];

let failures = 0;
const iso = (d) => `${d.y}-${String(d.mo).padStart(2, "0")}-${String(d.d).padStart(2, "0")}`;

for (const testCase of CASES) {
  const problems = [];
  if (testCase.checkDetect !== false) {
    const detected = detectText(testCase.text, testCase.file || "");
    if (detected !== testCase.kind) {
      problems.push(`detect: expected ${testCase.kind}, got ${detected}`);
    }
  }

  try {
    const result = parseAny({ text: testCase.text, kind: testCase.kind, tzName: testCase.tzName || "" });
    if (result.shifts.length !== testCase.shifts) {
      problems.push(`shifts: expected ${testCase.shifts}, got ${result.shifts.length}`);
    }
    const first = result.shifts[0];
    if (first) {
      const valueOf = {
        date: (s) => iso(s.date),
        start: (s) => s.startMin,
        span: (s) => s.span,
      };
      for (const [key, want] of Object.entries(testCase.first)) {
        const got = valueOf[key](first);
        if (got !== want) problems.push(`${key}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
      }
    }
    if (testCase.store && first && first.store !== testCase.store) {
      problems.push(`store: expected ${testCase.store}, got ${JSON.stringify(first.store)}`);
    }
    if (testCase.title && result.title !== testCase.title) {
      problems.push(`title: expected ${JSON.stringify(testCase.title)}, got ${JSON.stringify(result.title)}`);
    }
    if (testCase.gaps) {
      const gaps = JSON.stringify(mergeByDay(result.shifts)[0].gaps);
      if (gaps !== JSON.stringify(testCase.gaps)) {
        problems.push(`gaps: expected ${JSON.stringify(testCase.gaps)}, got ${gaps}`);
      }
    }
  } catch (err) {
    problems.push(`threw: ${err.message}`);
  }

  if (problems.length) {
    failures++;
    console.log(`FAIL ${testCase.name}`);
    for (const problem of problems) console.log(`     ${problem}`);
  } else {
    console.log(`ok   ${testCase.name}`);
  }
}

// A portal link is the one shape that cannot be read offline; it must say so.
try {
  parseAny({ text: "https://www.wheniwork.com/schedule/abc123", kind: detectText("https://www.wheniwork.com/schedule/abc123", "") });
  console.log("FAIL portal link");
  console.log("     expected a guiding error, got a parse");
  failures++;
} catch (err) {
  if (/link to a scheduling portal/i.test(err.message)) console.log("ok   portal link is refused with guidance");
  else {
    console.log("FAIL portal link");
    console.log(`     unexpected message: ${err.message}`);
    failures++;
  }
}

console.log(`\n${CASES.length + 1 - failures}/${CASES.length + 1} format cases passed`);
process.exit(failures ? 1 : 0);
