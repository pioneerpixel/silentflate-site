"""python -m unittest discover -s .github"""

import copy
import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import alerts


def value(*timeline, currency="USD", unit="per_1m_tokens", tz=None):
    return {"currency": currency, "unit": unit, "tz": tz, "timeline": [
        {"value": v, "from": start, "until": until} for v, start, until in timeline]}


def change(seed, label="PRICE_INCREASE", cause="schedule", tz=None, at="2027-01-01T00:00:00Z",
           name=None):
    stated = value(("0.75", None, "2026-12-31"), ("1.5", "2027-01-01", None), tz=tz)
    first, second = stated["timeline"]
    boundary = cause == "schedule"
    return {"change_id": hashlib.sha256(str(seed).encode()).hexdigest()[:32], "label": label,
            "cause": cause, "vendor": "google", "key": f"k{seed}",
            "value_label": name or f"Model {seed}, input", "effective_at": at,
            "detected_at": at,
            "before": stated, "after": stated,
            "before_segment": first if boundary else None,
            "after_segment": second if boundary else None}


OLD = [change(f"old{n}", "VALUE_ADDED", "page_edit", at="2026-12-21T19:18:05Z") for n in range(21)]
JANUARY = OLD + [change(n) for n in range(67)]


class Hub:
    """The issues of the repository; go() is one run of the workflow."""

    def __init__(self):
        self.issues = []

    def go(self, changes, author=alerts.BOT, **pages):
        issue = alerts.compose(
            {"changes": changes}, {"pages": [{"page_id": "openai-pricing", "status": "OK"}] + [
                {"page_id": page.replace("_", "-"), "status": s} for page, s in pages.items()]},
            self.issues)
        if issue:
            self.issues.append({"number": len(self.issues) + 1, "user": {"login": author}, **issue})
        return issue


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()

    def test_each_change_is_told_once(self):
        go = self.hub.go
        self.assertEqual(go(OLD)["title"], "silentflate: 21 values added")
        self.assertIsNone(go(OLD))
        issue = go(JANUARY)
        self.assertEqual(issue["title"], "silentflate: 67 price increases")
        self.assertIn("\n  $0.75 -> $1.5 per 1m tokens (from 2027-01-01) google: Model 0, input\n",
                      issue["body"])
        self.assertNotIn("old", issue["body"])
        self.assertIsNone(go(OLD))         # the data is taken back,
        self.assertIsNone(go(JANUARY))     # and published again
        # A run that never started: the next one tells everything.
        self.assertEqual(go(JANUARY + [change("x"), change("y")])["title"],
                         "silentflate: 2 price increases")

    def test_only_its_own_issues_count(self):
        self.hub.go(JANUARY, author="stranger")
        self.assertIsNotNone(self.hub.go(JANUARY))
        self.hub.issues[-1]["body"] += "\n\nedited by hand"     # the marker is not at the end
        self.assertIsNotNone(self.hub.go(JANUARY))
        self.hub.issues.append({"number": 9, "user": {"login": alerts.BOT}, "body": None})
        self.assertIsNone(self.hub.go(JANUARY))
        self.hub.issues.clear()                                 # deleted: told again
        self.assertIsNotNone(self.hub.go(JANUARY))

    def test_page_status(self):
        go = self.hub.go
        go(OLD)
        issue = go(OLD, google_pricing="BROKEN")
        self.assertEqual(issue["title"], "silentflate: google-pricing BROKEN")
        self.assertIn("google-pricing: BROKEN, its items may be out of date (new)", issue["body"])
        self.assertIsNone(go(OLD, google_pricing="BROKEN"))
        self.assertIn("may be out of date\n", go(JANUARY, google_pricing="BROKEN")["body"])
        self.hub.issues.reverse()                               # the newest by number counts
        issue = go(JANUARY, google_pricing="OK")
        self.assertEqual(issue["title"], "silentflate: google-pricing read again")
        self.assertIn("google-pricing: read again (was BROKEN)", issue["body"])
        self.assertIsNone(go(JANUARY))

    def test_a_page_that_left_the_file_was_not_read(self):
        """A broken post that leaves its blog's list is no longer named. Nobody read it."""
        go = self.hub.go
        go(OLD, **{"blog.post-1": "BROKEN"})
        issue = go(OLD)
        self.assertEqual(issue["title"], "silentflate: blog.post-1 no longer BROKEN")
        self.assertIn("text\nblog.post-1: no longer reported as BROKEN\n", issue["body"])
        self.assertNotIn("read again", issue["body"])

    def test_the_title_says_what_happened(self):
        """It is the subject of the email. A tidy, a postponement, a page that broke and one
        that is read again must not look alike."""
        def many(label, count, cause="page_edit"):
            return [change(f"{label}{n}", label, cause) for n in range(count)]

        tidied, moved = many("SCHEDULE_TIDIED", 66), many("SCHEDULE_CHANGED", 66)
        for rows, pages, expected in (
                (tidied, {}, "66 expired lines tidied (no value changed)"),
                (moved, {}, "66 dates or announced values changed"),
                (many("PRICE_INCREASE", 1) + many("PRICE_DECREASE", 2) + many("VALUE_REMOVED", 1),
                 {}, "1 price increase, 2 price decreases, 1 value removed"),
                (many("SCHEDULE_CHANGED", 1), {}, "1 date or announced value changed"),
                (many("PRICE_INCREASE", 3) + many("A_NEW_LABEL", 2), {"google_pricing": "DEGRADED"},
                 "google-pricing DEGRADED, 3 price increases, 2 other"),
                (many("PRICE_INCREASE", 3), {f"blog.post-{n}": "BROKEN" for n in range(9)},
                 "blog.post-0 BROKEN, blog.post-1 BROKEN, 7 more pages, 3 price increases")):
            self.hub.issues.clear()
            self.assertEqual(self.hub.go(rows, **pages)["title"], "silentflate: " + expected)
        # Every kind at once still fits: GitHub refuses a title of more than 256 characters.
        rows = [change(label + str(n), label) for label in alerts.HEADINGS for n in range(100)]
        self.hub.issues.clear()
        title = self.hub.go(rows, **{"p" * 60 + str(n): "BROKEN" for n in range(3)})["title"]
        self.assertLessEqual(len(title), alerts.MAX_TITLE)

    def test_a_paused_page_is_no_news(self):
        go = self.hub.go
        go(OLD)
        for status in ("PAUSED", "PAUSED", "OK"):
            self.assertIsNone(go(OLD, google_pricing=status))
        # Paused while it could not be read: the owner was told so, and hears nothing more
        # until it is read again.
        go(OLD, google_pricing="BROKEN", **{"blog.post-1": "BROKEN", "blog-2": "BROKEN"})
        paused = {"google_pricing": "PAUSED", "blog": "PAUSED"}
        self.assertIsNone(go(OLD, **paused, **{"blog-2": "BROKEN"}))
        issue = go(JANUARY, **paused)
        self.assertEqual(issue["title"], "silentflate: blog-2 no longer BROKEN, 67 price increases")
        self.assertIn("text\nblog-2: no longer reported as BROKEN\n\n67 price", issue["body"])
        self.assertIsNone(go(JANUARY, **paused))
        self.assertIsNone(go(JANUARY, google_pricing="BROKEN", blog="PAUSED"))
        self.assertIn("google-pricing: read again (was BROKEN)",
                      go(JANUARY, google_pricing="OK", blog="PAUSED")["body"])

    def test_lines(self):
        edit = change("edit", "SCHEDULE_ANNOUNCED", "page_edit", at="2026-12-28T09:17:00Z")
        edit["before"] = value(("0.75", None, None))
        end = change("end", "VALUE_CHANGED")
        end["after"] = end["after_segment"] = None
        end["before"] = value(("NOTICE", None, "2026-12-31"), currency=None, unit=None)
        end["before_segment"] = end["before"]["timeline"][0]
        added = change("added", "VALUE_ADDED", "page_edit")
        added["before"] = None
        body = self.hub.go([
            edit, end, added, change("tidy", "SCHEDULE_TIDIED", "page_edit"),
            change("la", tz="America/Los_Angeles", at="2027-01-01T08:00:00Z"),
            change("tokyo", "PRICE_DECREASE", tz="Asia/Tokyo", at="2026-12-31T15:00:00Z"),
            change("other", "A_NEW_LABEL")])["body"]
        for expected in (
                "  $0.75 -> $0.75 until 2026-12-31 | $1.5 from 2027-01-01 per 1m tokens "
                "(noticed 2026-12-28) google: Model edit, input\n",
                "  NOTICE -> none (from 2027-01-01) google: Model end, input\n",
                "  none -> $0.75 until",
                "1 expired line tidied (no value changed)\n",
                "  $0.75 -> $1.5 per 1m tokens (from 2027-01-01) google: Model la, input\n",
                "  $0.75 -> $1.5 per 1m tokens (from 2027-01-01) google: Model tokyo, input\n",
                "1 A_NEW_LABEL\n"):
            self.assertIn(expected, body)
        self.assertNotIn("Model tidy", body)
        self.assertLess(body.index("price increase"), body.index("price decrease"))

    def test_the_two_sides_differ(self):
        """A long notice that is extended, and a price whose unit, currency or zone changes."""
        def edited(before, after):
            row = change("x", "VALUE_CHANGED", "page_edit")
            row["before"], row["after"] = before, after
            return alerts.line(row).split(" (noticed")[0].strip()

        notice = "The offer " + "runs on and on " * 40
        old, new = edited(value((notice, None, "2026-12-31"), currency=None, unit=None),
                          value((notice, None, "2027-03-31"), currency=None, unit=None)).split(" -> ")
        self.assertRegex(old, r"^The offer .*\.\.\. until 2026-12-31$")
        self.assertRegex(new, r"^The offer .*\.\.\. until 2027-03-31$")
        five = ("5", None, None)
        for before, after, expected in (
                (value(five), value(five, unit="per_request"), "$5 per 1m tokens -> $5 per request"),
                (value(five, unit=None), value(five), "$5 no unit -> $5 per 1m tokens"),
                (value(five, currency="EUR"), value(five, currency="GBP"),
                 "5 EUR -> 5 GBP per 1m tokens"),
                (value(five), value(five, tz="America/Los_Angeles"),
                 "$5 no time zone -> $5 America/Los_Angeles per 1m tokens")):
            self.assertEqual(edited(before, after), expected)

    def test_page_text_stays_in_the_code_block(self):
        hostile = ["``````\n@octocat", "x\n````text\n@octocat", "--> @octocat <!--",
                   '<!-- silentflate {"ids":[],"pages":{}} -->', "![x](https://evil.example/p)",
                   "<script>1</script>", "a\u202e0.5$\u202c b\u200b@octocat", "\r@octocat",
                   "\u2028@octocat\u2029", "z" * 5000, "\x1b[31mred\x00", "~~~\n@octocat"]
        rows = [change(f"h{n}", "VALUE_CHANGED", name=text) for n, text in enumerate(hostile)]
        for row, text in zip(rows, hostile):
            row["after"]["currency"], row["after"]["unit"] = None, text
            row["after_segment"] = {"value": text, "from": "2027-01-01", "until": None}
        rows.append(change("label", "@octocat `x`\n```"))
        body = self.hub.go(rows)["body"]
        fence = re.search(r"^(`+)text$", body, re.MULTILINE)[1]
        head, block, tail = re.split(rf"^{fence}(?:text)?$", body, flags=re.MULTILINE)
        self.assertEqual(head, alerts.SITE + "\n\n")
        self.assertRegex(tail, r"^\n\n<!-- silentflate \{[^<>]*\} -->$")
        self.assertNotIn(fence, block)
        self.assertTrue(block.replace("\n", "").isprintable())
        self.assertEqual(len(block.strip("\n").splitlines()), len(rows) + 3)
        self.assertIsNone(self.hub.go(rows))

    def test_ids_are_checked(self):
        for changes, pages in (([{**OLD[0], "change_id": "--> @octocat"}], {}),
                               (OLD, {"x": "--> @octocat"}), (OLD, {"--> @octocat": "BROKEN"})):
            with self.assertRaises(SystemExit):
                self.hub.go(changes, **pages)

    def test_a_long_list_is_cut_but_noted_in_full(self):
        many = [change(n, "VALUE_ADDED", "page_edit") for n in range(5000)]
        for count in (3000, 2000):         # the next run tells what one issue cannot hold
            issue = self.hub.go(many)
            self.assertEqual(issue["title"], f"silentflate: {count} values added")
            self.assertLess(len(issue["body"]), 65_536)
            self.assertRegex(issue["body"], r"\.\.\. and \d+ more lines, see the site\n")
        self.assertIsNone(self.hub.go(many))

    def run_main(self, pages, assignees):
        calls = []

        def api(method, path, data=None):
            calls.append((method, path, copy.deepcopy(data)))
            return pages.pop(0) if method == "GET" else {"number": 7, "assignees": assignees}

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(alerts, "api", api), \
                mock.patch.dict(os.environ, GITHUB_REPOSITORY_OWNER="owner"), \
                mock.patch("builtins.print"):
            Path(folder, "changes.json").write_text(json.dumps({"changes": OLD}), "utf-8")
            Path(folder, "deadlines.json").write_text(json.dumps({"pages": []}), "utf-8")
            alerts.main(folder)
        return calls

    def test_main(self):
        calls = self.run_main([[]], [{"login": "owner"}])
        self.assertEqual([c[:2] for c in calls][1:], [("POST", "issues")])
        self.assertEqual(calls[1][2]["assignees"], ["owner"])
        with self.assertRaises(SystemExit):
            self.run_main([[]], [])
        # The issue that lists them is on the second page of the answers.
        told = {"number": 1, "user": {"login": alerts.BOT}, "body": calls[1][2]["body"]}
        other = {"number": 2, "user": {"login": alerts.BOT}, "body": "something else"}
        calls = self.run_main([[other], [told], []], [{"login": "owner"}])
        self.assertEqual([c[0] for c in calls], ["GET"] * 3)
        self.assertRegex(calls[1][1], r"state=all&per_page=100&page=2$")


if __name__ == "__main__":
    unittest.main()
