#!/usr/bin/env node
// Runs merge-cases.json against the mergeByDay/buildIcs functions inside index.html,
// so the hosted page and build_schedule.py (--check) stay pinned to one fixture.
//
//   node check_merge.mjs
//
// The inline <script> is evaluated in a bare vm context with window/document
// stubs; wire() is stripped so no event listeners or DOM lookups run.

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

// A stub element so any accidental DOM touch during load does not throw.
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
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "index.html" });

const { mergeByDay, buildIcs } = sandbox;
if (typeof mergeByDay !== "function" || typeof buildIcs !== "function") {
  console.error("error: mergeByDay/buildIcs not found in index.html");
  process.exit(2);
}

const fixture = JSON.parse(readFileSync(new URL("merge-cases.json", here), "utf8"));
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.y}-${pad(d.mo)}-${pad(d.d)}`;

function unfold(ics) {
  const lines = [];
  for (const line of ics.split("\r\n")) {
    if (!line) continue;
    if (line.startsWith(" ") && lines.length) lines[lines.length - 1] += line.slice(1);
    else lines.push(line);
  }
  return lines;
}

function events(ics) {
  const out = [];
  let cur = null;
  for (const line of unfold(ics)) {
    if (line === "BEGIN:VEVENT") cur = {};
    else if (line === "END:VEVENT" && cur) { out.push(cur); cur = null; }
    else if (cur && line.includes(":")) {
      const at = line.indexOf(":");
      cur[line.slice(0, at).split(";")[0]] = line.slice(at + 1);
    }
  }
  return out;
}

const unescapeIcs = (value) =>
  value.replace(/\\,/g, ",").replace(/\\;/g, ";").replace(/\\n/g, "\n");

let failures = 0;
for (const testCase of fixture.cases) {
  const shifts = testCase.shifts.map((s) => {
    const [y, mo, d] = s.date.split("-").map(Number);
    return { date: { y, mo, d }, startMin: s.start_min, span: s.span, store: s.store || "" };
  });
  const expect = testCase.expect;
  const problems = [];

  const days = mergeByDay(shifts);
  if (days.length !== 1) problems.push(`expected 1 merged day, got ${days.length}`);
  else {
    const day = days[0];
    if (iso(day.date) !== expect.date) {
      problems.push(`date: expected ${expect.date}, got ${iso(day.date)}`);
    }
    for (const key of ["start", "end", "store"]) {
      if (day[key] !== expect[key]) {
        problems.push(`${key}: expected ${JSON.stringify(expect[key])}, got ${JSON.stringify(day[key])}`);
      }
    }
    if (JSON.stringify(day.gaps) !== JSON.stringify(expect.gaps)) {
      problems.push(`gaps: expected ${JSON.stringify(expect.gaps)}, got ${JSON.stringify(day.gaps)}`);
    }
  }

  const built = events(
    buildIcs({ shifts, title: fixture.title, store: "", tzName: "", source: "", ics: "" })
  );
  if (built.length !== 1) problems.push(`expected 1 event, got ${built.length}`);
  else {
    const ev = built[0];
    const description = unescapeIcs(ev.DESCRIPTION || "");
    if (ev.SUMMARY !== expect.summary) {
      problems.push(`summary: expected ${JSON.stringify(expect.summary)}, got ${JSON.stringify(ev.SUMMARY)}`);
    }
    if (description !== expect.description) {
      problems.push(`description: expected ${JSON.stringify(expect.description)}, got ${JSON.stringify(description)}`);
    }
  }

  if (problems.length) {
    failures++;
    console.log(`FAIL ${testCase.name}`);
    for (const problem of problems) console.log(`     ${problem}`);
  } else {
    console.log(`ok   ${testCase.name}`);
  }
}

const total = fixture.cases.length;
console.log(`\n${total - failures}/${total} merge cases passed`);
process.exit(failures ? 1 : 0);
