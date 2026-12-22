"""Opens one issue with what no earlier issue lists: new changes, and pages that can no
longer be read or can be read again. Run by workflows/alerts.yml. Standard library only.

What was handled is noted in the issues themselves: the body of each ends with a hidden
marker that holds the ids of its changes and the pages that were unread. Opening the issue is
noting it, so a run that fails, is repeated or never starts loses nothing.

A page that a person has paused (PAUSED) is no news. It keeps the status it was last told with."""

import json
import os
import re
import sys
import unicodedata
import urllib.request
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

SITE = "https://silentflate.pages.dev"
BOT = "github-actions[bot]"
# Only at the very end of the body, where no text of a vendor's page can stand.
MARKER = re.compile(r"<!-- silentflate (\{[^<>]*\}) -->\s*\Z")
MAX_BODY = 60_000     # GitHub allows 65,536 characters
MAX_TITLE = 250       # and 256 in a title
MAX_CHANGES = 3000    # in one issue, since its marker names each; the next run tells the rest
MAX_TEXT = 400        # of one value; the longest notice in December 2026 has 332
# In this order. A label that is not listed comes last, under its own name.
HEADINGS = {
    "PRICE_INCREASE": "price increases",
    "PRICE_DECREASE": "price decreases",
    "LIMIT_CHANGE": "limit changes",
    "SCHEDULE_ANNOUNCED": "changes announced",
    "SCHEDULE_CHANGED": "dates or announced values changed",
    "SCHEDULE_WITHDRAWN": "announcements withdrawn",
    "VALUE_CHANGED": "values changed",
    "VALUE_ADDED": "values added",
    "VALUE_REMOVED": "values removed",
    "SCHEDULE_TIDIED": "expired lines tidied (no value changed)",
}


def clean(text, limit=MAX_TEXT):
    """One line of at most `limit` characters. Control, format and unassigned characters
    become "?", so that nothing can end the code block or turn the text around."""
    text = " ".join("".join(
        "?" if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
        and c not in "\n\t" else c for c in str(text)).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def side(change, name):
    """The value before or after: the one that applied for a boundary, else all its dates.
    Each value is shortened by itself, so that a long notice keeps its dates."""
    value, segment = change[name], change[name + "_segment"]
    if not value or (change["cause"] == "schedule" and not segment):
        return "none"
    code = value["currency"]

    def shown(s):
        return ("$" if code == "USD" else "") + clean(s["value"]) + (
            f" {clean(code)}" if code and code != "USD" else "")

    text = shown(segment) if change["cause"] == "schedule" else " | ".join(
        shown(s) + (f" until {clean(s['until'])}" if s["until"] else "")
        + (f" from {clean(s['from'])}" if s["from"] else "") for s in value["timeline"])
    # The unit or time zone, when the sides differ in it: "$5 -> $5" would not say what changed.
    other = change["after" if name == "before" else "before"]
    if other and other["unit"] != value["unit"]:
        text += " " + clean((value["unit"] or "no unit").replace("_", " "))
    if other and other["tz"] != value["tz"]:
        text += " " + clean(value["tz"] or "no time zone")
    return text


def when(change):
    """The day a scheduled change applies from, as the vendor states it, or the day (UTC) an
    edit was noticed."""
    if change["cause"] != "schedule":
        return "noticed " + change["detected_at"][:10]
    old, new = change["before_segment"], change["after_segment"]
    if new:
        return "from " + new["from"]
    return f"from {date.fromisoformat(old['until']) + timedelta(days=1)}"


def line(change):
    """The values and the date first: on a phone a long name pushes them off the screen."""
    units = {value["unit"] for value in (change["before"], change["after"]) if value}
    unit = units.pop() if len(units) == 1 else None      # else each side has its own
    return (f"  {side(change, 'before')} -> {side(change, 'after')}"
            f"{' ' + clean(unit.replace('_', ' ')) if unit else ''} ({when(change)}) "
            f"{clean(change['vendor'])}: {clean(change['value_label'] or change['key'])}")


def counted(label, count):
    text = f"{count} {HEADINGS.get(label) or clean(label)}"
    return text if count != 1 else re.sub(
        r"\b(increase|decrease|change|date|announcement|value|line)s\b", r"\1", text)


def handled(issues):
    """(ids listed so far, {page: status} after the newest issue). Anyone can open an issue
    in a public repository, so only this workflow's own count."""
    ids, pages, newest = set(), {}, 0
    for issue in issues:
        found = MARKER.search(issue["body"] or "") if issue["user"]["login"] == BOT else None
        if found:
            marker = json.loads(found[1])
            ids.update(marker["ids"])
            if issue["number"] > newest:
                newest, pages = issue["number"], marker["pages"]
    return ids, pages


def compose(changes, deadlines, issues):
    """{"title", "body"} of the issue to open, or None when nothing is new."""
    listed, before = handled(issues)
    new = [c for c in changes["changes"] if c["change_id"][:12] not in listed][:MAX_CHANGES]
    status = {p["page_id"]: p["status"] for p in deadlines["pages"]}
    # The posts of a paused feed ("<feed>.<post>") are not listed themselves.
    paused = {page: was for page, was in before.items()
              if status.get(page, status.get(page.split(".")[0])) == "PAUSED"}
    pages = {page: s for page, s in status.items() if s not in ("OK", "PAUSED")} | paused
    # The marker never holds free text.
    if not all(re.fullmatch(r"[a-z0-9._-]+", page) and re.fullmatch(r"[A-Z]+", now)
               for page, now in pages.items()) \
            or not all(re.fullmatch(r"[0-9a-f]{32}", c["change_id"]) for c in new):
        raise SystemExit("unexpected id in the data")
    if not new and pages == before:
        return None

    counts = Counter(c["label"] for c in new)
    rows = [f"{page}: {now}, its items may be out of date"
            + ("" if before.get(page) == now else " (new)")
            for page, now in sorted(pages.items()) if page not in paused]
    # A post that is no longer listed was read again, or it left its blog's list.
    gone = [(page, was, status.get(page) == "OK")
            for page, was in sorted(before.items()) if page not in pages]
    rows += [f"{page}: read again (was {was})" if read else f"{page}: no longer reported as {was}"
             for page, was, read in gone]
    for label in [*HEADINGS, *sorted(counts.keys() - HEADINGS.keys())]:
        if not counts[label]:
            continue
        rows += ["", counted(label, counts[label])]
        if label != "SCHEDULE_TIDIED":
            rows += map(line, sorted((c for c in new if c["label"] == label), key=lambda c: (
                c["effective_at"], c["vendor"], c["value_label"], c["key"])))

    marker = "<!-- silentflate " + json.dumps(
        {"ids": sorted(c["change_id"][:12] for c in new), "pages": pages},
        separators=(",", ":")) + " -->"
    room, kept = MAX_BODY - len(marker), []
    for number, row in enumerate(rows):
        room -= len(row) + 1
        if room < 0:
            kept.append(f"... and {len(rows) - number} more lines, see the site")
            break
        kept.append(row)
    block = "\n".join(kept).strip("\n")
    # Text of a vendor's page stands only in this code block, where GitHub makes no links or
    # mentions; the fence is longer than any run of backticks in it.
    fence = "`" * max(3, 1 + max(map(len, re.findall("`+", block)), default=0))
    # The title is the subject of the email, so it says what happened. It holds counts, page
    # ids and statuses only, no text of a vendor's page.
    facts = [f"{page} {now}" for page, now in sorted(pages.items()) if before.get(page) != now]
    facts += [f"{page} read again" if read else f"{page} no longer {was}"
              for page, was, read in gone]
    if len(facts) > 3:
        facts[2:] = [f"{len(facts) - 2} more pages"]
    facts += [counted(label, counts[label]) for label in HEADINGS if counts[label]]
    other = sum(count for label, count in counts.items() if label not in HEADINGS)
    facts += [f"{other} other"] if other else []
    title = clean("silentflate: " + ", ".join(facts), MAX_TITLE)
    return {"title": title, "body": f"{SITE}\n\n{fence}text\n{block}\n{fence}\n\n{marker}"}


def api(method, path, data=None):
    request = urllib.request.Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        method=method, data=json.dumps(data).encode() if data else None,
        headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                 "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.load(reply)


def main(folder):
    changes, deadlines = (json.loads((Path(folder) / name).read_text("utf-8"))
                          for name in ("changes.json", "deadlines.json"))
    issues, page = [], 1
    while batch := api("GET", "issues?creator=github-actions%5Bbot%5D&state=all&per_page=100"
                              f"&page={page}"):
        issues += batch
        page += 1
    issue = compose(changes, deadlines, issues)
    if not issue:
        print("nothing new")
        return
    # GitHub notifies the assignee; nobody has to watch the repository.
    made = api("POST", "issues", {**issue, "assignees": [os.environ["GITHUB_REPOSITORY_OWNER"]]})
    print(f"issue {made['number']} opened")
    if not made["assignees"]:
        raise SystemExit("nobody could be assigned, so nobody is notified")


if __name__ == "__main__":
    main(sys.argv[1])
