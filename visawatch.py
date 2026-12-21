#!/usr/bin/env python3
"""VisaWatch: silent B1/B2 India slot-report watcher. Standard library only.

Reads public third-party reports, keeps state in state.json, and sends a
Telegram message only for a fresh, new, qualifying report. It never touches
the official visa portal and never books anything.
"""
import html, json, os, re, socket, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone, date

IST = timezone(timedelta(hours=5, minutes=30))
LAST_OK_DATE = date(2027, 3, 30)          # 31 Mar 2027 and later never qualify
FRESH_MIN = int(os.environ.get("FRESH_MIN", "30"))
REOPEN_HOURS = 3                           # unseen this long, then seen again = reopened
BOOK = "https://www.usvisascheduling.com/"
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
UA = "VisaWatch-personal/1.0 (+personal applicant alert; 1 request per source per 5 min)"
CITIES = {"hyderabad": "Hyderabad", "chennai": "Chennai", "mumbai": "Mumbai",
          "new delhi": "New Delhi", "delhi": "New Delhi", "kolkata": "Kolkata"}
MON = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONRE = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"

# GitHub's runners have no IPv6 route; a host that also publishes an IPv6 address can
# fail with "Network is unreachable". Always connect over IPv4.
_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, family=0, *a, **k: _getaddrinfo(host, port, socket.AF_INET, *a, **k)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in (1, 2):                      # one retry for transient network errors
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError:
            raise                               # the site answered; do not hammer it
        except OSError:
            if attempt == 2:
                raise
            time.sleep(4)


def text_of(fragment):
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d|td|th|span)>", "\n", fragment)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return re.sub(r"[ \t\xa0]+", " ", t)


def city_in(s):
    s = s.lower()
    for k in ("new delhi", "hyderabad", "chennai", "mumbai", "kolkata", "delhi"):
        if k in s:
            return CITIES[k]
    return None


def is_b1b2(s):
    """True only for plain B1/B2 (not B1-only, B2-only, TCN, dropbox, emergency)."""
    s = s.upper().replace(" ", "")
    return bool(re.search(r"B-?1/B-?2", s)) and not re.search(r"TCN|THIRDCOUNTRY|DROPBOX|EMERGENCY|WAIVER", s)


def kind_of(s):
    s = s.upper()
    if re.search(r"OFC|VAC|BIOMETRIC", s):
        return "OFC"
    if re.search(r"CONSULAR|INTERVIEW|EMBASSY|CONSULATE", s):
        return "CONSULAR"
    return None


def mkdate(d, mon, y):
    try:
        return date(int(y), MON[mon[:3].lower()], int(d))
    except (ValueError, KeyError):
        return None


# ---------- source 1: SlotWatch public Telegram channel preview ----------
def parse_slotwatch_channel(page, src_url="https://t.me/s/slotwatch"):
    out = []
    for m in re.finditer(r'data-post="([\w]+/\d+)"(.*?)(?=data-post="|\Z)', page, re.S):
        post, body = m.group(1), m.group(2)
        tm = re.search(r'<time[^>]*datetime="([^"]+)"', body)
        tx = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', body, re.S)
        if not tm or not tx:
            continue
        posted = datetime.fromisoformat(tm.group(1).replace("Z", "+00:00"))
        txt = text_of(tx.group(1))
        lines = [l.strip() for l in txt.split("\n") if l.strip()]
        if not lines:
            continue
        head = lines[0]
        city, kind = city_in(head), kind_of(head)
        if not city or not kind or not is_b1b2(head):
            continue
        seen = posted
        sm = re.search(r"Seen:?\s*(\d{1,2})\s+" + MONRE + r",?\s*(\d{1,2}):(\d{2})\s*([ap]m)", txt, re.I)
        if sm:
            hh = int(sm.group(3)) % 12 + (12 if sm.group(5).lower() == "pm" else 0)
            p = posted.astimezone(IST)
            cand = datetime(p.year, MON[sm.group(2).lower()], int(sm.group(1)), hh, int(sm.group(4)), tzinfo=IST)
            if cand - p > timedelta(days=2):          # year boundary
                cand = cand.replace(year=p.year - 1)
            seen = cand
        dates = set()
        for dm in re.finditer(MONRE + r"\s+(\d{4})\s*:\s*([\d,\s]+)", txt):
            for d in re.findall(r"\d{1,2}", dm.group(3)):
                dates.add(mkdate(d, dm.group(1), dm.group(2)))
        hm = re.search(r"(\d{1,2})\s+" + MONRE + r"\s+(\d{4})", head)
        if hm:
            dates.add(mkdate(hm.group(1), hm.group(2), hm.group(3)))
        for d in sorted(x for x in dates if x):
            out.append({"city": city, "kind": kind, "date": d.isoformat(), "seats": None,
                        "seen": seen.astimezone(IST).isoformat(timespec="minutes"),
                        "source": "SlotWatch Telegram channel",
                        "url": "https://t.me/" + post})
    return out


# ---------- source 2: EarlyVisaSlots availability page ----------
# Each card on the page reads: [section heading] / location / status / origin country /
# destination country / "Available Dates:" / date + "N slots" pairs / "Last checked ..." / "Get Help".
def parse_earlyvisaslots(page, now, src_url="https://www.earlyvisaslots.in/slot-availability"):
    out, section = [], ""
    year = now.astimezone(IST).year
    for chunk in text_of(page).split("Get Help"):
        lines = [l.strip() for l in chunk.split("\n") if l.strip()]
        st = [i for i, l in enumerate(lines) if re.fullmatch(r"\W*(Available|Limited|Unavailable|Unknown)", l)]
        if not st or st[-1] < 1:
            continue
        i = st[-1]
        if i >= 2 and re.search(r"(?i)visa|interview|stamping|biometric|B-?1/B-?2", lines[i - 2]):
            section = lines[i - 2]
        place = lines[i - 1]
        origin = lines[i + 1] if i + 1 < len(lines) else ""
        dest = lines[i + 2] if i + 2 < len(lines) else ""
        city, kind = city_in(place), kind_of(section)
        if origin != "India" or dest != "United States" or not city or not kind or not is_b1b2(section):
            continue
        body = " ".join(lines[i:])
        cm = re.search(r"Last checked:?\s+(\d{1,2})\s+" + MONRE + r"(?:\s+\d{4})?,?\s*(\d{1,2}):(\d{2})\s*IST", body)
        seen = None
        if cm:
            seen = datetime(year, MON[cm.group(2).lower()], int(cm.group(1)), int(cm.group(3)), int(cm.group(4)), tzinfo=IST)
            if seen - now > timedelta(days=2):
                seen = seen.replace(year=year - 1)
        for dm in re.finditer(r"(\d{1,2})\s+" + MONRE + r"\s+(\d{4})\s+[A-Za-z]{3}\s+(\d+)\s+slots?", body):
            d = mkdate(dm.group(1), dm.group(2), dm.group(3))
            if d:
                out.append({"city": city, "kind": kind, "date": d.isoformat(), "seats": int(dm.group(4)),
                            "seen": seen.isoformat(timespec="minutes") if seen else None,
                            "source": "EarlyVisaSlots page", "url": src_url})
    return out


SOURCES = [
    ("slotwatch_tg", "https://t.me/s/slotwatch", lambda p, now: parse_slotwatch_channel(p)),
    ("earlyvisaslots", "https://www.earlyvisaslots.in/slot-availability", parse_earlyvisaslots),
]


# ---------- decision logic ----------
def decide(reports, state, now):
    """Return the reports to alert on; update state['seen'] in place."""
    seen, alerts, today = state.setdefault("seen", {}), [], now.astimezone(IST).date()
    for r in reports:
        d = date.fromisoformat(r["date"])
        if d < today or d > LAST_OK_DATE:
            continue
        if not r["seen"]:
            continue                          # no reliable timestamp: never treated as live
        obs = datetime.fromisoformat(r["seen"])
        age = (now - obs).total_seconds() / 60
        key = "|".join((r["city"], r["kind"], r["date"]))
        prev = seen.get(key)
        fresh = -5 <= age <= FRESH_MIN
        if fresh:
            is_new = prev is None or not prev.get("notified")
            reopened = bool(prev) and prev.get("notified") and \
                obs - datetime.fromisoformat(prev["last_obs"]) > timedelta(hours=REOPEN_HOURS)
            more = bool(prev) and prev.get("notified") and (prev.get("seats") or 0) < 3 <= (r["seats"] or 0)
            if is_new or reopened or more:
                alerts.append(dict(r, age=max(0, round(age)), reopened=reopened))
        if prev is None or obs >= datetime.fromisoformat(prev["last_obs"]):
            seen[key] = {"last_obs": r["seen"], "seats": r["seats"],
                         "notified": bool(prev and prev.get("notified"))}
    for k in [k for k in seen if date.fromisoformat(k.split("|")[2]) < today]:
        del seen[k]
    # one alert per key, interviews first, then earliest date
    uniq = {}
    for a in alerts:
        k = "|".join((a["city"], a["kind"], a["date"]))
        if k not in uniq or (a["seats"] or 0) > (uniq[k]["seats"] or 0):
            uniq[k] = a
    return sorted(uniq.values(), key=lambda a: (a["kind"] != "CONSULAR", a["date"]))


def format_alert(alerts, state):
    seen = state.get("seen", {})
    lines = ["US B1/B2 slot report (India)"]
    for a in alerts[:8]:
        d = date.fromisoformat(a["date"]).strftime("%d %b %Y")
        kind = "CONSULAR INTERVIEW" if a["kind"] == "CONSULAR" else "OFC BIOMETRICS"
        if a["seats"] is None:
            cap = "seats unknown, room for 3 NOT confirmed"
        elif a["seats"] >= 3:
            cap = f"{a['seats']} seats reported, 3 may fit"
        else:
            cap = f"only {a['seats']} seat(s) reported, 3 do NOT fit"
        other = "OFC" if a["kind"] == "CONSULAR" else "CONSULAR"
        has_other = any(k.startswith(a["city"] + "|" + other + "|") for k in seen)
        part = "other appointment type also reported for this city" if has_other else \
            ("PARTIAL: interview only" if a["kind"] == "CONSULAR" else "PARTIAL: OFC only")
        t = datetime.fromisoformat(a["seen"]).strftime("%d %b %H:%M IST")
        lines += ["", f"{a['city']} | {kind} | {d}" + (" (reopened)" if a.get("reopened") else ""),
                  cap, part, f"Seen {t} ({a['age']} min ago)",
                  f"Source: {a['source']} (third-party report, NOT verified in your account)", a["url"]]
    if len(alerts) > 8:
        lines += ["", f"+{len(alerts) - 8} more dates"]
    lines += ["", "Book yourself: " + BOOK]
    return "\n".join(lines)


def telegram(text):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("telegram: secrets missing, not sent"); return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % tok, data, timeout=20) as r:
            return json.load(r).get("ok", False)
    except urllib.error.HTTPError as e:         # never print the token or the URL
        try:
            why = json.load(e).get("description", "")
        except Exception:
            why = ""
        print("telegram: send failed: HTTP", e.code, why); return False
    except Exception as e:
        print("telegram: send failed:", type(e).__name__); return False


def main():
    now = datetime.now(timezone.utc)
    if now.astimezone(IST).date() > LAST_OK_DATE:
        print("deadline passed; nothing to do"); return 0
    if os.environ.get("SEND_TEST") == "true":
        ok = telegram("VisaWatch TEST message. This is not a real slot. If you can read this, alerts work.")
        print("test sent:", ok); return 0 if ok else 1
    try:
        state = json.load(open(STATE_FILE))
    except (OSError, ValueError):
        state = {}
    reports, health = [], {}
    for name, url, parser in SOURCES:
        try:
            page = fetch(url)
            got = parser(page, now)
            reports += got
            health[name] = {"ok": True, "rows": len(got), "timed": sum(1 for g in got if g["seen"])}
            if os.environ.get("DEBUG_DUMP") == "true":
                os.makedirs("debug", exist_ok=True)
                open(f"debug/{name}.txt", "w").write(text_of(page)[:250000])
        except Exception as e:
            health[name] = {"ok": False, "error": type(e).__name__ + ": " + str(e)[:120]}
    alerts = decide(reports, state, now)
    if alerts:
        if telegram(format_alert(alerts, state)):
            for a in alerts:
                state["seen"]["|".join((a["city"], a["kind"], a["date"]))]["notified"] = True
            state["alerts_sent"] = state.get("alerts_sent", 0) + 1
        else:
            print("alert NOT delivered; will retry next run")
    state["last_run_hour"] = now.astimezone(IST).isoformat(timespec="hours")  # hourly, so state is committed at most once an hour when nothing changes
    state["health"] = health
    json.dump(state, open(STATE_FILE, "w"), indent=1, sort_keys=True)
    print(json.dumps({"reports": len(reports), "alerts": len(alerts), "health": health}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
