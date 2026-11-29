#!/usr/bin/env python3
# Copyright 2026 514 LLC d/b/a OpenGlow
# Written by Scott Wiederhold
# SPDX-License-Identifier: MIT
"""The alignment page's burn prompt, in headless Chrome, with this test playing the panel.

What must hold: while the calibration mark burns, the page asks for the press on
the machine's button only when the job waiting for it is the tool's own - the job
record running in the package's name, the controller waiting for the press, and
the Grbl sender kept out by the package, so that only its service can have sent
the job. Another party's job that waits for the press is named, and the press is
not asked for; nor is it for a job in the package's name while the package does
not keep the sender out (anyone else may have sent it), nor while the record is
the tool's last job's, ended (the job that waits is not that one).

Once the burn has ended, the page tells the service so until the service takes
it: a call the host refuses (a 503 or a 429, which the panel carries as a
refusal in the host's words) is sent again after a backoff of 1, 2, 4 and
8 s, at most 5 times in all; the count starts over once the tool leaves
"burning", and no second copy goes while one waits for its answer. Its poll
of the service waits for each answer before the next poll starts.

The page runs in a frame of a harness page that answers the page's bridge calls
the way the control panel does, one frame per case, and the harness writes what
each frame shows into its own document, which Chrome dumps.

Needs Chrome (CHROME, or google-chrome, chromium or chrome on the PATH); without
it the test exits 77, and under GitHub Actions it fails.

Run: python3 tests/page_test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "..", "ui", "index.html")
ID = "org.openglow.alignment"
ASK = "press it to burn the mark"

# name: (the job record, the Grbl sender's keeper); the controller waits for the press in each
CASES = {
    "own": ({"state": "running", "owner": "job:" + ID}, ID),
    "other": ({"state": "running", "owner": "job:panel-sheet"}, ID),
    "spoof": ({"state": "running", "owner": "job:" + ID}, None),
    "last": ({"state": "done", "owner": "job:" + ID}, ID),
    # The burn ended, and the service is told so: the host refuses that call as the panel carries it (503, 429).
    "refused": ({"state": "done", "owner": "job:" + ID}, ID),
    "always": ({"state": "done", "owner": "job:" + ID}, ID),
    "again": ({"state": "done", "owner": "job:" + ID}, ID),
    "held": ({"state": "done", "owner": "job:" + ID}, ID),
    # A service that takes 2.5 s to answer each poll.
    "slow": ({"state": "running", "owner": "job:" + ID}, ID),
}
# The host's refusals of a page's call to its service, in its words (forgectrl's page bounds): the panel rejects the
# call with them.
BUSY = "the machine is busy with other calls from extension pages: try again in a moment"
RATE = "this page has made too many calls: at most 5 a second"
# name: how its service answers; a case not named keeps "burning" and takes every call at once.
SERVICE = {
    "refused": {"refuse": [BUSY, RATE]},              # then taken: the tool goes on to "showing"
    "always": {"refuse": [RATE] * 50},
    # Refused five times; then the tool is "off" for 2 s and "burning" again, and the next word is taken.
    "again": {"refuse": [RATE] * 5, "off_ms": 2000},
    # The word's answer held 2 s, then taken.
    "held": {"hold_ms": 2000},
    "slow": {"slow_ms": 2500},
}

HARNESS = r"""<!doctype html>
<meta charset="utf-8">
<pre id="out"></pre>
<script>
var PAGE = %(page)s, CASES = %(cases)s, SERVICE = %(service)s, ID = %(id)s, frames = {}, seen = {}, t0 = Date.now();
function answer(name, call, reply) {
  var c = CASES[name], v = SERVICE[name] || {}, s = seen[name];
  switch (call.call) {
    case 'self': return reply(true, { id: ID, version: '0', tier: 'official', capabilities: [], units: 'metric' });
    case 'settings.get': return reply(true, { settings: {} });
    case 'service.call':
      var a = call.args || {};
      if (a.method === 'POST' && a.path === '/calibrate/burned') {
        s.burned.push(Date.now() - t0);
        if (!SERVICE[name]) return reply(true, { status: 200, body: { state: s.state } });
        if (s.burned.length <= (v.refuse || []).length) {
          if (v.off_ms && s.burned.length === v.refuse.length) {
            s.state = 'off';
            setTimeout(function () { s.state = 'burning'; }, v.off_ms);
          }
          return reply(false, v.refuse[s.burned.length - 1]);
        }
        s.binflight++;
        s.bmost = Math.max(s.bmost, s.binflight);
        return setTimeout(function () {
          s.binflight--;
          s.state = 'showing';
          reply(true, { status: 200, body: { state: s.state } });
        }, v.hold_ms || 0);
      }
      s.inflight++;
      s.most = Math.max(s.most, s.inflight);
      s.polls++;
      return setTimeout(function () {
        s.inflight--;
        reply(true, { status: 200, body: { state: s.state } });
      }, v.slow_ms || 0);
    case 'machine.status':
      return reply(true, { grbl: { report: { laser: { arming: true } } },
                           sender_out: { holder: c[1] ? { id: c[1], for_s: 3 } : null, notice: null } });
    case 'motion.job.state': return reply(true, c[0]);
    default: return reply(true, {});
  }
}
window.addEventListener('message', function (ev) {
  var m = ev.data;
  if (!m || m.forgefirm !== 1 || !m.id) return;
  for (var name in frames)
    if (frames[name].contentWindow === ev.source) {
      var src = ev.source;
      answer(name, m, function (ok, v) {
        src.postMessage(ok ? { forgefirm: 1, id: m.id, ok: true, value: v } : { forgefirm: 1, id: m.id, ok: false, error: v },
                        '*');
      });
    }
});
Object.keys(CASES).forEach(function (name) {
  var f = document.createElement('iframe');
  frames[name] = f;
  seen[name] = { state: 'burning', burned: [], inflight: 0, most: 0, polls: 0, binflight: 0, bmost: 0 };
  f.srcdoc = PAGE;
  document.body.appendChild(f);
});
setTimeout(function () {
  var shown = {};
  for (var name in frames) {
    var d = frames[name].contentDocument, b = d && d.getElementById('busytext');
    shown[name] = b ? b.textContent : null;
  }
  document.getElementById('out').textContent = 'RESULT ' + JSON.stringify({ shown: shown, seen: seen });
}, 40000);  /* past where a sixth send would come (16 s after the fifth, at 15 s) */
</script>
"""

failures = 0


def check(ok, what):
    global failures
    print("  %s %s" % ("ok  " if ok else "FAIL", what))
    if not ok:
        failures += 1


def chrome():
    c = os.environ.get("CHROME")
    if c:
        return c
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    return None


def main():
    exe = chrome()
    if not exe:
        print("page_test: no Chrome (set CHROME)")
        return 1 if os.environ.get("GITHUB_ACTIONS") == "true" else 77
    page = open(PAGE, encoding="utf-8").read()
    js = lambda v: json.dumps(v).replace("</", "<\\/")  # noqa: E731
    with tempfile.TemporaryDirectory() as d:
        h = os.path.join(d, "harness.html")
        with open(h, "w", encoding="utf-8") as f:
            f.write(HARNESS % {"page": js(page), "cases": js(CASES), "service": js(SERVICE), "id": js(ID)})
        out = subprocess.run(
            [exe, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
             "--user-data-dir=" + os.path.join(d, "profile"), "--virtual-time-budget=60000",
             "--dump-dom", "file://" + h],
            capture_output=True, text=True, timeout=120).stdout
    at = out.find("RESULT ")
    if at < 0:
        print("page_test: the harness wrote no result")
        print(out[-2000:])
        return 1
    result = json.loads(out[at + 7:out.index("</pre>", at)].replace("&quot;", '"').replace("&amp;", "&")
                        .replace("&lt;", "<").replace("&gt;", ">"))
    shown, seen = result["shown"], result["seen"]
    print("the burn's prompt while a job waits for the press")
    check(ASK in (shown["own"] or ""), "the tool's own job (its name, its sender keep): the press is asked for")
    check(ASK not in (shown["other"] or "") and "job:panel-sheet" in (shown["other"] or ""),
          "another party's job: the press is not asked for, and the waiting job is named")
    check(ASK not in (shown["spoof"] or ""),
          "a job in the package's name with the sender not kept out by it: the press is not asked for")
    check(ASK not in (shown["last"] or ""),
          "the record the tool's last job's, ended: the job that waits is not that one, and the press is not asked for")
    print("the word that the burn ended, refused by the host")
    sent = seen["refused"]["burned"]
    check(len(sent) == 3 and seen["refused"]["state"] == "showing",
          "refused with a 503, then a 429: sent again until the service takes it (sent at %s ms)" % sent)
    sent = seen["always"]["burned"]
    gaps = [b - a for a, b in zip(sent, sent[1:])]
    check(len(sent) == 5 and seen["always"]["state"] == "burning",
          "refused every time: sent 5 times and no more (%s)" % sent[:8])
    # Each wait at least its own backoff and short of the next one's (the burn follower looks every 300 ms).
    check(len(gaps) == 4 and all(b <= g < 2 * b for g, b in zip(gaps, (1000, 2000, 4000, 8000))),
          "each send after a refusal waits its backoff, 1, 2, 4 and 8 s (gaps %s ms)" % gaps)
    sent = seen["again"]["burned"]
    check(len(sent) == 6 and seen["again"]["state"] == "showing",
          "five refusals, the tool off and burning again: the count starts over and the next end is told "
          "(%d sends)" % len(sent))
    check(len(seen["last"]["burned"]) == 1, "taken at once: sent once (%d sends)" % len(seen["last"]["burned"]))
    check(len(seen["held"]["burned"]) == 1 and seen["held"]["bmost"] == 1,
          "its answer held 2 s: no second copy sent meanwhile (%d sends)" % len(seen["held"]["burned"]))
    print("the poll waits for its answer")
    check(seen["slow"]["most"] == 1 and seen["slow"]["polls"] >= 3,
          "a service that answers in 2.5 s: one poll at a time (%d at most), and polling goes on (%d)"
          % (seen["slow"]["most"], seen["slow"]["polls"]))
    if failures:
        print("shown:", json.dumps(shown, indent=1))
        print("seen:", json.dumps({k: dict(v, burned=v["burned"][:8]) for k, v in seen.items()}, indent=1))
        print("FAIL: page_test, %d checks" % failures)
        return 1
    print("PASS: page_test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
