#!/bin/bash
# visits-day.sh - who made up one day's Sea State visits (14 Dec 26), to tell
# a real spike from ad clicks or bots. Read only.
#
#   rm -f visits-day.sh
#   wget -q raw.githubusercontent.com/bnhly/seastate-temp/kit/visits-day.sh
#   bash visits-day.sh 2026-12-07
#
# Reads the usage signal (hit.js page views) in the nginx logs for that UTC
# day: how many browsers, how many went on to look at a place, which source
# the page was opened from, which browsers and networks they came from, and
# how many arrived within the same few minutes. Addresses are shown only as
# their first two parts.

set -u
if [ "$(id -u)" != 0 ]; then echo "run this as root"; exit 1; fi
DAY="${1:-}"
if ! echo "$DAY" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'; then echo "give the day, e.g.  bash visits-day.sh 2026-12-07"; exit 1; fi

python3 - "$DAY" "${TM_VD_LOGS:-/var/log/nginx/access.log*}" <<'PY'
import collections, datetime, glob, gzip, re, sys, urllib.parse
day, logglob = sys.argv[1], sys.argv[2]
LINE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "(?:\S+ (\S+)[^"]*|[^"]*)" (\d{3}) \S+ "([^"]*)" "([^"]*)"')
want = datetime.date.fromisoformat(day)
v = {}          # browser key -> info
for path in sorted(glob.glob(logglob)):
    op = gzip.open if path.endswith(".gz") else open
    try:
        fh = op(path, "rt", errors="replace")
    except OSError:
        continue
    with fh:
        for line in fh:
            m = LINE.match(line)
            if not m:
                continue
            ip, ts, url, status, ref, ua = m.groups()
            if not url or not url.startswith("/hit?"):
                continue
            try:
                t = datetime.datetime.strptime(ts, "%d/%b/%Y:%H:%M:%S %z").astimezone(datetime.timezone.utc)
            except ValueError:
                continue
            if t.date() != want:
                continue
            q = dict(urllib.parse.parse_qsl(url.split("?", 1)[1]))
            if q.get("t") == "1":
                continue
            k = ip + "|" + ua
            r = v.setdefault(k, {"ip": ip, "ua": ua, "first": t, "ev": collections.Counter(), "src": q.get("s") or "direct",
                                 "page": q.get("p") or "home", "ref": ref})
            r["ev"][q.get("e", "")] += 1
if not v:
    print("no visits logged for", day, "(the logs may have rotated out; nginx keeps about two weeks)")
    sys.exit(0)
n = len(v)
placed = sum(1 for r in v.values() if r["ev"]["place"])
print("%s: %d browsers, %d looked at a place (%d%%), %d made a PDF" % (
    day, n, placed, round(100.0 * placed / n), sum(1 for r in v.values() if r["ev"]["pdf"])))

def top(title, counter, k=8):
    print("\n" + title)
    for name, c in counter.most_common(k):
        print("  %5d  %s" % (c, name[:110]))

def uafam(ua):
    u = ua.lower()
    for key, name in (("linkedinapp", "LinkedIn app browser"), ("fban", "Facebook app"), ("instagram", "Instagram app"),
                      ("headless", "HEADLESS browser (automation)"), ("bot", "bot"), ("crawler", "crawler"),
                      ("edg/", "Edge"), ("chrome", "Chrome"), ("firefox", "Firefox"), ("safari", "Safari")):
        if key in u:
            dev = "phone" if ("mobile" in u or "iphone" in u or "android" in u) else "desktop"
            return name + ", " + dev
    return "other: " + ua[:60]

top("Opened from (source)", collections.Counter(r["src"] for r in v.values()))
top("Page landed on", collections.Counter(r["page"] for r in v.values()))
top("Browser", collections.Counter(uafam(r["ua"]) for r in v.values()))
top("Network (first two parts of the address)", collections.Counter(".".join(r["ip"].split(".")[:2]) if "." in r["ip"] else r["ip"].split(":")[0] + ":..." for r in v.values()))
top("Arrival hour (UTC)", collections.Counter("%02d:00" % r["first"].hour for r in v.values()), 24)
same = collections.Counter(r["ua"] for r in v.values())
print("\nMost repeated exact browser string: %d browsers share it" % same.most_common(1)[0][1])
print("  " + same.most_common(1)[0][0][:160])
PY
