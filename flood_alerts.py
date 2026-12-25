#!/usr/bin/env python3
"""Push NWS alerts for the Mount Washington Valley to a phone (ntfy) and, optionally, Gmail.

Standard library only. Quiet weather: one check, then exit. While any FAST
event is active in the valley: keep checking every POLL_SECONDS.
"""
import json
import os
import smtplib
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = "Fryeburg"
VALLEY = "Mt Washington Valley"
# town: (lat, lon, NWS forecast zone, county, fire weather zone)
TOWNS = {
    "Fryeburg": (44.0165, -70.9806, "MEZ012", "MEC017", "MEZ109"),
    "North Fryeburg": (44.110, -70.980, "MEZ012", "MEC017", "MEZ109"),
    "Conway": (43.979, -71.120, "NHZ004", "NHC003", "NHZ022"),
    "North Conway": (44.054, -71.128, "NHZ004", "NHC003", "NHZ022"),
    "Glen": (44.108, -71.183, "NHZ004", "NHC003", "NHZ022"),
    "Jackson": (44.145, -71.182, "NHZ004", "NHC003", "NHZ022"),
    "Bartlett": (44.079, -71.283, "NHZ004", "NHC003", "NHZ022"),
    # No zones: its zone is Southern Coos, which would bring in Berlin and Gorham.
    # Only warnings drawn as a polygon over the notch itself count.
    "Pinkham Notch": (44.257, -71.253),
    "Hart's Location": (44.100, -71.360, "NHZ004", "NHC003", "NHZ022"),
    "Chatham": (44.150, -71.010, "NHZ004", "NHC003", "NHZ022"),
    "Albany": (43.960, -71.170, "NHZ004", "NHC003", "NHZ022"),
    "Madison": (43.899, -71.148, "NHZ006", "NHC003", "NHZ022"),
    "Eaton": (43.909, -71.081, "NHZ006", "NHC003", "NHZ022"),
    "Tamworth": (43.860, -71.263, "NHZ006", "NHC003", "NHZ022"),
    "Freedom": (43.812, -71.036, "NHZ006", "NHC003", "NHZ023"),
    "Effingham": (43.761, -70.997, "NHZ006", "NHC003", "NHZ023"),
    "Ossipee": (43.685, -71.117, "NHZ006", "NHC003", "NHZ023"),
}
# Outline of the whole area (lon, lat), so a small polygon between towns still counts.
AREA = [(-71.32, 44.30), (-71.18, 44.30), (-70.93, 44.20), (-70.88, 44.00),
        (-70.93, 43.74), (-71.05, 43.64), (-71.18, 43.64), (-71.33, 43.82),
        (-71.43, 44.05), (-71.42, 44.16)]
STATE = Path(os.getenv("STATE_FILE") or "state/state.json")
POLL_SECONDS = int(os.getenv("POLL_SECONDS") or 30)
LOOP_MINUTES = float(os.getenv("LOOP_MINUTES") or 55)
TZ = ZoneInfo("America/New_York")
UA = "fryeburg-flood-alerts (aaronperry-dev.github.io)"

# ntfy priority: 5 = max, 4 = high, 3 = normal, 2 = silent.
# Delete a name to stop that alert, or move it to change how loud it is.
LEVELS = {
    5: ["Tornado Warning", "Extreme Wind Warning", "Severe Thunderstorm Warning",
        "Flash Flood Warning", "Snow Squall Warning", "Blizzard Warning",
        "Ice Storm Warning", "Hurricane Warning"],
    4: ["Tornado Watch", "Flash Flood Watch", "Flood Warning", "Winter Storm Warning",
        "Lake Effect Snow Warning", "High Wind Warning", "Tropical Storm Warning",
        "Hurricane Watch", "Extreme Cold Warning", "Extreme Heat Warning"],
    3: ["Severe Thunderstorm Watch", "Flood Watch", "Flood Advisory",
        "Winter Storm Watch", "Winter Weather Advisory", "High Wind Watch",
        "Wind Advisory", "Tropical Storm Watch", "Tropical Cyclone Local Statement",
        "Extreme Cold Watch", "Cold Weather Advisory", "Extreme Heat Watch",
        "Heat Advisory", "Red Flag Warning", "Special Weather Statement",
        "Air Quality Alert"],
    2: ["Fire Weather Watch", "Extreme Fire Danger", "Dense Fog Advisory",
        "Freezing Fog Advisory", "Dense Smoke Advisory", "Air Stagnation Advisory",
        "Freeze Warning", "Freeze Watch", "Frost Advisory", "Lake Wind Advisory"],
}
EVENTS = {name: level for level, names in LEVELS.items() for name in names}
# While one of these is active, check every POLL_SECONDS. Only fast-changing hazards:
# winter, wind, heat and cold products come hours ahead and can last for days.
FAST = {"Tornado Warning", "Tornado Watch", "Severe Thunderstorm Warning",
        "Severe Thunderstorm Watch", "Extreme Wind Warning", "Snow Squall Warning",
        "Flash Flood Warning", "Flash Flood Watch", "Flood Warning", "Flood Watch",
        "Flood Advisory"}
# Follow-ups can arrive as statements; the VTEC code says which alert they continue.
STATEMENTS = {"Severe Weather Statement", "Flash Flood Statement", "Flood Statement"}
VTEC_EVENT = {"TO.W": "Tornado Warning", "SV.W": "Severe Thunderstorm Warning",
              "EW.W": "Extreme Wind Warning", "FF.W": "Flash Flood Warning",
              "FA.W": "Flood Warning", "FL.W": "Flood Warning",
              "FA.Y": "Flood Advisory", "FL.Y": "Flood Advisory"}
THREAT = {"": 0, "CONSIDERABLE": 1, "DESTRUCTIVE": 2, "CATASTROPHIC": 2}
THREAT_KEYS = ("tornadoDamageThreat", "thunderstormDamageThreat", "flashFloodDamageThreat")


def http(url, data=None, tries=3):
    headers = {"User-Agent": UA, "Accept": "application/geo+json"}
    if data is not None:
        data = json.dumps(data).encode()
        headers = {"User-Agent": UA, "Content-Type": "application/json"}
    for n in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            if n == tries - 1:
                raise
            time.sleep(2 * (n + 1))


def fetch():
    url = "https://api.weather.gov/alerts/active?area=ME,NH"
    return http(url)["features"]


def inside(pt, ring):
    x, y, hit = pt[0], pt[1], False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def crosses(a, b, c, d):
    def side(p, q, t):
        return (q[0] - p[0]) * (t[1] - p[1]) - (q[1] - p[1]) * (t[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def overlaps(r1, r2):
    if inside(r1[0], r2) or inside(r2[0], r1):
        return True
    return any(crosses(a, b, c, d) for a, b in zip(r1, r1[1:] + r1[:1])
               for c, d in zip(r2, r2[1:] + r2[:1]))


def coverage(feature):
    """Towns an alert covers. [] = in the valley but between towns; None = not in the valley."""
    geo = feature.get("geometry")
    if geo:
        polys = geo["coordinates"] if geo["type"] == "MultiPolygon" else [geo["coordinates"]]
        rings = [[tuple(c[:2]) for c in poly[0]] for poly in polys]
        towns = [t for t, v in TOWNS.items() if any(inside((v[1], v[0]), ring) for ring in rings)]
        return towns if towns or any(overlaps(ring, AREA) for ring in rings) else None
    codes = set((feature["properties"].get("geocode") or {}).get("UGC") or [])
    return [t for t, v in TOWNS.items() if codes & set(v[2:])] or None


def where(towns):
    if all(t in towns for t, v in TOWNS.items() if len(v) > 2):
        return f"{HOME} + all of {VALLEY}"
    if not towns:
        return f"part of {VALLEY}"
    more = f" +{len(towns) - 3} more" if len(towns) > 3 else ""
    return ", ".join(towns[:3]) + more


def first(params, key):
    return (params.get(key) or [""])[0] or ""


def vtec(params):
    """Fields of the first VTEC line that is still in force, or []."""
    for line in params.get("VTEC") or []:
        v = line.strip("/").split(".")
        if len(v) >= 7 and v[1] not in ("UPG", "CAN", "EXP"):
            return v
    return []


def parse(features, now):
    """Collapse API features to one record per NWS event (VTEC office/type/number)."""
    out = {}
    for f in features:
        p = f["properties"]
        params = p.get("parameters") or {}
        v, event = vtec(params), p.get("event")
        if event in STATEMENTS:
            event = VTEC_EVENT.get(".".join(v[3:5]))
        if (event not in EVENTS or p.get("status", "Actual") != "Actual"
                or p.get("messageType") == "Cancel"):
            continue
        if params.get("VTEC") and not v:    # only cancels or expires something
            continue
        end = p.get("ends") or p.get("expires")
        if end and datetime.fromisoformat(end) <= now:
            continue
        towns = coverage(f)
        if towns is None:
            continue
        # Year keeps next season's event 0001 distinct from this season's.
        year = (p.get("sent") or now.isoformat())[:4]
        if v:
            key = ".".join(v[2:6] + [year])
        elif event == "Special Weather Statement":
            key = p["id"]           # several different ones can be out at once
        else:
            key = f"{event}|{end}"  # no event number, so reissues match on end time
        tag = max((first(params, k).upper() for k in THREAT_KEYS), key=lambda t: THREAT.get(t, 0))
        rec = {
            "event": event, "towns": towns, "end": end, "sent": p.get("sent") or "",
            "threat": THREAT.get(tag, 0), "tag": tag if THREAT.get(tag) else "",
            "headline": first(params, "NWSheadline") or p.get("headline") or "",
            "text": (p.get("description") or "").strip(),
            "instruction": (p.get("instruction") or "").strip(),
        }
        if key in out:              # one event split into parts, such as one per zone
            old = out[key]
            best = max(old, rec, key=lambda x: (HOME in x["towns"], x["sent"]))
            worst = max(old, rec, key=lambda x: x["threat"])
            rec = {**best, "threat": worst["threat"], "tag": worst["tag"],
                   "end": old["end"] if later(old["end"], rec["end"]) else rec["end"],
                   "towns": [t for t in TOWNS if t in old["towns"] or t in rec["towns"]]}
        out[key] = rec
    return out


def clock(iso):
    if not iso:
        return "further notice"
    return datetime.fromisoformat(iso).astimezone(TZ).strftime("%-I:%M %p %a")


def label(key):
    """'KGYX.FF.W.0011.2026' -> 'KGYX.FF.W.0011', to match the text on the NWS page."""
    return key.rsplit(".", 1)[0] if key.count(".") == 4 else ""


def later(a, b):
    return bool(a and b) and datetime.fromisoformat(a) > datetime.fromisoformat(b)


def reason(rec, old):
    """Why this record deserves a push, or None."""
    if old is None:
        return "NEW"
    if rec["threat"] > old["threat"]:
        return "UPGRADED"
    if HOME in rec["towns"] and HOME not in old.get("towns", [HOME]):
        return f"NOW IN {HOME.upper()}"
    if later(rec["end"], old["end"]):
        return "EXTENDED"
    return None


def warning_page(event="Flash Flood Warning", key=""):
    """NWS page with the full text of every active alert of this type, newest first."""
    office = key.split(".")[0][1:] if key.count(".") == 4 else "GYX"
    if office == "WNS":         # tornado/severe watches carry the Storm Prediction Center's ID
        office = "GYX"
    return ("https://forecast.weather.gov/wwamap/wwatxtget.php?"
            f"cwa={office}&wwa={urllib.parse.quote(event.lower())}")


def notify(title, body, priority, tags, click):
    """Send on every configured channel. True if at least one worked."""
    ok = False
    topic = os.getenv("NTFY_TOPIC")
    if topic:
        try:
            http("https://ntfy.sh/", {
                "topic": topic, "title": title, "message": body[:3500],
                "priority": priority, "tags": tags,
                "click": click,
            })
            ok = True
        except Exception as e:
            print(f"ntfy failed: {type(e).__name__}", file=sys.stderr)
    user, pw = os.getenv("GMAIL_USER"), os.getenv("GMAIL_APP_PASSWORD")
    if user and pw:
        try:
            m = EmailMessage()
            m["Subject"], m["From"], m["To"] = title, user, os.getenv("EMAIL_TO") or user
            m.set_content(f"{body}\n\n{click}")
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(user, pw)
                s.send_message(m)
            ok = True
        except Exception as e:
            print(f"email failed: {type(e).__name__}", file=sys.stderr)
    return ok


def check(state, now, features):
    """One pass. Returns (FAST event active?, every push delivered?)."""
    current, known, good = parse(features, now), state["events"], True
    for key, rec in current.items():
        old = known.get(key)
        why = reason(rec, old)
        if why:
            tag = f" ({rec['tag']})" if rec["tag"] else ""
            title = f"{why}: {rec['event']}{tag} - {where(rec['towns'])} until {clock(rec['end'])}"
            covers = "Covers: " + (", ".join(rec["towns"]) or where([]))
            body = "\n\n".join(x for x in (label(key), covers, rec["headline"], rec["text"], rec["instruction"]) if x)
            print(title)
            if not notify(title, body or title, EVENTS[rec["event"]],
                          ["rotating_light"], warning_page(rec["event"], key)):
                good = False
                continue            # not recorded, so the next pass tries again
        known[key] = {"event": rec["event"], "end": rec["end"], "threat": rec["threat"],
                      "towns": rec["towns"], "missing": 0}
    for key in [k for k in known if k not in current]:
        old = known[key]
        if old["end"] and datetime.fromisoformat(old["end"]) <= now:
            del known[key]          # ran its course
            continue
        old["missing"] += 1
        if old["missing"] >= 2 and not old["event"].endswith("Warning"):
            del known[key]          # watches and advisories end quietly
            continue
        if old["missing"] >= 2:     # two passes, so one API hiccup isn't a cancellation
            title = f"ENDED EARLY: {old['event']} no longer active for {where(old.get('towns', [HOME]))}"
            print(title)
            if notify(title, "It was cancelled, replaced, or no longer covers the valley. "
                      "Check weather.gov/gyx before travelling.", 3, ["information_source"],
                      warning_page(old["event"], key)):
                del known[key]
            else:
                good = False
    return any(x["event"] in FAST for x in current.values()), good


def main():
    now = datetime.now(timezone.utc)
    if not os.getenv("NTFY_TOPIC") and not (os.getenv("GMAIL_USER") and os.getenv("GMAIL_APP_PASSWORD")):
        sys.exit("No delivery channel: add the NTFY_TOPIC secret.")
    if "--test" in sys.argv:
        n = len(fetch())
        ok = notify(f"TEST: weather alerts for {VALLEY}",
                    f"Delivery works. NWS API reached; {n} alert(s) of any type active in ME and NH now.", 5, ["test_tube"],
                    warning_page())
        sys.exit(0 if ok else 1)
    before = STATE.read_text() if STATE.exists() else ""
    state = json.loads(before) if before else {"events": {}, "heartbeat": ""}
    good, stop = True, time.monotonic() + LOOP_MINUTES * 60
    while True:
        now = datetime.now(timezone.utc)
        try:
            active, good = check(state, now, fetch())
        except Exception as e:
            print(f"check failed: {type(e).__name__}: {e}", file=sys.stderr)
            active, good = any(x["event"] in FAST for x in state["events"].values()), False
        hb = state["heartbeat"]
        if good and (not hb or now - datetime.fromisoformat(hb) >= timedelta(days=7)):
            if notify("Weather alert scanner is running", "Weekly check-in. If these stop, the scanner has stopped.",
                      2, ["white_check_mark"], warning_page()):
                state["heartbeat"] = now.isoformat()
        after = json.dumps(state, indent=1)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(after)
        recheck = any(x["missing"] for x in state["events"].values())
        if not (active or recheck) or time.monotonic() + POLL_SECONDS > stop:
            break
        time.sleep(POLL_SECONDS)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"changed={'true' if after != before else 'false'}\n")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
