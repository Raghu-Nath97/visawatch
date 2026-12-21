import json, unittest
from datetime import datetime, timedelta, timezone
import visawatch as v

IST = v.IST
NOW = datetime(2026, 12, 21, 20, 35, tzinfo=IST)


def tg_post(n, iso, text):
    return (f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="slotwatch/{n}">'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text}</div>'
            f'<a class="tgme_widget_message_date"><time datetime="{iso}" class="time">15:01</time></a></div></div>')


SLOT = ('<b>\U0001F6A8 {city} · {visa} · {kind} — {first}</b><br/>━━━━━━<br/><b>\U0001F4C5 2 open dates</b><br/>'
        '{lines}<br/>┈┈┈┈<br/>\U0001F552 Seen: <b>{seen}</b><br/><i>⚡ be quick</i>')


def r(city="Kolkata", kind="CONSULAR", d="2027-02-17", seats=None, mins=5):
    return {"city": city, "kind": kind, "date": d, "seats": seats,
            "seen": (NOW - timedelta(minutes=mins)).isoformat(timespec="minutes"),
            "source": "t", "url": "u"}


class T(unittest.TestCase):
    def test_telegram_parse(self):
        page = tg_post(1, "2026-12-21T15:01:00+00:00", SLOT.format(
            city="NEW DELHI", visa="B1/B2", kind="OFC", first="9 Feb 2027",
            lines="Feb 2027: 9, 12<br/>Apr 2027: 1", seen="21 Dec, 8:31 pm IST"))
        page += tg_post(2, "2026-12-21T15:10:00+00:00", SLOT.format(
            city="HYDERABAD", visa="H1B", kind="OFC", first="21 Jun 2027", lines="Jun 2027: 21", seen="21 Dec, 8:40 pm IST"))
        page += tg_post(3, "2026-12-21T15:12:00+00:00", "Join our giveaway! B1/B2 Mumbai OFC passes")
        page += tg_post(4, "2026-12-21T15:13:00+00:00", SLOT.format(
            city="CHENNAI", visa="B1/B2 (TCN)", kind="CONSULAR", first="4 Jan 2027", lines="Jan 2027: 4", seen="21 Dec, 8:43 pm IST"))
        got = v.parse_slotwatch_channel(page)
        self.assertEqual({(g["city"], g["kind"], g["date"]) for g in got},
                         {("New Delhi", "OFC", "2027-02-09"), ("New Delhi", "OFC", "2027-02-12"),
                          ("New Delhi", "OFC", "2027-04-01")})
        self.assertTrue(all(g["seen"].startswith("2026-12-21T20:31") for g in got))
        self.assertEqual(got[0]["url"], "https://t.me/slotwatch/1")

    def test_early_parse(self):
        ev = lambda n, d, k: ('{"@type": "Event", "name": "%s", "startDate": "%s", "endDate": "%s", "location": {"@type": "Place", "name": "x"}, '
                              '"description": "%d slot(s) visible", "url": "u"}' % (n, d, d, k))
        page = '<script type="application/ld+json">[' + ",".join([
            ev("B1/B2 Visitor (OFC / Biometric) Appointment Slot \u2014 Chennai", "2027-01-09", 5),
            ev("B1/B2 Visitor (OFC / Biometric) Appointment Slot \u2014 Vancouver", "2027-03-10", 3),
            ev("B1/B2 Interview (Consular) Appointment Slot \u2014 Kolkata", "2027-02-17", 1),
            ev("B1/B2 Interview (Consular) Appointment Slot \u2014 Abu Dhabi", "2027-02-05", 1),
            ev("B1/B2 Visitor (OFC / Biometric) Appointment Slot \u2014 Hyderabad VAC", "2027-02-03", 2),
            ev("National Visa: Student Visa Appointment Slot \u2014 Chennai", "2027-02-09", 4)]) + ']</script>'
        page += """<div>Last checked 21 Dec, 20:20 IST (15 min ago)</div><div>Chennai ✅ Available</div><div>09 Jan 2027 Sat 5 slots</div>
        <div>Last checked 21 Dec, 14:21 IST</div><div>Kolkata ✅ Available</div><div>17 Feb 2027 Wed 1 slot</div>"""
        got = v.parse_earlyvisaslots(page, NOW)
        self.assertEqual([(g["city"], g["kind"], g["date"], g["seats"], (g["seen"] or "")[11:16]) for g in got],
                         [("Chennai", "OFC", "2027-01-09", 5, "20:20"), ("Kolkata", "CONSULAR", "2027-02-17", 1, "14:21"),
                          ("Hyderabad", "OFC", "2027-02-03", 2, "")])
        self.assertEqual([a["city"] for a in v.decide(got, {}, NOW)], ["Chennai"])   # stale + untimed stay silent

    def test_deadline(self):
        st = {}
        a = v.decide([r(d="2027-03-30"), r(d="2027-03-31"), r(d="2027-04-12"), r(d="2026-12-15")], st, NOW)
        self.assertEqual([x["date"] for x in a], ["2027-03-30"])

    def test_stale_then_fresh(self):
        st = {}
        self.assertEqual(v.decide([r(mins=400)], st, NOW), [])          # stale: recorded, silent
        self.assertEqual(len(v.decide([r(mins=3)], st, NOW)), 1)        # first time fresh: alert

    def test_duplicate_and_reopen(self):
        st = {}
        a = v.decide([r(mins=3)], st, NOW)
        for x in a:
            st["seen"]["|".join((x["city"], x["kind"], x["date"]))]["notified"] = True
        later = NOW + timedelta(minutes=30)
        rep = r(); rep["seen"] = (later - timedelta(minutes=2)).isoformat(timespec="minutes")
        self.assertEqual(v.decide([rep], st, later), [])                 # unchanged repeat: silent
        much = NOW + timedelta(hours=6)
        rep2 = r(); rep2["seen"] = (much - timedelta(minutes=2)).isoformat(timespec="minutes")
        out = v.decide([rep2], st, much)
        self.assertEqual(len(out), 1); self.assertTrue(out[0]["reopened"])

    def test_unsent_alert_retries(self):
        st = {}
        self.assertEqual(len(v.decide([r(mins=3)], st, NOW)), 1)        # send failed: notified stays False
        self.assertEqual(len(v.decide([r(mins=8)], st, NOW)), 1)

    def test_seats_and_message(self):
        st = {}
        a = v.decide([r(seats=None), r(city="Chennai", kind="OFC", d="2027-01-09", seats=5),
                      r(city="Mumbai", kind="OFC", d="2027-01-14", seats=1)], st, NOW)
        msg = v.format_alert(a, st)
        self.assertTrue(msg.index("Kolkata") < msg.index("Chennai"))    # interview first
        self.assertIn("seats unknown, room for 3 NOT confirmed", msg)
        self.assertIn("5 seats reported, 3 may fit", msg)
        self.assertIn("only 1 seat(s) reported, 3 do NOT fit", msg)
        self.assertIn("PARTIAL: interview only", msg)
        self.assertIn("NOT verified in your account", msg)
        self.assertIn(v.BOOK, msg)

    def test_no_reports_silent(self):
        self.assertEqual(v.decide([], {}, NOW), [])


if __name__ == "__main__":
    unittest.main()
