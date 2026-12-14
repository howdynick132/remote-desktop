"""Run from the repository root with python tests/test_viewer_markup.py."""
from html.parser import HTMLParser
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Markup(HTMLParser):
    def __init__(self, host, page):
        super().__init__()
        self.tags = []
        self.source = (ROOT / host / "web" / page).read_text(encoding="utf-8")
        self.feed(self.source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def one(self, tag):
        match, = [attrs for name, attrs in self.tags if name == tag]
        return match

    def by_id(self, key):
        match, = [attrs for _, attrs in self.tags if attrs.get("id") == key]
        return match


class ViewerMarkup(unittest.TestCase):
    def test_login(self):
        for host in ("windows", "mac"):
            with self.subTest(host=host):
                page = Markup(host, "login.html")
                form = page.one("form")
                self.assertEqual(form["method"].lower(), "post")
                self.assertEqual(form["action"], "/login")
                field = page.by_id("password")
                self.assertEqual(field["type"], "password")
                self.assertEqual(field["name"], "password")
                self.assertIn("required", field)
                self.assertEqual(field["autocomplete"], "current-password")
                self.assertEqual(page.one("label")["for"], field["id"])
                error = page.by_id(field["aria-describedby"])
                self.assertEqual(error["role"], "alert")
                self.assertEqual(page.source.count("{{ERROR}}"), 1)

    def test_viewer(self):
        for host in ("windows", "mac"):
            with self.subTest(host=host):
                page = Markup(host, "desktop.html")
                status_id = "status" if host == "mac" else "status-message"
                self.assertEqual(page.by_id(status_id)["role"], "status")
                if host == "windows":
                    self.assertEqual(page.by_id("status-fps")["aria-hidden"], "true")
                self.assertTrue(page.by_id("screen")["aria-label"])
                groups = [a for _, a in page.tags if a.get("role") == "group"]
                self.assertTrue(any(a.get("aria-label") for a in groups))
                if host == "mac":
                    self.assertNotEqual(page.by_id("previous")["aria-label"],
                                        page.by_id("next")["aria-label"])
                else:
                    for key in ("resolution", "latency"):
                        hint = page.by_id(key)["aria-describedby"]
                        self.assertEqual(page.by_id(hint)["role"], "status")

    def test_references(self):
        for host in ("windows", "mac"):
            for name in ("login.html", "desktop.html"):
                with self.subTest(host=host, name=name):
                    page = Markup(host, name)
                    ids = [a["id"] for _, a in page.tags if "id" in a]
                    self.assertEqual(len(ids), len(set(ids)))
                    for _, attrs in page.tags:
                        for key in ("for", "aria-controls", "aria-describedby", "aria-labelledby"):
                            for target in attrs.get(key, "").split():
                                self.assertIn(target, ids)


if __name__ == "__main__":
    unittest.main()
