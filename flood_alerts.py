#!/usr/bin/env python3
"""Push NWS warnings for one point to a phone (ntfy) and, optionally, Gmail.

Standard library only. Quiet weather: one check, then exit. While any FAST
event is active for the point: keep checking every POLL_SECONDS.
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

LAT = os.getenv("LAT") or "44.0165"      # Fryeburg, ME
LON = os.getenv("LON") or "-70.9806"
PLACE = os.getenv("PLACE") or "Fryeburg"
STATE = Path(os.getenv("STATE_FILE") or "state/state.json")
POLL_SECONDS = int(os.getenv("POLL_SECONDS") or 30)
LOOP_MINUTES = float(os.getenv("LOOP_MINUTES") or 55)
TZ = ZoneInfo("America/New_York")
UA = "fryeburg-flood-alerts (aaronperry-dev.github.io)"

# event -> ntfy priority (5 = max, 3 = normal). Delete a line to stop that alert.
EVENTS = {
    "Tornado Warning": 5,
    "Severe Thunderstorm Warning": 5,
    "Tornado Watch": 4,
    "Severe Thunderstorm Watch": 3,
    "Blizzard Warning": 5,
    "Winter Storm Warning": 4,
    "Flash Flood Warning": 5,
    "Flood Warning": 4,
    "Flash Flood Watch": 4,
    "Flood Watch": 3,
    "Flood Advisory": 3,
}
# While one of these is active, check every POLL_SECONDS. Winter warnings are left
# out: they are issued hours ahead and can last for days.
FAST = set(EVENTS) - {"Blizzard Warning", "Winter Storm Warning"}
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
    url = f"https://api.weather.gov/alerts/active?point={LAT},{LON}"
    return http(url)["features"]


def first(params, key):
    return (params.get(key) or [""])[0] or ""


def parse(features, now):
    """Collapse API features to one record per NWS event (VTEC office/type/number)."""
    out = {}
    for f in features:
        p = f["properties"]
        if (p.get("event") not in EVENTS or p.get("status", "Actual") != "Actual"
                or p.get("messageType") == "Cancel"):
            continue
        params = p.get("parameters") or {}
        end = p.get("ends") or p.get("expires")
        if end and datetime.fromisoformat(end) <= now:
            continue
        v = first(params, "VTEC").strip("/").split(".")
        # Year keeps next season's event 0001 distinct from this season's.
        year = (p.get("sent") or now.isoformat())[:4]
        key = ".".join(v[2:6] + [year]) if len(v) >= 7 else p["id"]
        tag = max((first(params, k).upper() for k in THREAT_KEYS), key=lambda t: THREAT.get(t, 0))
        rec = {
            "event": p["event"], "end": end, "sent": p.get("sent") or "",
            "threat": THREAT.get(tag, 0), "tag": tag if THREAT.get(tag) else "",
            "headline": first(params, "NWSheadline") or p.get("headline") or "",
            "text": (p.get("description") or "").strip(),
            "instruction": (p.get("instruction") or "").strip(),
        }
        if key not in out or rec["sent"] > out[key]["sent"]:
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
            title = f"{why}: {rec['event']}{tag} - {PLACE} until {clock(rec['end'])}"
            body = "\n\n".join(x for x in (label(key), rec["headline"], rec["text"], rec["instruction"]) if x)
            print(title)
            if not notify(title, body or title, EVENTS[rec["event"]],
                          ["rotating_light"], warning_page(rec["event"], key)):
                good = False
                continue            # not recorded, so the next pass tries again
        known[key] = {"event": rec["event"], "end": rec["end"], "threat": rec["threat"], "missing": 0}
    for key in [k for k in known if k not in current]:
        old = known[key]
        if old["end"] and datetime.fromisoformat(old["end"]) <= now:
            del known[key]          # ran its course
            continue
        old["missing"] += 1
        if old["missing"] >= 2:     # two passes, so one API hiccup isn't a cancellation
            title = f"ENDED EARLY: {old['event']} no longer active for {PLACE}"
            print(title)
            if notify(title, "It was cancelled, replaced, or no longer covers this point. "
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
        ok = notify(f"TEST: weather alerts for {PLACE}",
                    f"Delivery works. NWS API reached; {n} alert(s) of any type active now.", 5, ["test_tube"],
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
