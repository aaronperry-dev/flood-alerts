import sys, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).parents[1]))
import flood_alerts as fa

NOW = datetime(2026, 12, 24, 23, 15, tzinfo=timezone.utc)

def feat(threat="", end="2026-12-24T23:45:00-05:00", etn="0012", event="Flash Flood Warning", sent="2026-12-24T18:11:00-05:00"):
    params = {"VTEC": [f"/O.NEW.KGYX.FF.W.{etn}.261224T2311Z-261225T0445Z/"]}
    if threat: params["flashFloodDamageThreat"] = [threat]
    return {"properties": {"id": "x" + etn, "event": event, "status": "Actual", "messageType": "Alert",
            "sent": sent, "ends": end, "expires": end, "headline": "h", "description": "d", "instruction": "i", "parameters": params}}

class T(unittest.TestCase):
    def setUp(self):
        self.state = {"events": {}, "heartbeat": ""}
        p = mock.patch.object(fa, "notify", return_value=True); self.n = p.start(); self.addCleanup(p.stop)
    def go(self, *f, now=NOW): return fa.check(self.state, now, list(f))
    def titles(self): return [c.args[0] for c in self.n.call_args_list]
    def test_base_warning_pushes_once_at_max(self):
        self.go(feat()); self.go(feat())
        self.assertEqual(self.titles(), ["NEW: Flash Flood Warning - Fryeburg until 11:45 PM Thu"])
        self.assertEqual(self.n.call_args.args[2], 5)
    def test_upgrade_and_extension(self):
        self.go(feat()); self.go(feat("CONSIDERABLE")); self.go(feat("CONSIDERABLE", "2026-12-25T02:00:00-05:00"))
        self.assertEqual([t.split(":")[0] for t in self.titles()], ["NEW", "UPGRADED", "EXTENDED"])
    def test_second_warning_is_new(self):
        self.go(feat()); self.go(feat(), feat(etn="0013")); self.assertEqual(len(self.titles()), 2)
    def test_cancel_needs_two_misses(self):
        self.go(feat()); self.go(); self.assertEqual(len(self.titles()), 1)
        self.go(); self.assertTrue(self.titles()[1].startswith("ENDED EARLY")); self.assertEqual(self.state["events"], {})
    def test_blip_is_silent(self):
        self.go(feat()); self.go(); self.go(feat()); self.go(); self.assertEqual(len(self.titles()), 1)
    def test_natural_expiry_is_silent(self):
        self.go(feat()); self.go(now=datetime(2026, 12, 25, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(len(self.titles()), 1); self.assertEqual(self.state["events"], {})
    def test_failed_push_retries(self):
        self.n.return_value = False; self.assertFalse(self.go(feat())[1]); self.assertEqual(self.state["events"], {})
        self.n.return_value = True; self.assertTrue(self.go(feat())[1]); self.assertEqual(len(self.titles()), 2)
    def test_other_events_ignored(self):
        self.assertEqual(self.go(feat(event="Wind Advisory")), (False, True)); self.assertEqual(self.titles(), [])
if __name__ == "__main__": unittest.main()
