"""Keyboard and mouse charge in the column: python3 -m unittest discover -s tests"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("FRAKPANEL_DATA", tempfile.mkdtemp())
import batteries  # noqa: E402
import edged  # noqa: E402


def dev(kind, percent, name="x"):
    return {"kind": kind, "name": name, "percent": percent}


class Kind(unittest.TestCase):
    def test_a_keyboard_with_a_mouse_collection_is_a_keyboard(self):
        self.assertEqual(batteries.kind_of({"HIDClass", "Mouse", "Keyboard"}), "keyboard")

    def test_mouse_and_neither(self):
        self.assertEqual(batteries.kind_of({"HIDClass", "Mouse"}), "mouse")
        self.assertIsNone(batteries.kind_of({"HIDClass", "MEDIA"}))


class Rows(unittest.TestCase):
    def setUp(self):
        self.devices, self.logged = [], []
        self.b = batteries.Batteries(self.logged.append, lambda: self.devices)

    def rows(self, *devices):
        self.devices = list(devices)
        self.b.refresh()
        return [(r["kind"], r["percent"]) for r in self.b.rows]

    def test_keyboard_first_and_zero_is_a_level(self):
        self.assertEqual(self.rows(dev("mouse", 0), dev("keyboard", 100)), [("keyboard", 100), ("mouse", 0)])

    def test_never_seen_is_not_listed(self):
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.rows(dev("keyboard", None)), [])

    def test_gone_shows_as_unknown_not_stale(self):
        self.rows(dev("keyboard", 55), dev("mouse", 60))
        self.assertEqual(self.rows(dev("mouse", 60)), [("keyboard", None), ("mouse", 60)])
        self.assertEqual(self.rows(dev("keyboard", 54), dev("mouse", 60)), [("keyboard", 54), ("mouse", 60)])

    def test_lowest_of_two(self):
        self.assertEqual(self.rows(dev("keyboard", 80), dev("keyboard", 15)), [("keyboard", 15)])

    def test_a_failing_read_is_logged_once_and_clears_levels(self):
        self.rows(dev("mouse", 60))

        def broken():
            raise OSError("no")
        self.b.read = broken
        self.b.refresh()
        self.b.refresh()
        self.assertEqual(self.b.rows, [{"kind": "mouse", "name": "", "percent": None}])
        self.assertEqual(len(self.logged), 1)


class Api(unittest.TestCase):
    def test_layout_carries_the_rows(self):
        b = batteries.Batteries(lambda m: None, lambda: [dev("mouse", 60, "MX")])
        b.refresh()

        class Relay:
            def status(self):
                return {}

        class H(edged.Handler):
            layout, relay, batteries = edged.Layout(), Relay(), b
        srv = edged.Server(("127.0.0.1", 0), H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request("GET", "/layout")
        self.assertEqual(json.loads(c.getresponse().read())["batteries"], [{"kind": "mouse", "name": "MX", "percent": 60}])


if __name__ == "__main__":
    unittest.main()
