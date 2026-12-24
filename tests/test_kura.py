"""Kura's tests: search syntax, the index, the sanitizer, and the API + reader over HTTP against a fixture vault.

Run with `python3 -m unittest discover -s tests` (needs markdown and pyyaml), or in the image:
  docker build -t kura-test app && docker run --rm --user 1000:1000 -v "$PWD":/k -w /k --entrypoint python3 kura-test -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
REPO = os.path.join(TMP, "vault")
NOTES = {
    "Projects/Lantern.md": "---\ntitle: Lantern\ndate: 2026-01-01\ntags: [type/project, area/tools, topic/hobby]\n"
                           "project: lantern\nboard: wip\npublish: true\nsummary: A tiny example project\n---\n"
                           "# Lantern\n\nLinks to [[Paper lanterns]] and [[MOC/Crafts|crafts]].\n\n"
                           "<script>alert(1)</script><iframe src=\"https://evil\"></iframe>\n"
                           "<a href=\"javascript:alert(2)\" onclick=\"x()\">bad</a> ![[pic.png]]\n\n"
                           "Docs: [Lantern docs](https://example.com/lantern) and <https://example.org/auto>, bare "
                           "https://example.net/bare. Again [the same](https://example.com/lantern), raw "
                           "<a href=\"https://example.com/raw\">raw <b>html</b></a>, ours [n](https://kura.test/n/X), "
                           "[card](https://konbini.test/p/lantern), [mail](mailto:a@b.c) and `https://code.example/inline`.\n\n"
                           "```\nhttps://code.example/fence [x](https://code.example/fenced-link)\n```\n",
    "Notes/Paper lanterns.md": "---\ntitle: Paper lanterns\ndate: 2026-01-15\ntags: [topic/hobby/paper]\n---\n"
                               "Café maps (地図) show collapsible paper lanterns on a bamboo frame. See [Wikipedia](https://en.wikipedia.org/wiki/Cat). Also [a gemlog](gemini://gem.example/lanterns) and gopher://goph.example/1/lanterns.\n",
    "MOC/Crafts.md": "---\ntags: [type/moc]\n---\nA map: [[Lantern]], [[Paper lanterns]].\n",
    "Notes/Tea brewing.md": "---\ntags: [topic/tea]\noffline: true\n---\nA teapot warms the cup first.\n",
    "Templates/Project.md": "---\ntitle: {{title}}\n---\nbamboo template [t](https://template.example/x)\n",
}
WORK = {                        # a work vault in the same repo (personal is the default vault)
    "Runbooks/Zebrafish deploy.md": "---\ntitle: Zebrafish deploy\ntags: [topic/client]\npublish: true\nproject: zf\n"
                                    "offline: true\ntype: project\n---\nZebrafish runbook. See [[Lantern]] and "
                                    "[[Paper lanterns]]. [Work link](https://work.example.com/secret) https://work.example.com/bare\n\n![[wpic.png]]\n",
    "Lantern.md": "---\ntags: 2025\n---\nThe work lantern: a different note with the same name.\n",   # a scalar tags:
}
TEAM = {                        # a shared vault in the same repo (SharedVaultTest adds it to its own Kura state)
    "Guides/Onboarding.md": "---\ntitle: Onboarding\ntags: [topic/team]\npublish: true\nproject: onboard\n"
                            "offline: true\ntype: project\n---\nOkapi onboarding. See [[Lantern]]. "
                            "[Team wiki](https://team.example.com/wiki) https://team.example.com/bare\n\n![[tpic.png]]\n",
    "Lantern.md": "---\ntags: [topic/team]\n---\nThe team lantern.\n",
    "Archive/Old.md": "---\ntags: [topic/team]\noffline: true\n---\nAn okapi from long ago.\n",
}


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def make_vault():
    for sub, notes in (("personal", NOTES), ("work", WORK), ("team", TEAM)):
        for rel, text in notes.items():
            path = os.path.join(REPO, sub, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
    for rel in ("personal/pic.png", "work/wpic.png", "team/tpic.png"):
        with open(os.path.join(REPO, rel), "wb") as f:
            f.write(b"\x89PNG")
    for rel in ("personal/evil.svg", "work/wevil.svg"):         # a vault's SVG can carry script
        with open(os.path.join(REPO, rel), "w") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"><script>fetch("/api/vaults")</script></svg>')
    sh("git", "init", "-q", "-b", "main", cwd=REPO)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=REPO)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=REPO)


make_vault()
os.environ.update(KURA_REPO_DIR=REPO, KURA_REPO_URL="", KURA_USERS="owner@test", KURA_PORT="0", KURA_BIND="127.0.0.1",
                  KURA_PUBLIC_URL="https://kura.test", KURA_KONBINI_URL="https://konbini.test", KURA_POLL="3600",
                  KURA_VAULTS="personal=%s#personal, work:Work Notes=%s#work" % (REPO, REPO))
sys.path.insert(0, os.path.join(HERE, "..", "app"))

import kura        # noqa: E402
import search      # noqa: E402
import sites       # noqa: E402
import api         # noqa: E402
import pages       # noqa: E402
from vaultkit import palettes  # noqa: E402
from vaultkit import nogonauth  # noqa: E402
from vaultkit import websafe  # noqa: E402
from vaultkit import identity  # noqa: E402

kura.state.sync()
SERVER = kura.ThreadingHTTPServer(("127.0.0.1", 0), kura.Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % SERVER.server_address[1]


def new_index(test):
    """A search.Index closed when `test` (a TestCase, or the class in setUpClass) is done: one left to the garbage
    collector warns on stderr whenever that runs, also in the middle of a test that reads stderr."""
    return closed_after(test, search.Index())


def closed_after(test, it):
    """`it`, an Index or a Push: its database is closed when `test` is done."""
    (test.addClassCleanup if isinstance(test, type) else test.addCleanup)(it.db.close)
    return it


def source(*path):
    """The text of a file in app/."""
    with open(os.path.join(HERE, "..", "app", *path)) as f:
        return f.read()


def get(path, user="owner@test"):
    req = urllib.request.Request(BASE + path, headers={"Tailscale-User-Login": user} if user else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def fetch(path, cookie="", headers=None):
    """(status, headers, body) with the owner's login and an optional Cookie header (and any other `headers`)."""
    h = {"Tailscale-User-Login": "owner@test"}
    if cookie:
        h["Cookie"] = cookie
    h.update(headers or {})
    req = urllib.request.Request(BASE + path, headers=h)
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def getj(path):
    status, body = get(path)
    return status, json.loads(body)


class ParseTest(unittest.TestCase):
    def test_parse(self):
        pos, neg, tags, folders, vaults = search.parse('bamboo "paper lanterns" -teapot shio* title:lan* tag:topic folder:Notes/')
        self.assertEqual(pos, ['"bamboo"', '"paper lanterns"', '"shio"*', 'title : "lan"*'])
        self.assertEqual(neg, ['"teapot"'])
        self.assertEqual((tags, folders), (["topic"], ["Notes"]))

    def test_an_obsidian_comment_is_not_searchable_text(self):
        text = "---\ntitle: T\n---\nTea %%a private aside%% here.\n\n%%\nmany\nlines\n%%\n```\n%% in code %%\n```\n"
        words = search.plain(text)
        for hidden in ("aside", "many", "lines"):
            self.assertNotIn(hidden, words)
        for shown in ("Tea", "here.", "%% in code %%"):
            self.assertIn(shown, words)

    def test_the_searchable_text_of_a_note(self):
        for text, words in (("[[Projects/Lantern]] and [[Lantern#Oil|the lamp]]", "Lantern and the lamp"),
                            ("a ![[Photo.png|300]] b", "a b"), ("![A kettle](a/kettle.png) [tea](https://x.test/a_(b) \"T\")", "A kettle tea \"T\")"),
                            ("[![alt](i.png)](https://x.test)", "alt"), ("a <!-- hidden\n<!-- too --> b <b>c</b>", "a b c"),
                            ("1 < 2 <br> 3", "1 < 2 3"), ("# Head\n> quote\n- [ ] do\n  - [x] done\n12. twelve\n* star", "Head\nquote\ndo\ndone\ntwelve\nstar"),
                            ("`[[ -f x ]]`", "[[ -f x ]]"), ("<!-- not closed", "<!-- not closed"), ("**b** ~~s~~", "b s")):
            self.assertEqual(search.plain(text), words, text)

    def test_the_searchable_text_takes_time_in_proportion(self):
        """200 KB of the start of something, never finished: a tenth of that took 20 seconds. The limit leaves room for a
        busy machine."""
        for unit in ("[[", "![[", "![", "[", "[](", "![](", "<", "<!--", "<!-- %%", " ", "\n", " \n", "- ", "1", "`", "%%\n"):
            for end in ("", "x"):
                started = time.process_time()
                search.plain(unit * (200_000 // len(unit)) + end)
                self.assertLess(time.process_time() - started, 5, (unit, end))

    def test_quotes_cannot_break_out(self):
        self.assertEqual(search.fts_term('a"b'), '"a""b"')
        self.assertIsNone(search.fts_term('""'))


class SearchApiTest(unittest.TestCase):
    def test_fulltext_and_diacritics(self):
        for q in ("cafe", "caf%C3%A9", "%E5%9C%B0%E5%9B%B3"):         # cafe folds to café; the CJK term (地図) is found as is
            status, d = getj("/api/search?q=" + q)
            self.assertEqual(status, 200, q)
            self.assertEqual([r["path"] for r in d["results"]], ["Notes/Paper lanterns.md"], q)
            self.assertEqual(d["total"], 1, q)

    def test_snippet_marks_and_escapes(self):
        _, d = getj("/api/search?q=bamboo")
        r = d["results"][0]
        self.assertIn("<mark>bamboo</mark>", r["snippet"])
        self.assertEqual(r["snippet"].replace("<mark>", "").replace("</mark>", "").count("<"), 0)
        self.assertEqual(r["url"], "https://kura.test/n/Notes/Paper%20lanterns")
        self.assertIsInstance(r["changed"], int)
        self.assertNotEqual(r["changed"] % 86400, 0)               # the commit's exact time, not midnight
        self.assertEqual(r["created"], 1768435200)             # 2026-01-15 UTC

    def test_templates_never_found(self):
        _, d = getj("/api/search?q=template")
        self.assertEqual(d["total"], 0)

    def test_title_weight_and_prefix(self):
        _, d = getj("/api/search?q=crafts")                     # MOC/Crafts's title beats Lantern's body
        self.assertEqual([r["path"] for r in d["results"]], ["MOC/Crafts.md", "Projects/Lantern.md"])
        _, d = getj("/api/search?q=lantern*")                   # prefix: lantern, lanterns
        self.assertEqual(d["total"], 3)
        _, d = getj("/api/search?q=title:brew*")
        self.assertEqual([r["title"] for r in d["results"]], ["Tea brewing"])

    def test_filters_and_negation(self):
        _, d = getj("/api/search?q=&tag=topic/hobby")             # nested tags count
        self.assertEqual({r["path"] for r in d["results"]}, {"Projects/Lantern.md", "Notes/Paper lanterns.md"})
        _, d = getj("/api/search?q=lanterns+-bamboo")
        self.assertNotIn("Notes/Paper lanterns.md", [r["path"] for r in d["results"]])
        _, d = getj("/api/search?q=folder:Notes+-teapot")
        self.assertEqual([r["path"] for r in d["results"]], ["Notes/Paper lanterns.md"])
        _, d = getj("/api/search?q=")
        self.assertEqual((d["total"], d["results"]), (0, []))

    def test_card_url(self):
        _, d = getj("/api/search?q=lantern*&sort=changed")
        by = {r["path"]: r for r in d["results"]}
        self.assertEqual(by["Projects/Lantern.md"]["card_url"], "https://konbini.test/p/lantern")
        self.assertIsNone(by["Notes/Paper lanterns.md"]["card_url"])

    def test_card_from_new_status_field(self):
        from vaultkit import Note
        self.assertEqual(api.card_slug(Note("Projects/X.md", {"status": "wip", "project": "x"}, "")), "x")
        self.assertEqual(api.card_slug(Note("Notes/Y.md", {"status": "draft"}, "")), "")

    def test_bad_sort(self):
        self.assertEqual(get("/api/search?q=x&sort=nope")[0], 400)


class IndexTablesTest(unittest.TestCase):
    """search.Index keeps one FTS table for every set of vaults somebody may read."""

    class Note:
        planted, tags = "2026-01-01", ()

        def __init__(self, rel, text):
            self.rel, self.title, self.text = rel, rel[:-3], text

    class Vault:
        tended = {}

    def setUp(self):
        self.ix = new_index(self)
        for name in "abcd":
            self.put(name, "tea in %s" % name)

    def put(self, name, text):
        self.ix.rebuild(name, self.Vault(), [self.Note("N.md", text)])

    def found(self, q, vaults, readable=None):
        return sorted(v for v, _, _ in self.ix.search(q, vaults=vaults, readable=readable)[1])

    def rows(self, table):
        return sorted(r[0] for r in self.ix.db.execute("SELECT vault FROM " + table))

    def test_a_table_holds_the_readable_vaults_and_no_other(self):
        self.assertEqual(self.found("tea", "abcd"), list("abcd"))
        self.assertEqual(self.ix.tables, {})                                 # who reads everything uses the one there is
        self.assertEqual(self.found("tea", "a", "ab"), ["a"])
        self.assertEqual(self.found("tea", "b", "ab"), ["b"])                # the same readers, the same table
        self.assertEqual([self.rows(t) for t in self.ix.tables.values()], [["a", "b"]])
        self.assertEqual(self.found("tea", "ac", "ab"), ["a"])               # never more than the readable ones
        self.assertEqual(self.found("-coffee", "ac", "ab"), ["a"])           # nor without a word to rank
        self.assertEqual(self.found("tea", "c", ()), [])
        self.assertEqual(self.found("tea", "c"), ["c"])                      # not said: the vaults searched

    def test_a_vault_indexed_again_or_later_is_in_every_table_that_has_it(self):
        self.found("tea", "a", "abe")
        self.found("tea", "c", "c")
        self.put("b", "coffee")
        self.put("e", "coffee")
        self.assertEqual(self.found("coffee", "abe", "abe"), ["b", "e"])
        self.assertEqual(self.found("tea", "abe", "abe"), ["a"])
        self.assertEqual([self.rows(t) for t in self.ix.tables.values()], [["c"], ["a", "b", "e"]])

    def test_equal_hits_keep_their_order(self):
        for name in "ba":                                                    # b's row comes first
            self.put(name, "coffee")
        self.assertEqual([v for v, _, _ in self.ix.search("coffee", vaults="ab")[1]], ["a", "b"])

    def test_the_tables_are_bounded(self):
        with mock.patch.object(search, "MAX_TABLES", 2):
            for readable in ("a", "b", "a", "c", "d", "a"):
                self.assertEqual(self.found("tea", readable, readable), [readable])
        self.assertEqual([sorted(k) for k in self.ix.tables], [["d"], ["a"]])
        made = [r[0] for r in self.ix.db.execute("SELECT name FROM sqlite_master WHERE sql LIKE 'CREATE VIRTUAL%'")]
        self.assertEqual(sorted(made), sorted(["fts"] + list(self.ix.tables.values())))


class NoteApiTest(unittest.TestCase):
    def test_note_is_sanitized_and_absolute(self):
        status, d = getj("/api/note?path=Projects/Lantern.md")
        self.assertEqual(status, 200)
        h = d["html"]
        for bad in ("<script", "<iframe", "javascript:", "onclick", "alert(1)"):
            self.assertNotIn(bad, h)
        self.assertIn('href="https://kura.test/n/Notes/Paper%20lanterns"', h)
        self.assertIn('src="https://kura.test/a/pic.png"', h)
        self.assertIn("project: lantern", d["markdown"])
        self.assertEqual([x["path"] for x in d["backlinks"]], ["MOC/Crafts.md"])
        self.assertEqual({x["path"] for x in d["outlinks"]}, {"MOC/Crafts.md", "Notes/Paper lanterns.md"})

    def test_batch_lookup(self):
        _, d = getj("/api/notes?paths=MOC/Crafts.md,Nope.md&urls=https://kura.test/n/Projects/Lantern")
        self.assertEqual([n["path"] for n in d["notes"]], ["MOC/Crafts.md", "Projects/Lantern.md"])
        self.assertEqual(d["missing"], ["Nope.md"])

    def test_a_banner_is_a_row_of_its_own_over_the_columns(self):
        """0.21.2: kura.js puts the install hint and the offline line first in <main>, which is a grid of columns from 761px. As
        one more cell it took the folders' column and pushed the results below the screen, on a phone on its side (the
        hint) and on any wide window (the offline line)."""
        css = source("static", "kura.css")
        self.assertIn(".kgrid > .banner { grid-column: 1 / -1; }", css)
        wide = css.split("@media (min-width: 1100px) {", 1)[1].split("\n}", 1)[0]     # fixed height: the columns get what is left
        self.assertIn(".kgrid:has(> .banner) { grid-template-rows: auto minmax(0, 1fr); }", wide)

    def test_the_preview_names_its_tab(self):
        """0.21.3: kura.js gives the tab the note's own title, the one its page has."""
        for path in ("Projects/Lantern", "MOC/Crafts"):
            title = re.search(r"<title>(.*?)</title>", get("/n/" + path)[1])[1]
            self.assertIn('<div class="kphead" data-title="%s">' % title, get("/preview/" + path)[1])
        title = re.search(r"<title>(.*?)</title>", get("/v/work/n/Lantern")[1])[1]
        self.assertEqual(title, "Lantern · Work Notes - Kura")
        self.assertIn('data-title="%s"' % title, get("/v/work/preview/Lantern")[1])

    def test_a_date_in_a_table_is_kept_whole(self):
        """0.21.3: in a .kdate, which kura.css doesn't wrap; only in a table, never inside a tag, and not in the API's HTML."""
        def span(d):
            return '<span class="kdate">%s</span>' % d
        for body, want in (
                ("<p>2026-11-27</p>", "<p>2026-11-27</p>"),
                ("<table><tr><td>2026-11-27 and 2026-11-28</td></tr></table><p>2026-11-29</p>",
                 "<table><tr><td>%s and %s</td></tr></table><p>2026-11-29</p>" % (span("2026-11-27"), span("2026-11-28"))),
                ('<table><tr><td><a href="/n/Logs/2026-11-24" title="2026-11-24">2026-11-24</a></td></tr></table>',
                 '<table><tr><td><a href="/n/Logs/2026-11-24" title="2026-11-24">%s</a></td></tr></table>' % span("2026-11-24")),
                ("<table><tr><td>12026-11-27, 2026-11-271, 2026-1-2</td></tr></table>",
                 "<table><tr><td>12026-11-27, 2026-11-271, 2026-1-2</td></tr></table>")):
            self.assertEqual(pages.whole_dates(body), want)
        self.assertIn(".nbody .kdate { white-space: nowrap; }", source("static", "kura.css"))
        self.assertNotIn("whole_dates", source("api.py"))

    def test_tags_have_room_for_a_finger(self):
        css = source("static", "kura.css")
        touch = css.split("@media (max-width: 760px), (pointer: coarse) {", 1)[1].split("\n}", 1)[0]
        for rule in (".tagcloud { gap: 10px; }", ".tagcloud a.tag { padding: 5px 11px; }"):
            self.assertIn(rule, touch)
        self.assertIn(".tagcloud a.tag { font-size: var(--fs-s); padding: 2px 9px; }", css)      # a mouse keeps the dense ones

    def test_search_and_recent_are_result_cards_and_the_browser_stays_rows(self):
        # Shiori's result cards where a note is read on its own; dense rows in the three-column browser (Home, folders, tags)
        for path in ("/recent", "/search?q=tea", "/search?q=zebrafish&vaults=all"):
            _, body = get(path)
            self.assertIn('<ul class="cards">', body, path)
            self.assertNotIn('<ul class="kns rows">', body, path)
            self.assertRegex(body, r'<li class="card"><a class="kn[ "][^>]*href="/(?:v/work/)?n/[^"]+"><span class="title">', path)
            self.assertIn('class="snippet"', body, path)
        for path in ("/", "/f/Notes", "/t/topic", "/v/work/f/Runbooks"):
            body = fetch(path)[2]
            self.assertIn('<ul class="kns rows">', body, path)
            self.assertNotIn('class="card"', body, path)
        _, body = get("/recent")
        self.assertEqual(body.count('class="kn sel"'), 1)                     # the note in the preview pane
        _, _, body = fetch("/search?q=zebrafish&vaults=all")
        self.assertIn('<span class="meta"><span class="chip private">Work Notes</span>', body)   # the vault, as a state chip
        self.assertEqual(body.count('<li class="khd">'), 2)                  # Titles, Full Text: written in Title Case
        self.assertIn('<li class="khd">Full Text', body)
        css = source("static", "kura.css")
        self.assertNotIn("text-transform: uppercase", css)                    # headings are drawn as written (style guide, v0.27)

    def test_the_sidebar_is_rows_under_a_teal_heading(self):
        # vaultkit 0.27.2: the folder tree and the dense note columns are .rows (the shared hover fill), and the sidebar's
        # heading is .sidehead (teal in every app), not a .sechead
        for path in ("/", "/f/Notes", "/t/topic", "/recent", "/search?q=tea", "/v/work/"):
            body = get(path)[1] if not path.startswith("/v/") else fetch(path)[2]
            self.assertIn('<h3 class="sidehead">Folders</h3>', body, path)
            self.assertNotIn('<h3 class="sechead">Folders', body, path)
            self.assertIn('<ul class="kfolds rows">', body, path)
        css = source("static", "kura.css")
        self.assertNotIn(".kfold:hover", css)                                  # one hover for every selectable row
        self.assertNotIn(".kn:hover { background", css)

    def test_the_header_is_one_row_with_the_search_pill_after_the_top_bar(self):
        # vaultkit 0.30: from 1100px machiya.css puts the pill (the .searchrow, a sibling of .topbar) between the tabs and the
        # tools, so Kura's own tools (the vault chip) stay inside .topbar, before the Rooms button, and the sticky and
        # full-height columns take the header's height from --hdr-h, never from a number
        _, body = get("/")
        top, rest = body.split('<div class="tools">', 1)
        tools, after = rest.split("</div>", 1)
        self.assertEqual(top.count('<header class="top"><div class="topbar">'), 1)
        self.assertIn('<nav class="nav">', top)
        self.assertIn('class="vaults"', tools)                                 # the chip is in the tools slot
        self.assertIn('<div class="searchrow"><form class="search searchbar"', after)
        css = source("static", "kura.css")
        self.assertIn("var(--hdr-h", css)
        self.assertNotIn("100dvh - 61px", css)                                 # the old guesses at the header's height
        self.assertNotIn("top: 64px", css)

    def test_recent_tags_folders(self):
        _, d = getj("/api/recent?limit=2")
        self.assertEqual((d["total"], len(d["results"])), (4, 2))
        _, d = getj("/api/tags")
        self.assertIn({"tag": "topic/tea", "count": 1}, d["tags"])
        _, d = getj("/api/folders")
        self.assertIn({"folder": "Notes", "count": 2}, d["folders"])
        self.assertNotIn("Templates", [f["folder"] for f in d["folders"]])


class ReaderTest(unittest.TestCase):
    def test_owner_gate(self):
        self.assertEqual(get("/", user=None)[0], 403)
        self.assertEqual(get("/api/search?q=x", user="guest@test")[0], 403)
        status, body = get("/api/status", user=None)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["notes"], 4)

    def test_pages(self):
        for path in ("/", "/recent", "/t/", "/t/topic", "/f/Notes", "/n/Projects/Lantern", "/preview/MOC/Crafts",
                     "/search?q=bamboo", "/search", "/feed.xml", "/manifest.webmanifest", "/sw.js", "/offline",
                     "/static/kura.css", "/static/icons/kura.svg", "/a/pic.png"):
            self.assertEqual(get(path)[0], 200, path)
        self.assertEqual(get("/n/Templates/Project")[0], 404)
        status, body = get("/n/nope")
        self.assertEqual(status, 404)
        self.assertIn('<main class="msg">', body)                        # centred, with the way out
        self.assertIn('<a class="button primary" href="/search">Search</a>', body)
        self.assertIn("<title>Not Found - Kura</title>", body)

    def test_a_notes_html_never_runs_on_a_page(self):
        """Lantern carries <script>, an <iframe>, a javascript: link with onclick: the reader page and the preview pane
        show none of them (vaultkit renders clean HTML), and every page sends the CSP behind it."""
        for path in ("/n/Projects/Lantern", "/preview/Projects/Lantern", "/?p=Projects/Lantern"):
            status, headers, body = fetch(path)
            self.assertEqual(status, 200, path)
            article = body.split('class="nbody"', 1)[-1] if "nbody" in body else body
            for bad in ("<script>alert", "<iframe", "javascript:", "onclick"):
                self.assertNotIn(bad, article, (path, bad))
            self.assertIn("https://example.com/raw", article)               # the rest of the note is still there
            if path != "/preview/Projects/Lantern":
                self.assertIn("script-src 'self'", headers["Content-Security-Policy"], path)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Content-Security-Policy", fetch("/api/note?path=Projects/Lantern.md")[1])

    def test_note_page_links(self):
        _, body = get("/n/Projects/Lantern")
        self.assertIn('href="/n/Notes/Paper%20lanterns"', body)
        self.assertIn("View Card in Konbini", body)
        self.assertNotIn("Niwa</span>", body)                   # no NIWA_URL: no sister link

    def test_only_a_published_note_has_a_garden_chip(self):
        """Unpublished is the default, so it gets no chip; a published note says so (no NIWA_URL here: no link)."""
        self.assertIn('<span class="chip">Published</span>', get("/n/Projects/Lantern")[1])
        body = get("/n/Notes/Paper%20lanterns")[1]
        self.assertNotIn("Published", body)

    def test_starting_pages_say_starting(self):
        """Before a vault's first sync, the page and the footer say Kura is starting, not what it is doing inside;
        the JSON API keeps its own error for API clients."""
        for site, path, text in ((kura.state.default, "/n/Projects/Lantern", "Kura is starting. Try again in a minute."),
                                 (kura.state.by_name["work"], "/v/work/n/Lantern", "This vault is starting. Try again in a minute.")):
            site.ready = False
            try:
                status, body = get(path)
                self.assertEqual(status, 503, path)
                self.assertIn(text, body)
                self.assertNotIn("cloning", body)
                self.assertTrue(kura.footer_status(site)["text"].endswith("starting"))
            finally:
                site.ready = True
        kura.state.default.ready = False
        try:
            status, body = get("/api/search?q=x")
            self.assertEqual((status, json.loads(body)), (503, {"error": "Kura is still cloning the vault; try again shortly"}))
        finally:
            kura.state.default.ready = True

    def test_search_page(self):
        _, body = get("/search?q=bamboo")
        self.assertIn("Paper lanterns", body)

    def test_offline_banner_says_what_it_shows(self):
        """The banner says it's a saved copy and how old; no guesses about the reader's network."""
        with open(os.path.join(HERE, "..", "app", "static", "kura.js")) as f:
            js = f.read()
        self.assertIn('"<span><b>Offline.</b> Showing a saved copy" + (when ? " from " + when : "") + ".</span>"', js)
        self.assertNotIn("VPN", js)

    def test_loose_notes_heading_is_title_case(self):
        status, body = get("/v/work/f")                   # the work vault keeps a note at its root
        self.assertEqual(status, 200)
        self.assertIn("Loose Notes", body)
        self.assertNotIn("Loose notes", body)

    def test_folder_counts_match_what_they_list(self):
        """/f lists only the vault's loose notes, so its count is theirs, not the whole vault's; a folder's count takes in
        its sub-folders' notes, the same number as its row in the sidebar."""
        body = get("/v/work/f")[1]                       # the work vault: one loose note, one in Runbooks/
        listed = body.split('<section class="klist">', 1)[1].split("</section>", 1)[0]
        self.assertEqual(len(re.findall(r'<a class="kn[ "]', listed)), 1)
        self.assertIn('Loose Notes <span class="kcount">1</span>', body)
        body = get("/f/Notes")[1]
        self.assertIn('Notes <span class="kcount">2</span>', body)                 # Paper lanterns, Tea brewing

    def test_empty_search_page_lists_the_operators_only(self):
        body = get("/search")[1]
        for op in ('"a phrase"', "-word", "word*", "title:", "tag:", "folder:", "vault:"):
            self.assertIn("<code>%s</code>" % op, body)
        self.assertNotIn("work too", body)


class DiagramTest(unittest.TestCase):
    """Mermaid diagrams (v0.18): the page carries a diagram's source and kura.js draws it with the vendored library, under
    the same CSP; a diagram wider than the column takes the window's width, and a click or Enter opens it full size."""
    STATIC = os.path.join(HERE, "..", "app", "static")
    SOURCE = ('```mermaid\n%%{init: {"themeVariables": {"fontSize": "17px"}}}%%\nflowchart LR\n'
              '    A(["<b>Kettle</b><br/><i>boil</i>"]) --> B["Steep"] --> C["Pour"]\n```\n')

    def read(self, name):
        with open(os.path.join(self.STATIC, name)) as f:
            return f.read()

    def diagram_note(self):
        import copy
        g = kura.state.default
        n = copy.copy(g.notes["Notes/Tea brewing.md"])
        n.text += "\n" + self.SOURCE + "\n<details><summary>More</summary>After the diagram.</details>\n"
        return g, n

    def test_the_page_carries_the_source_and_never_a_drawing(self):
        g, n = self.diagram_note()
        body = pages.note_parts(g, n)[2]
        self.assertIn('<pre><code class="language-mermaid">%%{init:', body)           # what kura.js looks for
        self.assertIn("flowchart LR", body)
        self.assertIn("--&gt;", body)                                                 # as text, escaped
        self.assertIn("<details>", body)                                              # what follows still renders
        for bad in ("<script", "<svg", "<dialog", "mermaid-diagram"):                 # drawn on the client only
            self.assertNotIn(bad, body)
        clean = api.sanitize(g.render(n, "", False, mode="all", prefix=g.prefix), "https://kura.example.com")
        self.assertIn('<code class="language-mermaid">', clean)                       # /api/note's clients see it too

    def test_the_csp_still_allows_no_inline_script(self):
        status, headers, body = fetch("/n/Notes/Tea%20brewing")
        self.assertEqual(status, 200)
        csp = dict(p.strip().split(" ", 1) for p in headers["Content-Security-Policy"].split(";") if p.strip())
        self.assertEqual(csp["script-src"], "'self'")                                 # no inline script, no eval
        self.assertNotRegex(body, r"<script(?![^>]*\bsrc=)")                         # every script is a file
        self.assertRegex(body, r'<script type="module" src="/static/kura\.js\?v=[0-9a-f]+">')

    def test_the_script_keeps_strict_mode_and_opens_a_dialog(self):
        js = self.read("kura.js")
        self.assertIn('securityLevel: "strict"', js)                                  # no script or clicks from note text
        self.assertIn('s.src = "/static/mermaid.min.js?v=" + MERMAID_V', js)         # the vendored copy, from this host
        for bad in ("eval(", "new Function", "setAttribute(\"on", ".onclick", "unsafe-inline"):
            self.assertNotIn(bad, js)
        for want in ('div.tabIndex = 0', 'div.setAttribute("role", "button")', 'ev.key !== "Enter"',   # keyboard
                     'document.createElement("dialog")', "dialog.showModal()", 'close.setAttribute("aria-label", "Close")',
                     'div.classList.add("wide")', 'div.closest(".kpreview")', '"(min-width: 761px)"',
                     'id + "-full"'):                                                 # the copy's own ids
            self.assertIn(want, js)
        css = self.read("kura.css")
        for want in ("dialog.mermaid-full {", "dialog.mermaid-full::backdrop", ".mmd-stage svg { margin: auto; max-width: none; }",
                     "min-width: calc(var(--mmd-w, 0px) * .6)", ".mmd-close {", "cursor: zoom-in"):
            self.assertIn(want, css)
        self.assertRegex(css, r"\.mmd-close \{[^}]*background: var\(--card\); color: var\(--menu-fg")   # ContrastTest's pair

    def test_the_sample_vault_has_a_wide_and_a_narrow_diagram(self):
        import copy
        root = os.path.join(HERE, "..", "sample-vault", "personal")
        g = kura.state.default
        kinds = []
        for rel in ("Projects/Lantern festival kit.md", "Notes/Workshop bench layout.md"):
            with open(os.path.join(root, rel)) as f:
                text = f.read().split("\n---\n", 1)[1]
            n = copy.copy(g.notes["Notes/Tea brewing.md"])
            n.text = text
            body = pages.note_parts(g, n)[2]
            self.assertEqual(body.count('<pre><code class="language-mermaid">'), 1, rel)
            kinds.append(re.search(r"flowchart (LR|TD)", body).group(1))
        self.assertEqual(kinds, ["LR", "TD"])                                         # a long row, and a small stack


class ShellTest(unittest.TestCase):
    """Machiya's shared shell (vaultkit.shell, ui/): the room, settings, the service worker, pins and no-store."""

    def test_room_page(self):
        _, body = get("/")
        for want in ('href="/static/machiya.css?v=', 'href="/static/kura.css?v=', 'class="theme-system room-kura"',
                     '<form class="search searchbar"', 'placeholder="Search Personal"', 'class="foot"', "synced ", 'href="/settings"'):
            self.assertIn(want, body)
        for name in ("machiya.css", "machiya.js", "machiya-sw.js"):
            self.assertEqual(get("/static/" + name)[0], 200, name)

    def test_favicons_are_kuras_own(self):
        # the tab's icon is the small variant (it reads at 16 px) with the .ico beside it; the home-screen icons stay the full drawing
        _, body = get("/")
        self.assertIn('<link rel="icon" href="/static/icons/kura-small.svg" type="image/svg+xml">', body)
        self.assertIn('<link rel="alternate icon" href="/static/icons/kura.ico" sizes="16x16 32x32 48x48">', body)
        self.assertIn('<link rel="apple-touch-icon" href="/static/icons/kura-apple-180.png">', body)
        for path, kind in (("/static/icons/kura-small.svg", "image/svg+xml"), ("/static/icons/kura.ico", "image/x-icon"),
                           ("/favicon.ico", "image/x-icon")):
            status, h, data = fetch(path)
            self.assertEqual((status, h["Content-Type"]), (200, kind), path)
        def raw(path):
            req = urllib.request.Request(BASE + path, headers={"Tailscale-User-Login": "owner@test"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.read()
        ico = raw("/static/icons/kura.ico")
        self.assertEqual(ico, raw("/favicon.ico"))
        self.assertEqual(ico[:4], b"\0\0\1\0")                                  # an ICO header
        self.assertEqual(sorted((ico[6 + 16 * i] or 256, ico[7 + 16 * i] or 256) for i in range(int.from_bytes(ico[4:6], "little"))),
                         [(16, 16), (32, 32), (48, 48)])

    def test_search_pill_on_every_page_and_no_search_tab_or_link(self):
        # The search field is the pill under the pinned header (machiya.js shows results as you type): on every page of
        # every vault, aimed at that vault's /search; the nav and the tab bar have no Search entry any more
        for path, prefix, what in (("/", "", "Search Personal"), ("/recent", "", "Search Personal"), ("/t/", "", "Search Personal"),
                                   ("/n/Notes/Tea%20brewing", "", "Search Personal"), ("/nope", "", "Search Personal"),
                                   ("/settings", "", "Search Personal"), ("/search?q=tea", "", "Search Personal"),
                                   ("/v/work/", "/v/work", "Search Work Notes"),
                                   ("/v/work/search?q=plan", "/v/work", "Search Work Notes")):
            _, body = get(path)
            self.assertIn('<div class="searchrow"><form class="search searchbar" role="search" action="%s/search">' % prefix, body, path)
            self.assertIn('placeholder="%s"' % what, body, path)
            nav = re.search(r'<nav class="nav">(.*?)</nav>', body)
            if nav:
                self.assertEqual(re.findall(r'(?:<b class="here">|<a href="[^"]*">)([^<]+)', nav.group(1)), ["Home", "Recent", "Tags"], path)
            tabs = re.search(r'<nav class="tabbar".*?</nav>', body, re.S).group(0)
            self.assertNotIn('/search"', tabs, path)
            self.assertEqual(body.count("<form"), 1, path)

    def test_phone_tabs_are_kura_recent_tags_vault_rooms(self):
        """v0.35: the first tab is the app itself (its icon and name), then Recent, Tags, the Vault sheet (with more than one
        vault) and Rooms. The sheet lists the vaults like Rooms does, the current one ticked. kura.css hides the header's
        vault chip on phones; wide screens, which have no tab bar, keep it."""
        for path, current, other in (("/", "Personal", '<a href="/v/work/">Work Notes<small>2 · private</small></a>'),
                                     ("/v/work/", "Work Notes", '<a href="/">Personal<small>4</small></a>')):
            _, body = get(path)
            bar = re.search(r'<nav class="tabbar".*?</nav></details></nav>', body, re.S).group(0)
            labels = re.findall(r'<span>([^<]+)</span>(?=</a>|</summary>)', bar)
            self.assertTrue(bar.startswith('<nav class="tabbar" aria-label="Sections"><a href="%s"' % ("/" if path == "/" else "/v/work/")), path)
            self.assertEqual(labels, ["Kura", "Recent", "Tags", "Vault", "Rooms"], path)
            sheet = re.search(r'<details class="tabsheet" data-menu>.*?</details>', bar, re.S).group(0)
            self.assertIn('<summary title="Vault" aria-label="Vault: %s">' % current, sheet, path)
            self.assertRegex(sheet, r'<b>%s<small>\d+' % re.escape(current), path)
            self.assertIn(other, sheet, path)
            self.assertIn('<details class="vaults" data-menu>', body, path)                 # the chip is still there for wide screens
        css = get("/static/kura.css")[1]
        self.assertRegex(css, r"@media \(max-width: 760px\) \{ header\.top \.vaults \{ display: none; \} \}")
        self.assertNotIn("tabsheet", fetch("/offline")[2])                       # precached: no vault in it

    def test_the_search_page_has_no_field_in_main(self):
        for path in ("/search", "/search?q=tea", "/search?q=nothing-matches-this", "/search?q=tea&vaults=all", "/v/work/search?q=plan"):
            _, body = get(path)
            main = body[body.index("<main"):body.index("</main>")]
            self.assertNotIn("<form", main, path)
            self.assertNotIn('type="search"', main, path)
            self.assertIn('<div class="live-main" data-class="kgrid notes', main, path)   # kura.js: the results' layout
        self.assertIn("autofocus", get("/search")[1])                                  # the empty page: the cursor is in the pill
        self.assertNotIn("autofocus", get("/search?q=tea")[1])
        _, body = get("/search?q=tea&vaults=all")                                      # All Vaults stays in the pill and its live fetch
        self.assertIn('action="/search?vaults=all"', body)
        self.assertIn('<input type="hidden" name="vaults" value="all">', body)
        self.assertNotIn('name="vaults"', get("/search?q=tea")[1])

    def test_settings(self):
        status, headers, body = fetch("/settings")
        self.assertEqual(status, 200)
        sections = re.findall(r"<h2 id=\"[a-z-]+\">([^<]+)</h2>", body)
        self.assertEqual(sections, ["Appearance", "Reading", "Rooms", "About"])  # vaultkit's order (docs/ui.md)
        for want in ("Theme", "Mode", "Text Size", "Preview Pane", 'data-set="previewPane" data-cookie',
                     "Use This Device's Size", "Obsidian Vault", "Offline Copies", "notes open beside the list.",
                     'data-prefs-state="room"', 'name="machiya-app-prefs"', "kura.preview_pane"):
            self.assertIn(want, body)
        self.assertNotIn("<h2 id=\"display\">", body)
        reading = body[body.index('id="reading"'):body.index('id="rooms"')]
        self.assertIn("Obsidian Vault", reading)                                    # this device's, beside Preview Pane
        self.assertIn('<span class="stacked">Obsidian Vault<small class="value">This device</small>', reading)
        self.assertIn("Offline Copies", reading)                                    # a lone device row folds in here
        self.assertNotIn('id="this-device"', body)

    def test_service_worker(self):
        _, headers, body = fetch("/sw.js")
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertIn('importScripts("/static/machiya-sw.js?v=', body)
        cfg = json.loads(body[body.index("machiyaSW(") + 10:body.rindex(")")])
        self.assertEqual(cfg["notes"], {"match": "^/n/", "limit": 200})
        self.assertEqual(cfg["pins"], "/api/offline")
        self.assertIn("^/api/", cfg["bypass"])
        self.assertIn("/offline", cfg["precache"])

    def test_pins(self):
        _, d = getj("/api/offline")
        self.assertEqual(d, {"urls": ["/n/Notes/Tea%20brewing"]})
        self.assertIn('<meta name="machiya-offline" content="pin">', get("/n/Notes/Tea%20brewing")[1])
        self.assertNotIn("machiya-offline", get("/n/MOC/Crafts")[1])

    def test_never_stored(self):
        import pages
        old = pages.NEVER_STORED
        pages.NEVER_STORED = ("MOC/",)                 # stands in for Archive/ (the fixture has none)
        try:
            for path in ("/n/MOC/Crafts", "/f/MOC", "/preview/MOC/Crafts", "/?p=MOC/Crafts"):
                self.assertEqual(fetch(path)[1]["Cache-Control"], "no-store", path)
            self.assertNotEqual(fetch("/n/Projects/Lantern")[1]["Cache-Control"], "no-store")
            self.assertNotIn('data-path="MOC/Crafts.md"', fetch("/")[2])   # the default preview skips it
        finally:
            pages.NEVER_STORED = old

    def test_preview_pane_setting(self):
        self.assertIn('class="kpreview"', fetch("/")[2])
        body = fetch("/", cookie="previewPane=false")[2]
        self.assertNotIn('class="kpreview"', body)
        self.assertIn("kwide", body)

    def test_theme_fallback(self):
        status, headers, _ = fetch("/theme?set=auto")
        self.assertEqual(status, 302)
        self.assertIn("theme=system;", headers["Set-Cookie"])
        self.assertIn("theme-day", fetch("/", cookie="theme=day")[2])


class AuthTest(unittest.TestCase):
    def test_auth_modes(self):
        self.assertEqual(kura.auth_mode(None), "tailscale")          # the default: the Tailscale-User-Login allow-list
        self.assertEqual(kura.auth_mode(" Open "), "open")
        with self.assertRaises(SystemExit):
            kura.auth_mode("opne")                                    # a typo never opens the notes
        self.assertEqual(kura.BIND, "127.0.0.1")                      # this test server's own (see the environment above)
        self.assertEqual(json.loads(get("/api/status", user=None)[1])["auth"], "tailscale")

    def test_redirects_stay_on_this_host(self):
        for good in ("/", "/n/X", "/v/work/n/A%20B", "/search"):
            self.assertEqual(kura.local_path(good), good)
        for bad in ("", "//evil.test", "/\\evil.test", "evil.test", "https://evil.test/"):
            self.assertEqual(kura.local_path(bad), "/", repr(bad))
        for odd in ("/\tevil", "/x\ny", "/x\x7f", "/a b", "/町家"):              # still a local path, percent-encoded (websafe.location)
            out = kura.local_path(odd)
            self.assertTrue(out.startswith("/") and not out.startswith("//"), repr(odd))
            self.assertFalse(any(ord(c) < 33 or ord(c) > 126 for c in out), repr(out))
        st, h, _ = fetch("/v/personal//evil.test/n/X")
        self.assertEqual((st, h["Location"]), (301, "/"))                 # was //evil.test/n/X: off-site
        st, h, _ = fetch("/v/personal/n/X")
        self.assertEqual((st, h["Location"]), (301, "/n/X"))
        for ref, where in (("https://kura.test//evil.test/x", "/"), ("https://kura.test/\\evil.test", "/"),
                           ("https://kura.test/n/X", "/n/X"), ("", "/")):
            st, h, _ = fetch("/theme?set=day", headers={"Referer": ref} if ref else {})
            self.assertEqual((st, h["Location"]), (302, where), ref)

    def test_public_url_is_an_origin(self):
        # Clients tell a work vault's note by /v/ at the start of its path: a base with a path would hide it.
        self.assertEqual(kura.public_url(None), "")
        self.assertEqual(kura.public_url(" https://kura.test/ "), "https://kura.test")
        self.assertEqual(kura.public_url("http://kura.test:8080"), "http://kura.test:8080")
        for bad in ("https://host.test/kura", "https://host.test/kura/", "https://host.test/?x=1", "https://host.test/#n",
                    "kura.test", "ftp://kura.test", "https://user@kura.test", "https://kura.test:port", "https://"):
            with self.assertRaises(SystemExit, msg=bad):
                kura.public_url(bad)

    def test_open_mode_skips_the_allow_list_only(self):
        kura.AUTH = "open"
        try:
            self.assertEqual(get("/", user=None)[0], 200)
            self.assertEqual(get("/api/search?q=bamboo", user="guest@test")[0], 200)
            self.assertEqual(json.loads(get("/api/status", user=None)[1])["auth"], "open")
            h = kura.Handler.__new__(kura.Handler)
            h.headers = {"Tailscale-User-Login": "mallory@test"}
            self.assertEqual(h.actor(), "local")                      # the header never names who asked
        finally:
            kura.AUTH = "tailscale"
        self.assertEqual(get("/", user=None)[0], 403)

    def test_open_mode_answers_only_known_hosts(self):
        """DNS rebinding: a page on evil.test, its name pointed at Kura, sends Host: evil.test (and a matching Origin)."""
        allowed = {"localhost", "kura.test", "notes.lan"}
        for good in ("localhost", "LOCALHOST:8080", "localhost.", "kura.test", "Kura.Test.:443", "notes.lan",
                     "127.0.0.1", "127.0.0.1:8080", "[::1]", "[::1]:8080", "192.168.1.5", "[fe80::1%25eth0]:80"):
            self.assertTrue(kura.host_allowed(good, allowed), good)
        for bad in ("", None, "evil.test", "evil.test:8080", "localhost.evil.test", "kura.test.evil.test", "[::1",
                    "0x7f.1", "2130706433"):
            self.assertFalse(kura.host_allowed(bad, allowed), bad)
        self.assertIn("kura.test", kura.ALLOWED_HOSTS)                  # KURA_PUBLIC_URL's name
        port = SERVER.server_address[1]
        kura.AUTH = "open"
        try:
            for host, status in (("evil.test", 403), ("evil.test:%d" % port, 403), ("127.0.0.1:%d" % port, 200),
                                 ("localhost:%d" % port, 200), ("kura.test", 200)):
                st, _, body = fetch("/api/search?q=bamboo", headers={"Host": host})
                self.assertEqual(st, status, host)
                if status == 403:
                    self.assertNotIn("Lantern", body)
            self.assertEqual(fetch("/api/status", headers={"Host": "evil.test"})[0], 403)
        finally:
            kura.AUTH = "tailscale"
        self.assertEqual(fetch("/api/search?q=bamboo", headers={"Host": "evil.test"})[0], 200)   # the allow-list's job

    def test_a_silent_client_is_dropped(self):
        import socket
        old, kura.Handler.timeout = kura.Handler.timeout, 0.5
        try:
            s = socket.create_connection(SERVER.server_address, timeout=10)
            s.sendall(b"GET /api/status HTTP/1.0\r\n")              # and never the blank line
            self.assertEqual(s.recv(100), b"")                        # Kura hung up instead of waiting for good
            s.close()
        finally:
            kura.Handler.timeout = old
        self.assertEqual(kura.Handler.timeout, 30)

    def run_kura(self, env, code="import kura; print(kura.AUTH, kura.BIND, kura.PORT, kura.POLL)"):
        full = {k: v for k, v in os.environ.items() if not k.startswith("KURA_")}
        full.update(KURA_REPO_DIR=REPO, KURA_REPO_URL="", **env)
        return subprocess.run([sys.executable, "-c", code], cwd=os.path.join(HERE, "..", "app"), env=full,
                              capture_output=True, text=True, timeout=60)

    def test_the_tailscale_gate_refuses_a_public_bind_like_the_identity_modes(self):
        """The Tailscale-User-Login header is trusted, so anyone who can reach the port could forge it: the old gate
        refuses to start on a non-loopback bind unless a proxy is the only way in."""
        r = self.run_kura({"KURA_USERS": "owner@test"})                       # no KURA_BIND: 0.0.0.0
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("KURA_BIND_BEHIND_PROXY", r.stderr)
        self.assertNotIn("<ROOM>", r.stderr)
        r = self.run_kura({"KURA_USERS": "owner@test", "KURA_BIND": "0.0.0.0", "KURA_BIND_BEHIND_PROXY": "1"})
        self.assertNotEqual(r.returncode, 0)                                  # the flag alone can't tell the proxy from a neighbor
        self.assertIn("KURA_TRUSTED_PROXIES", r.stderr)
        r = self.run_kura({"KURA_USERS": "owner@test", "KURA_BIND": "0.0.0.0", "KURA_TRUSTED_PROXIES": "192.0.2.10/32"})
        self.assertEqual((r.returncode, r.stdout.split()[:2]), (0, ["tailscale", "0.0.0.0"]), r.stderr)
        r = self.run_kura({"KURA_USERS": "owner@test", "KURA_BIND": "127.0.0.1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_kura({"KURA_AUTH": "open"})                              # open mode has its own Host allow-list
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_trusted_proxies_parse_and_match(self):
        self.assertEqual(kura.trusted_proxies(None), ())
        self.assertEqual(kura.trusted_proxies(" , "), ())
        nets = kura.trusted_proxies("192.0.2.10/32, 10.220.0.0/24,fd00::1")
        self.assertEqual(len(nets), 3)
        for bad in ("nonsense", "192.0.2.10/33", "192.0.2.10 192.0.2.11", "*"):
            with self.assertRaises(SystemExit, msg=bad):
                kura.trusted_proxies(bad)
        self.assertTrue(kura.peer_trusted("192.0.2.10", nets))
        self.assertTrue(kura.peer_trusted("10.220.0.77", nets))
        self.assertTrue(kura.peer_trusted("::ffff:192.0.2.10", nets))            # an IPv4-mapped peer
        self.assertTrue(kura.peer_trusted("fd00::1", nets))
        self.assertFalse(kura.peer_trusted("192.0.2.11", nets))
        self.assertFalse(kura.peer_trusted("", nets))
        self.assertFalse(kura.peer_trusted("not an address", nets))
        self.assertTrue(kura.peer_trusted("203.0.113.9", ()))                    # unset: everyone, as before
        self.assertEqual(kura.TRUSTED_PROXIES, ())                              # the suite runs without it

    def test_the_tailscale_gate_ignores_the_login_of_an_untrusted_peer(self):
        self.assertEqual(get("/api/recent")[0], 200)                                   # unset: every peer's login counts
        with mock.patch.object(kura, "TRUSTED_PROXIES", kura.trusted_proxies("192.0.2.10/32")):
            self.assertEqual(get("/api/recent")[0], 403)                               # we are 127.0.0.1: anonymous
            self.assertEqual(get("/api/status", user=None)[0], 200)
        with mock.patch.object(kura, "TRUSTED_PROXIES", kura.trusted_proxies("127.0.0.1")):
            self.assertEqual(get("/api/recent")[0], 200)

    def test_trusted_proxies_are_needed_for_a_header_mode_on_a_non_loopback_bind(self):
        base = {"KURA_USERS": "owner@test", "KURA_BIND": "0.0.0.0"}
        r = self.run_kura(dict(base, KURA_TRUSTED_PROXIES="not-an-address"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("KURA_TRUSTED_PROXIES", r.stderr)
        r = self.run_kura(dict(base, KURA_TRUSTED_PROXIES="192.0.2.10/32"), "import kura; print(len(kura.TRUSTED_PROXIES))")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "1"), r.stderr)
        r = self.run_kura({"KURA_USERS": "owner@test", "KURA_BIND": "127.0.0.1"})        # loopback needs none
        self.assertEqual(r.returncode, 0, r.stderr)
        nogon = {"KURA_AUTH": "nogon", "KURA_AUTH_URL": "http://helper:8081", "KURA_NOGON_USERS": "owner",
                  "KURA_AUTH_SIGNIN_URL": "https://nogon.test/machiya/signin", "KURA_PUBLIC_URL": "https://kura.test",
                  "KURA_BIND": "0.0.0.0"}
        r = self.run_kura(nogon)                                                         # fallback none: the header is never read
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_kura(dict(nogon, KURA_AUTH_FALLBACK="tailscale", KURA_USERS="owner@test", KURA_BIND_BEHIND_PROXY="1"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("KURA_TRUSTED_PROXIES", r.stderr)
        r = self.run_kura(dict(nogon, KURA_AUTH_FALLBACK="tailscale", KURA_USERS="owner@test",
                               KURA_TRUSTED_PROXIES="192.0.2.10/32"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_old_hister_name_on_its_own_stops_kura_at_start(self):
        """0.17.0: KURA_AUTH=hister and KURA_HISTER_URL/_TOKEN_FILE/_USERS are no longer read; on their own they stop
        Kura with a message naming the new setting, never a traceback."""
        sign = {"KURA_AUTH_URL": "http://helper:8081", "KURA_AUTH_SIGNIN_URL": "https://nogon.test/machiya/signin",
                "KURA_PUBLIC_URL": "https://kura.test", "KURA_BIND": "127.0.0.1"}
        for env, new in (({"KURA_AUTH": "hister", "KURA_NOGON_USERS": "owner", **sign}, "KURA_AUTH=nogon"),
                         ({"KURA_AUTH": "nogon", "KURA_HISTER_USERS": "owner", **sign}, "KURA_NOGON_USERS"),
                         ({"KURA_USERS": "owner@test", "KURA_BIND": "127.0.0.1", "KURA_HISTER_URL": "http://h:1"}, "KURA_NOGON_URL"),
                         ({"KURA_USERS": "owner@test", "KURA_BIND": "127.0.0.1", "KURA_HISTER_TOKEN_FILE": "/t"}, "KURA_NOGON_TOKEN_FILE")):
            r = self.run_kura(env)
            self.assertNotEqual(r.returncode, 0, env)
            self.assertIn(new, r.stderr, env)
            self.assertNotIn("Traceback", r.stderr, env)
        r = self.run_kura({"KURA_USERS": "owner@test", "KURA_BIND": "127.0.0.1", "KURA_HISTER_URL": "http://h:1",
                           "KURA_NOGON_URL": "http://n:1"}, "import kura; print(kura.NOGON_URL)")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "http://n:1"), r.stderr)   # beside the new name: ignored
        self.assertIn("KURA_HISTER_URL: an old name, ignored", r.stderr)

    def test_defaults_name_no_owner(self):
        """Nothing is set: the vault is the repo root, nobody is allowed, and the one vault is called notes."""
        r = self.run_kura({"KURA_BIND": "127.0.0.1"}, "import kura, sites; print(repr(kura.SUBDIR), sorted(kura.USERS), sites.DEFAULT_NAME)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "'' [] notes")
        r = self.run_kura({"KURA_REPO_SUBDIR": "/personal/", "KURA_BIND": "127.0.0.1"}, "import kura; print(repr(kura.SUBDIR))")
        self.assertEqual(r.stdout.strip(), "'personal'")                  # an explicit value still wins, slashes trimmed

    def test_env_file(self):
        path = os.path.join(TMP, "kura.env")
        with open(path, "w") as f:
            f.write("# a native install\nexport KURA_AUTH=open\nKURA_BIND='127.0.0.1'\nKURA_POLL=90  # seconds\n"
                    "KURA_PORT=9999\n")
        r = self.run_kura({"KURA_ENV_FILE": path, "KURA_PORT": "1234"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["open", "127.0.0.1", "1234", "90"])   # the real environment wins
        with open(path, "w") as f:
            f.write("KURA_USERS=me@test\nthis line holds s3cret\n")
        r = self.run_kura({"KURA_ENV_FILE": path})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("line 2", r.stderr)
        self.assertNotIn("s3cret", r.stderr)                          # errors never echo a line
        r = self.run_kura({"KURA_AUTH": "opne"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("KURA_AUTH must be tailscale or open", r.stderr)


class SpeedTest(unittest.TestCase):
    """The performance pass: gzip for what a browser takes, and rendered notes kept until the note changes."""

    @staticmethod
    def raw(path, encoding=None):
        headers = {"Tailscale-User-Login": "owner@test"}
        if encoding is not None:
            headers["Accept-Encoding"] = encoding
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + path, headers=headers), timeout=10) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_text_is_gzipped_for_a_client_that_accepts_it(self):
        import gzip
        for path in ("/", "/n/Notes/Tea%20brewing", "/t/", "/search?q=tea", "/v/work/", "/static/machiya.css",
                     "/api/search?q=tea&vault=all", "/manifest.webmanifest", "/feed.xml"):
            _, plain_h, plain = self.raw(path)
            status, h, packed = self.raw(path, "gzip, deflate, br")
            self.assertEqual(status, 200, path)
            if len(plain) < kura.GZIP_MIN:
                self.assertIsNone(h["Content-Encoding"], path)         # too small to repay the header
                continue
            self.assertEqual(h["Content-Encoding"], "gzip", path)
            self.assertIn("Accept-Encoding", h["Vary"], path)
            self.assertEqual(int(h["Content-Length"]), len(packed), path)
            self.assertLess(len(packed), len(plain), path)
            body = gzip.decompress(packed)
            if path.startswith(("/static/", "/api/", "/manifest")):      # the same bytes (a page's status line moves with the clock)
                self.assertEqual(body, plain, path)
            elif path != "/feed.xml":
                self.assertTrue(body.startswith(b"<!DOCTYPE html>"), path)
            self.assertEqual(h["Cache-Control"], plain_h["Cache-Control"], path)     # gzip changes nothing else
            self.assertIsNone(plain_h["Content-Encoding"], path)
            self.assertIn("Accept-Encoding", plain_h["Vary"] or "", path)           # a cache keeps the two apart

    def test_gzip_is_not_sent_when_refused_or_not_asked_for(self):
        for encoding in (None, "identity", "br", "gzip;q=0", "gzip; q=0", "deflate"):
            self.assertIsNone(self.raw("/t/", encoding)[1]["Content-Encoding"], encoding)
        self.assertEqual(self.raw("/t/", "GZIP")[1]["Content-Encoding"], "gzip")
        self.assertEqual(self.raw("/t/", "deflate, gzip;q=0.5")[1]["Content-Encoding"], "gzip")
        for path in ("/a/pic.png", "/static/icons/kura-192.png", "/static/icons/kura.ico"):         # already compressed
            self.assertIsNone(self.raw(path, "gzip")[1]["Content-Encoding"], path)
        self.assertEqual(self.raw("/t/", "gzip")[1]["Cache-Control"], self.raw("/t/")[1]["Cache-Control"])

    def test_the_vary_header_keeps_what_a_route_set(self):
        h = self.raw("/manifest.webmanifest", "gzip")[1]
        self.assertEqual(len(h.get_all("Vary")), 1)
        self.assertIn("Sec-CH-Prefers-Color-Scheme", h["Vary"])
        self.assertIn("Accept-Encoding", h["Vary"])

    def test_a_head_request_still_names_the_encoding_and_sends_no_body(self):
        req = urllib.request.Request(BASE + "/t/", method="HEAD", headers={"Tailscale-User-Login": "owner@test", "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual((r.headers["Content-Encoding"], r.read()), ("gzip", b""))

    def test_rendered_notes_are_kept_until_the_note_changes(self):
        import copy
        g = kura.state.default
        n = g.notes["Notes/Tea brewing.md"]
        first = api.render(g, n, "kura")
        self.assertIs(api.render(g, n, "kura"), first)                          # kept: not rendered again
        self.assertEqual(api.render(g, n, "kura"), g.render(n, "", False, mode="kura", prefix=g.prefix))
        self.assertIsNot(api.render(g, n, "all"), first)                        # the mode is part of the key
        clean = api.render(g, n, "all", "https://kura.example.com", clean=True)
        self.assertIs(api.render(g, n, "all", "https://kura.example.com", clean=True), clean)
        self.assertEqual(clean, api.sanitize(g.render(n, "", False, mode="all", prefix=g.prefix), "https://kura.example.com"))
        again = copy.copy(n)                                                    # a sync makes new Note objects for every note
        again.text = n.text + "\nA new line after the sync.\n"
        self.assertIn("A new line after the sync.", api.render(g, again, "kura"))
        self.assertNotIn("A new line after the sync.", api.render(g, n, "kura"))     # and the old note's entry is untouched

    def test_the_rendered_cache_is_bounded(self):
        g = kura.state.default
        n = g.notes["Notes/Tea brewing.md"]
        old = api.RENDER_CACHE_BYTES
        try:
            api.RENDER_CACHE_BYTES = 4000
            for i in range(30):
                api.render(g, n, "kura", "https://x%d.example.com" % i, clean=True)    # one entry per base
            self.assertLessEqual(api._rendered_size, 4000)
            self.assertEqual(api._rendered_size, sum(len(v[1]) * 2 for v in api._rendered.values()))
        finally:
            api.RENDER_CACHE_BYTES = old


class HeaderInjectionTest(unittest.TestCase):
    """Backstop: every outgoing header name and value, cookies included, goes through websafe.header_value; a CR, LF or NUL gives a
    plain 500 and writes nothing of the response (KONB-2's class of bug: a header that ends and starts another)."""

    @classmethod
    def setUpClass(cls):
        class Probe(kura.Handler):
            def do_GET(self):
                path = self.path.split("?")[0]
                evil = "x\r\nSet-Cookie: pwned=1"
                if path == "/send":
                    return self.send(200, "<p>ok</p>", headers=[("X-Probe", evil)])
                if path == "/json":
                    return self.send_json(200, {"ok": True}, cache=evil)
                if path == "/name":
                    return self.send(200, "ok", "text/plain", headers=[("X-Bad\nName", "v")])
                if path == "/reply":
                    return self.reply(200, [("Content-Type", "text/plain"), ("X-Probe", evil)], b"ok")
                if path == "/cookie":
                    self._who = type("W", (), {"cookies": [evil]})()
                    return self.send(200, "ok", "text/plain")
                if path == "/nul":
                    return self.send(200, "ok", "text/plain", headers=[("X-Probe", "a\0b")])
                if path == "/fine":
                    return self.send(200, "ok", "text/plain", headers=[("X-Probe", "plain value, with: punctuation")])
                return self.send(404, "no\n", "text/plain")

        cls.server = kura.ThreadingHTTPServer(("127.0.0.1", 0), Probe)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def raw(self, path, method="GET"):
        import socket
        host, port = self.server.server_address
        with socket.create_connection((host, port), timeout=5) as c:
            c.sendall(("%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" % (method, path)).encode())
            data = b""
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        return head.decode("latin-1"), body

    def test_a_control_character_in_a_header_never_reaches_the_wire(self):
        for path in ("/send", "/json", "/name", "/reply", "/cookie", "/nul"):
            head, body = self.raw(path)
            self.assertTrue(head.startswith("HTTP/1.0 500") or head.startswith("HTTP/1.1 500"), (path, head[:40]))
            self.assertNotIn("pwned", head, path)                                  # no injected Set-Cookie
            self.assertNotIn("Set-Cookie", head, path)
            self.assertNotIn("X-Probe", head, path)
            self.assertEqual(body, b"internal error\n", path)                      # and nothing of the real answer
            self.assertIn("no-store", head, path)

    def test_the_log_says_where_without_the_query(self):
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            self.raw("/send?q=hush")
            kura.Handler.emit(mock.Mock(path="/a\x1b[2J", command="HEAD"), 200, [("X", "a\0")], b"")
        self.assertIn("control character (/send)", log.getvalue())
        self.assertIn("control character (/a\\x1b[2J)", log.getvalue())
        self.assertNotIn("hush", log.getvalue())

    def test_a_head_request_gets_the_500_with_no_body(self):
        head, body = self.raw("/send", "HEAD")
        self.assertIn(" 500 ", head.split("\r\n")[0])
        self.assertEqual(body, b"")

    def test_an_ordinary_value_is_sent_as_it_was(self):
        head, body = self.raw("/fine")
        self.assertIn(" 200 ", head.split("\r\n")[0])
        self.assertIn("X-Probe: plain value, with: punctuation", head)
        self.assertEqual(body, b"ok")


class RemoteImagesTest(unittest.TestCase):
    """vaultkit 0.29: on a page an image from another site waits for a click; the JSON API (Shiori renders that HTML without
    machiya.js) and the Nogon push keep loading it; a vault's own image is never held back."""

    def note(self):
        import copy
        g = kura.state.default
        n = copy.copy(g.notes["Notes/Tea brewing.md"])
        n.text += "\n![A remote picture](https://img.example.com/a.png)\n\n![[pic.png]]\n"
        return g, n

    def test_a_page_holds_a_remote_image_until_it_is_clicked(self):
        g, n = self.note()
        body = pages.note_parts(g, n)[2]
        self.assertIn('class="remote-img" data-src="https://img.example.com/a.png" data-alt="A remote picture"', body)
        self.assertIn("Load image</button>", body)
        self.assertNotRegex(body, r'<img[^>]*img\.example\.com')                    # nothing asked that site yet
        self.assertIn('<img src="/a/pic.png"', body)                               # the vault's own image loads as before
        self.assertNotIn("<script", body)

    def test_the_json_api_and_the_cache_keep_the_default(self):
        g, n = self.note()
        loaded = api.render(g, n, "all")
        self.assertRegex(loaded, r'<img[^>]*src="https://img\.example\.com/a\.png"')
        self.assertNotIn("remote-img", loaded)
        held = api.render(g, n, "all", remote_images="click")
        self.assertIn("remote-img", held)
        self.assertIs(api.render(g, n, "all"), loaded)                             # each way is kept apart
        self.assertIs(api.render(g, n, "all", remote_images="click"), held)
        _, _, body = fetch("/api/note?path=Notes/Tea%20brewing.md")
        self.assertNotIn("remote-img", body)

    def test_the_placeholder_is_a_page_for_every_note_view(self):
        # the full page and the preview pane both go through note_parts, so both hold the image
        import inspect
        self.assertIn('remote_images="click"', inspect.getsource(pages.note_parts))
        for call in re.findall(r"api\.render\(([^\n]*)\)", source("kura.py")):
            self.assertNotIn("click", call)


class ImageTest(unittest.TestCase):
    def test_the_image_does_not_run_as_root(self):
        """Outside the reference compose (which sets user:) the container must still be uid 1000, and /data, the one place
        Kura writes, must belong to it so a new volume takes that owner."""
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "Dockerfile")) as f:
            lines = [x.strip() for x in f if not x.lstrip().startswith("#")]
        text = "\n".join(lines)
        self.assertIn("USER 1000:1000", lines)
        self.assertIn("chown 1000:1000 /data", text)
        self.assertLess(text.index("chown 1000:1000 /data"), text.index("USER 1000:1000"))
        self.assertLess(text.index("python3 -m vaultkit.verify"), text.index("USER 1000:1000"))   # build steps stay root

    def test_the_base_image_and_every_workflow_action_are_pinned(self):
        """Supply chain: the Dockerfile's FROM names a digest (tools/pin-bases), and each `uses:` in a workflow is a full commit SHA."""
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        with open(os.path.join(here, "app", "Dockerfile")) as f:
            froms = [x.split()[1] for x in f if x.startswith("FROM ")]
        self.assertTrue(froms)
        for ref in froms:
            self.assertRegex(ref, r"@sha256:[0-9a-f]{64}$", ref)
        workflows = os.path.join(here, ".github", "workflows")
        names = [n for n in os.listdir(workflows) if n.endswith((".yml", ".yaml"))]
        self.assertIn("images.yml", names)
        for name in names:
            with open(os.path.join(workflows, name)) as f:
                uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", f.read(), re.M)
            self.assertTrue(uses, name)
            for ref in uses:
                self.assertRegex(ref, r"@[0-9a-f]{40}$", (name, ref))


class ContrastTest(unittest.TestCase):
    """Rule 4 of Machiya's style guide: every text 4.5:1 in all ten themes, dark and light, on what it is drawn on. These are
    Kura's own pairings of the shared pills and chips: the outlined pill and link chip in their colour on the page, the
    current pill's page-coloured text on its fill, and the click-to-load image placeholder (fg2, muted and the house blue on the page). (The shared hover tint, 14% of the colour over the page, is vaultkit's.)"""
    NEED = 4.5

    def test_pills_and_link_chips_are_readable_in_every_theme(self):
        for key in palettes.PALETTES:
            for mode in ("dark", "light"):
                t = palettes.tokens(key, mode)
                # orange: the room's pill and the Kura links; yellow: a work vault's pill and chip; muted: a vault's chip; the
                # rest are the link chips to the rooms (green Niwa, magenta Konbini, blue the house), Obsidian's fg2 and the sidebar heading's teal
                for name in ("orange", "yellow", "muted", "green", "magenta", "blue", "fg2", "teal"):
                    c = t[name]
                    where = (key, mode, name)
                    self.assertGreaterEqual(palettes.contrast(c, t["bg"]), self.NEED, ("outlined", where))
                for name in ("orange", "yellow"):
                    self.assertGreaterEqual(palettes.contrast(t["bg"], t[name]), self.NEED, ("current pill", key, mode, name))
                    shade = t[name + "-hover"]                     # v0.27.4: the hovered pill's text and outline, on 24% of it over --hl
                    self.assertGreaterEqual(palettes.contrast(shade, palettes.mix(shade, t["hl"], 24)), self.NEED, ("hovered pill", key, mode, name))

    def test_search_and_recent_cards_are_readable_in_every_theme(self):
        # a result card is a raised panel: its title (the room's colour) and the vault chip take their panel shades, the
        # snippet is fg2 and the meta row menu-muted, all on --card (a hover changes the outline, never the fill)
        for key in palettes.PALETTES:
            for mode in ("dark", "light"):
                t = palettes.tokens(key, mode)
                for name in ("orange-panel", "yellow-panel", "fg2", "menu-muted", "menu-fg"):
                    self.assertGreaterEqual(palettes.contrast(t[name], t["card"]), self.NEED, (key, mode, name, "on card"))


class VaultsTest(unittest.TestCase):
    """Other vaults (docs/contracts/kura-api.md, "Vaults"): additive, private, never stored, never pushed."""

    def test_default_api_unchanged(self):
        _, d = getj("/api/search?q=zebrafish")
        self.assertEqual(d["total"], 0)                                  # a client that never sends vault
        _, d = getj("/api/search?q=vault:work+zebrafish")
        self.assertEqual(d["total"], 0)                                  # vault: narrows, never widens
        _, d = getj("/api/recent?limit=50")
        self.assertEqual({n["vault"] for n in d["results"]}, {"personal"})
        self.assertEqual(d["total"], 4)
        _, d = getj("/api/note?path=Projects/Lantern.md")
        self.assertEqual((d["vault"], d["url"]), ("personal", "https://kura.test/n/Projects/Lantern"))
        self.assertEqual(get("/api/note?path=Runbooks/Zebrafish%20deploy.md")[0], 404)   # not in the default vault
        self.assertNotIn("topic/client", [t["tag"] for t in getj("/api/tags")[1]["tags"]])

    def test_vault_parameter(self):
        _, d = getj("/api/search?q=zebrafish&vault=work")
        n = d["results"][0]
        self.assertEqual((d["total"], n["vault"], n["url"]), (1, "work", "https://kura.test/v/work/n/Runbooks/Zebrafish%20deploy"))
        self.assertEqual((n["published"], n["card_url"]), (False, None))   # publish:true and project: are ignored there
        self.assertIn("<mark>", n["snippet"])
        _, d = getj("/api/search?q=vault:work+zebrafish&vault=all")
        self.assertEqual(d["total"], 1)
        _, d = getj("/api/search?q=vault:personal+zebrafish&vault=work")
        self.assertEqual(d["total"], 0)                                  # narrows within the allowed set
        _, d = getj("/api/search?q=lantern&vault=all")
        self.assertEqual({n["vault"] for n in d["results"]}, {"personal", "work"})
        _, d = getj("/api/recent?vault=work")
        self.assertEqual((d["total"], {n["vault"] for n in d["results"]}), (2, {"work"}))
        for bad in ("nope", "work,nope"):
            self.assertEqual(get("/api/search?q=x&vault=" + bad)[0], 400, bad)
        self.assertEqual(get("/api/note?path=x&vault=all")[0], 400)      # one vault only
        self.assertEqual(get("/api/tags?vault=work,personal")[0], 400)
        _, d = getj("/api/tags?vault=work")
        self.assertEqual(d["tags"], [{"tag": "2025", "count": 1}, {"tag": "topic/client", "count": 1}])   # tags: 2025 indexes
        _, d = getj("/api/folders?vault=work")
        self.assertEqual(d["folders"], [{"folder": "Runbooks", "count": 1}])

    def test_notes_and_note(self):
        u = "https://kura.test/v/work/n/Runbooks/Zebrafish%20deploy"
        _, d = getj("/api/notes?urls=%s&paths=Lantern.md&urls=https://kura.test/n/Projects/Lantern" % u)
        self.assertEqual({(n["vault"], n["path"]) for n in d["notes"]},
                         {("work", "Runbooks/Zebrafish deploy.md"), ("personal", "Projects/Lantern.md")})
        self.assertEqual(d["missing"], ["Lantern.md"])                    # paths mean the default vault
        _, d = getj("/api/notes?paths=Lantern.md&vault=work")
        self.assertEqual([n["vault"] for n in d["notes"]], ["work"])
        _, d = getj("/api/note?path=Runbooks/Zebrafish%20deploy.md&vault=work")
        self.assertIn('href="https://kura.test/v/work/n/Lantern"', d["html"])          # wikilinks stay in the vault
        self.assertNotIn("/n/Projects/Lantern", d["html"])
        self.assertIn('src="https://kura.test/v/work/a/wpic.png"', d["html"])
        self.assertEqual([x["url"] for x in d["backlinks"]], [])
        self.assertEqual([x["url"] for x in d["outlinks"]], ["https://kura.test/v/work/n/Lantern"])

    def test_vaults_and_status(self):
        _, d = getj("/api/vaults")
        self.assertEqual([(v["name"], v["title"], v["default"], v["private"], v["obsidian"], v["notes"], v["error"])
                          for v in d["vaults"]],
                         [("personal", "Personal", True, False, "personal", 4, None),
                          ("work", "Work Notes", False, True, "work", 2, None)])
        _, st = getj("/api/status")
        self.assertEqual((st["notes"], st["error"], sorted(st["vaults"])), (4, None, ["personal", "work"]))
        self.assertEqual(st["vaults"]["work"], {"error": None})            # unauthenticated: no head or count for a work vault
        self.assertEqual(sorted(st["vaults"]["personal"]), ["error", "head", "notes", "skipped", "synced_at"])
        kura.state.by_name["work"].error = "boom"
        try:
            self.assertEqual(getj("/api/status")[1]["error"], "boom")     # any vault's error is in the owner's answer
        finally:
            kura.state.by_name["work"].error = None

    def test_reader_routes_and_no_store(self):
        status, h, body = fetch("/v/work/n/Runbooks/Zebrafish%20deploy")
        self.assertEqual((status, h["Cache-Control"]), (200, "no-store"))
        self.assertIn('href="/v/work/n/Lantern"', body)
        self.assertIn('class="chip private"', body)
        self.assertNotIn("View in Niwa", body)
        self.assertNotIn("View Card in Konbini", body)
        self.assertNotIn("machiya-offline", body)                          # offline: true is ignored in a work vault
        self.assertIn('src="/v/work/a/wpic.png"', body)
        for path in ("/v/work/", "/v/work/recent", "/v/work/t/", "/v/work/t/topic/client", "/v/work/f/Runbooks",
                     "/v/work/preview/Lantern", "/v/work/search?q=zebrafish", "/v/work/n/Nope", "/v/work/a/wpic.png"):
            st, h, _ = fetch(path)
            self.assertEqual(h["Cache-Control"], "no-store", path)
            self.assertIn(st, (200, 404), path)
        self.assertEqual(fetch("/v/work/a/wpic.png")[0], 200)
        self.assertEqual(fetch("/a/wpic.png")[0], 404)                     # the default vault has no such image
        self.assertNotEqual(fetch("/a/pic.png")[1]["Cache-Control"], "no-store")
        st, h, _ = fetch("/v/personal/n/Projects/Lantern?p=x")
        self.assertEqual((st, h["Location"]), (301, "/n/Projects/Lantern?p=x"))
        st, h, _ = fetch("/v/personal/n/Notes/Paper%20lanterns")
        self.assertEqual((st, h["Location"]), (301, "/n/Notes/Paper%20lanterns"))   # encoded, never a raw space
        self.assertEqual(fetch("/v/nope/n/x")[0], 404)
        self.assertEqual(fetch("/n/Runbooks/Zebrafish%20deploy")[0], 404)   # a work note is not at the default URL
        self.assertEqual(fetch("/v/work/feed.xml")[0], 404)                 # no feed for a work vault

    def test_search_scopes(self):
        _, _, body = fetch("/search?q=zebrafish")
        self.assertNotIn("Zebrafish", body)                                # the default vault's page finds nothing
        self.assertIn("All Vaults", body)
        st, h, body = fetch("/search?q=zebrafish&vaults=all")
        self.assertIn("/v/work/n/Runbooks/Zebrafish%20deploy", body)
        self.assertIn('<span class="chip private">Work Notes</span>', body)
        self.assertEqual(h["Cache-Control"], "no-store")                   # it carries work notes
        _, _, body = fetch("/v/work/search?q=zebrafish")
        self.assertIn("Zebrafish deploy", body)

    def test_search_scope_is_a_row_of_pills(self):
        # the vault being read and All Vaults: Shiori's filter pills, the current one marked; a work vault wears yellow
        _, _, body = fetch("/search?q=zebrafish")
        self.assertIn('<nav class="pills scope" aria-label="Search In"><a class="pill" aria-current="page" href="/search?q=zebrafish">'
                      'Personal</a><a class="pill" href="/search?q=zebrafish&amp;vaults=all">All Vaults</a></nav>', body)
        _, _, body = fetch("/search?q=zebrafish&vaults=all")
        self.assertIn('<a class="pill" href="/search?q=zebrafish">Personal</a>'
                      '<a class="pill" aria-current="page" href="/search?q=zebrafish&amp;vaults=all">All Vaults</a>', body)
        _, _, body = fetch("/v/work/search?q=zebrafish")
        self.assertIn('<a class="pill" aria-current="page" href="/v/work/search?q=zebrafish" style="--pill: var(--yellow)">Work Notes</a>', body)
        self.assertNotIn("Searching <b>", body)                               # the old sentence is gone

    def test_header_switch(self):
        _, _, body = fetch("/")
        self.assertIn('<details class="vaults" data-menu><summary class="chip link" ', body)
        self.assertIn('<a href="/v/work/">Work Notes<small>2 · private</small></a>', body)
        _, _, body = fetch("/v/work/")
        self.assertIn('<summary class="chip link private"', body)
        self.assertIn('action="/v/work/search"', body)
        self.assertIn('href="/v/work/recent"', body)                        # nav and tabs keep the prefix

    def test_feed_and_offline_are_default_only(self):
        self.assertNotIn("Zebrafish", get("/feed.xml")[1])
        self.assertNotIn("Zebrafish", get("/feed.xml?q=zebrafish")[1])
        self.assertNotIn("Zebrafish", get("/feed.xml?q=vault:work")[1])
        self.assertNotIn("/v/work", get("/api/offline")[1])
        cfg = json.loads(fetch("/sw.js")[2][fetch("/sw.js")[2].index("machiyaSW(") + 10:].rsplit(")", 1)[0])
        self.assertIn("^/v/", cfg["network"])                               # the worker never stores /v/ navigations
        self.assertIn("^/signin$", cfg["network"])                          # nor the sign-in form

    def test_manifest(self):
        m = json.loads(get("/manifest.webmanifest")[1])
        self.assertEqual((m["name"], m["lang"], m["start_url"]), ("Kura", "en", "/"))
        self.assertEqual([x["url"] for x in m["shortcuts"]], ["/recent", "/search", "/t/"])
        self.assertTrue(all(x["icons"] for x in m["shortcuts"]))
        for icon in m["icons"]:
            self.assertEqual(get(icon["src"])[0], 200, icon)
        self.assertEqual((m["background_color"], m["theme_color"]), ("#1a1b26", "#1a1b26"))   # System on an unknown device:
        # Night, and the bar is the page's --bg (v0.32.3)
        _, h, body = fetch("/manifest.webmanifest", headers={"Sec-CH-Prefers-Color-Scheme": "light"})
        light = json.loads(body)
        self.assertEqual((light["background_color"], light["theme_color"]), ("#e1e2e7", "#e1e2e7"))   # a light splash
        self.assertEqual(light["user_preferences"]["color_scheme_dark"]["background_color"], "#1a1b26")
        self.assertIn("Sec-CH-Prefers-Color-Scheme", h["Vary"])
        night = json.loads(fetch("/manifest.webmanifest", cookie="theme=night",
                                 headers={"Sec-CH-Prefers-Color-Scheme": "light"})[2])
        self.assertEqual(night["background_color"], "#1a1b26")              # a theme chosen in Settings wins
        self.assertIn("Sec-CH-Prefers-Color-Scheme", fetch("/")[1]["Accept-CH"])
        nord = json.loads(fetch("/manifest.webmanifest", cookie="palette=nord; theme=day")[2])
        self.assertEqual(nord["background_color"], "#eceff4")              # the chosen theme's colours
        body = fetch("/", cookie="palette=nord; theme=day")[2]
        self.assertIn('class="theme-day palette-nord room-kura"', body)
        self.assertIn('<option value="nord" selected>Nord</option>', fetch("/settings", cookie="palette=nord")[2])

    def test_status_bar_style(self):
        """v0.33: an installed iOS app is see-through under the status bar (black-translucent), `default` for Day."""
        self.assertIn('<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">',
                      fetch("/", cookie="theme=night")[2])
        self.assertIn('<meta name="apple-mobile-web-app-status-bar-style" content="default">',
                      fetch("/", cookie="theme=day")[2])

    def test_push_refuses_a_work_vault(self):
        import push
        p = closed_after(self, push.Push("http://127.0.0.1:9", os.path.join(TMP, "push-private.sqlite3"), "personal", "https://kura.test"))
        work = kura.state.by_name["work"]
        with self.assertRaises(ValueError):
            p.run_once(work, kura.pages.visible(work))


class DefaultVaultOnlyTest(unittest.TestCase):
    """Kura's half of "Rules for clients" 3 (docs/contracts/kura-api.md): a client that never sends `vault` gets the
    default vault and nothing else, however it words the query, the filters or the URL. Guards every client (Shiori,
    machiya-mcp, anything that feeds a model), not just the ones that filter again on their side."""

    def seen(self, node, found):
        """Every `vault` value and every url in a JSON answer."""
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "vault":
                    found.add(v)
                elif k in ("url", "card_url") and isinstance(v, str) and "/v/" in v:
                    found.add(v)
                self.seen(v, found)
        elif isinstance(node, list):
            for v in node:
                self.seen(v, found)
        return found

    def assert_default_only(self, path):
        status, body = get(path)
        self.assertEqual(status, 200, path)
        self.assertNotIn("Zebrafish", body, path)
        self.assertNotIn("/v/", body, path)
        self.assertLessEqual(self.seen(json.loads(body), set()), {"personal"}, path)
        return json.loads(body)

    def test_queries_never_widen(self):
        for q in ("vault:work zebrafish", "VAULT:WORK zebrafish", 'vault:"work" zebrafish', "vault:/work/ zebrafish",
                  "vault:all zebrafish", "-vault:personal zebrafish", "vault:work", "vault:work lantern",
                  "title:zebrafish", "tag:topic/client", "folder:Runbooks", "zebrafish* vault:work", "vault:work -x"):
            for extra in ("", "&sort=changed"):
                d = self.assert_default_only("/api/search?q=%s%s" % (q.replace(" ", "+").replace('"', "%22"), extra))
                self.assertEqual(d["total"], 0, q)
        for extra in ("tag=topic/client", "folder=Runbooks", "tag=2025"):
            self.assertEqual(self.assert_default_only("/api/search?q=zebrafish&" + extra)["total"], 0, extra)

    def test_no_vault_parameter_means_the_default_vault(self):
        for path in ("/api/search?q=lantern", "/api/search?q=lantern&vault=", "/api/search?q=lantern&vault=%20",
                     "/api/search?q=lantern&vault=personal", "/api/recent?limit=50", "/api/recent?limit=50&vault=",
                     "/api/notes?paths=Lantern.md,Projects/Lantern.md",
                     "/api/note?path=Projects/Lantern.md", "/api/tags", "/api/folders", "/api/offline"):
            self.assert_default_only(path)
        _, d = getj("/api/search?q=lantern")
        self.assertEqual({n["path"] for n in d["results"]}, {"Projects/Lantern.md", "MOC/Crafts.md"})   # not work's Lantern.md

    def test_default_notes_never_link_into_a_work_vault(self):
        # the work vault has its own Lantern.md; the default vault's links and backlinks must stay on personal notes
        _, d = getj("/api/note?path=Projects/Lantern.md")
        for x in d["backlinks"] + d["outlinks"]:
            self.assertNotIn("/v/", x["url"])
        self.assertNotIn("/v/", d["html"])
        _, d = getj("/api/note?path=MOC/Crafts.md")
        self.assertNotIn("/v/", d["html"] + json.dumps(d["backlinks"] + d["outlinks"]))

    def test_a_vault_url_or_path_needs_the_exact_shape(self):
        work = "Runbooks/Zebrafish%20deploy"
        for url in ("https://kura.test/V/work/n/" + work, "https://kura.test/v/WORK/n/" + work,
                    "https://kura.test//v/work/n/" + work,
                    "https://kura.test/n/../v/work/n/" + work, "https://kura.test/n/%2e%2e/v/work/n/" + work,
                    "https://kura.test/n/v/work/n/" + work, "https://kura.test/v/work/a/wpic.png",
                    "https://kura.test/v/work/n/Nope"):
            _, d = getj("/api/notes?urls=" + url)
            self.assertEqual(d["notes"], [], url)
        for path in ("v/work/" + work + ".md", "/v/work/" + work + ".md", "../work/" + work + ".md"):
            self.assertEqual(get("/api/note?path=" + path)[0], 404, path)
        for same in ("//v/work/n/", "/%76/work/n/"):   # http.server folds a leading // and Kura decodes %76: /v/ itself
            st, h, _ = fetch(same + work)
            self.assertEqual((st, h["Cache-Control"]), (200, "no-store"), same)
        for path in ("/V/work/n/" + work, "/v/WORK/n/" + work,
                     "/n/../v/work/n/" + work, "/n/%2e%2e/v/work/n/" + work, "/n/v/work/n/" + work, "/V/work/"):
            status, _, body = fetch(path)
            self.assertNotIn("Zebrafish runbook", body, path)
            self.assertIn(status, (301, 400, 404), path)

    def test_a_work_vault_needs_the_owner_too(self):
        for path in ("/api/search?q=zebrafish&vault=work", "/api/search?q=zebrafish&vault=all", "/api/recent?vault=all",
                     "/api/vaults", "/v/work/n/Runbooks/Zebrafish%20deploy", "/v/work/search?q=zebrafish"):
            for user in ("stranger@test", None):
                status, body = get(path, user=user)
                self.assertEqual(status, 403, (path, user))
                self.assertNotIn("Zebrafish", body, path)

    def test_empty_vault_names_mean_the_default_vault(self):
        for v in (",", ",,", "%20,%20"):             # once an IndexError (no answer at all)
            for path in ("/api/search?q=zebrafish&vault=", "/api/recent?vault="):
                self.assert_default_only(path + v)


class ExternalLinksTest(unittest.TestCase):
    """external_links on /api/note and GET /api/links (the contract's "Save This Note's Links"): the default vault's
    http(s) links, never a work vault's."""

    LANTERN = [("https://example.com/lantern", "Lantern docs"), ("https://example.org/auto", "https://example.org/auto"),
               ("https://example.net/bare", "https://example.net/bare"), ("https://example.com/raw", "raw html")]

    def test_a_note_has_its_body_links_in_order(self):
        _, d = getj("/api/note?path=Projects/Lantern.md")
        self.assertEqual([(x["url"], x["text"]) for x in d["external_links"]], self.LANTERN)
        # markdown, an autolink, a bare URL and raw HTML all count; a repeated url is kept once; the code span, the
        # fence, mailto:, Kura's own host and Konbini's (the rooms) are left out
        _, d = getj("/api/note?path=MOC/Crafts.md")
        self.assertEqual(d["external_links"], [])
        _, d = getj("/api/notes?paths=Projects/Lantern.md")
        self.assertNotIn("external_links", d["notes"][0])               # only /api/note and /api/links carry it

    def test_other_rooms_and_own_host_are_left_out(self):
        import unittest.mock
        site = kura.state.default
        note = site.notes["Projects/Lantern.md"]
        with unittest.mock.patch.object(api.shell, "rooms", lambda: {"shiori": "https://example.net", "kura": "https://example.org"}):
            urls = [x["url"] for x in api.external_links(site, note, "https://example.com")]
        self.assertEqual(urls, [])                                       # every link here is on a room or the own host
        urls = [x["url"] for x in api.external_links(site, note, "https://example.com:8443")]
        self.assertEqual(urls, [x[0] for x in self.LANTERN if "example.com" not in x[0]])   # ports don't matter

    def test_gemini_and_gopher_links(self):
        _, d = getj("/api/note?path=Notes/Paper%20lanterns.md")
        self.assertEqual([(x["url"], x["text"]) for x in d["external_links"]],
                         [("https://en.wikipedia.org/wiki/Cat", "Wikipedia"),
                          ("gemini://gem.example/lanterns", "a gemlog"),
                          ("gopher://goph.example/1/lanterns", "gopher://goph.example/1/lanterns")])
        self.assertNotIn('href="gemini:', d["html"])                    # the sanitized html gains no new scheme: the href
        self.assertNotIn('href="gopher:', d["html"])                    # is dropped as before; bare text stays text
        self.assertIn("gemini://gem.example/lanterns", d["markdown"])
        _, d = getj("/api/links?folder=Notes")
        self.assertEqual([x["url"] for x in d["notes"][0]["external_links"]][1:],
                         ["gemini://gem.example/lanterns", "gopher://goph.example/1/lanterns"])

    def test_a_work_note_never_has_links(self):
        _, d = getj("/api/note?path=Runbooks/Zebrafish%20deploy.md&vault=work")
        self.assertEqual((d["vault"], d["external_links"]), ("work", []))   # it does contain two http links
        self.assertIn("https://work.example.com/secret", d["markdown"])
        work = kura.state.by_name["work"]
        self.assertEqual(api.note_links(work, work.notes["Runbooks/Zebrafish deploy.md"]), [])
        for path in ("/api/links?folder=Runbooks&vault=work", "/api/links?folder=Runbooks&vault=all",
                     "/api/links?folder=Runbooks&vault=personal,work", "/api/links?folder=Runbooks&vault=nope"):
            self.assertEqual(get(path)[0], 400, path)
        for path in ("/api/links?folder=Runbooks", "/api/links?folder=Runbooks/", "/api/search?q=work.example.com"):
            status, body = get(path)
            self.assertEqual(status, 200, path)
            self.assertNotIn("work.example.com", body, path)

    def test_links_of_a_folder(self):
        _, d = getj("/api/links?folder=Projects")
        self.assertEqual(d["total"], 1)
        self.assertEqual({k: d["notes"][0][k] for k in ("path", "title", "url")},
                         {"path": "Projects/Lantern.md", "title": "Lantern", "url": "https://kura.test/n/Projects/Lantern"})
        self.assertEqual([(x["url"], x["text"]) for x in d["notes"][0]["external_links"]], self.LANTERN)
        _, d = getj("/api/links?folder=Notes")
        self.assertEqual([n["path"] for n in d["notes"]], ["Notes/Paper lanterns.md"])    # Tea brewing: no links
        self.assertEqual(getj("/api/links?folder=Projects&vault=personal")[1]["total"], 1)  # the default's own name is fine
        _, d = getj("/api/links?folder=Projects&limit=1&offset=1")
        self.assertEqual((d["total"], d["notes"]), (1, []))              # total counts the notes with links, paging cuts
        _, d = getj("/api/links?folder=Nope")
        self.assertEqual((d["total"], d["notes"]), (0, []))
        for path in ("/api/links", "/api/links?folder=", "/api/links?folder=%2F"):
            self.assertEqual(get(path)[0], 400, path)                    # folder is required
        self.assertEqual(get("/api/links?folder=Projects", user="stranger@test")[0], 403)   # owner-only
        self.assertEqual(get("/api/links?folder=Projects", user=None)[0], 403)

    def test_every_way_of_writing_a_link(self):
        """Bare links in prose, lists and tables, after a colon, in brackets; the four schemes; what is left out."""
        root = os.path.join(TMP, "linkforms")
        os.makedirs(root)
        text = "\n".join([
            "---", "title: Forms", "---",
            "Colon: see https://x.example/a. And (https://x.example/paren) and [https://x.example/brk] and {https://x.example/brace}.",
            "", "- list item https://x.example/list", "- another: https://x.example/list2, then more", "",
            "| name | link |", "|---|---|", "| table | https://x.example/table |", "| gem | gemini://gem.example/table |", "",
            "Bare gemini://gem.example/bare. and gopher://goph.example/1/bare; end. Upper-case HTTPS://X.EXAMPLE/UP too.",
            "[gem link](gemini://gem.example/md), raw <a href=\"gopher://goph.example/raw\">raw gopher</a>, <gemini://gem.example/auto>"
            " and <https://x.example/auto>.",
            "Balanced https://x.example/wiki_(thing) and \"https://x.example/quoted\" and *https://x.example/em* and https://x.example/a_b_c.",
            "Left out: https://x.example/a (again), [mail](mailto:a@b.c), obsidian://open?vault=v, ftp://f.example/x, `gemini://code.example/inline`,",
            "own https://kura.test/n/Home, room https://konbini.test/p/x, gemini://kura.test/capsule, and a bare scheme gemini:// or https://.",
            "", "```", "gemini://code.example/fence https://code.example/fence", "```", ""])
        with open(os.path.join(root, "Note.md"), "w") as f:
            f.write(text)
        sh("git", "init", "-q", "-b", "main", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=root)
        made, srcs = sites.build({}, "", root, "", "", "", "token")
        site = made[0]
        st = kura.State.__new__(kura.State)
        st.sites, st.sources, st.default, st.by_name = made, srcs, site, {site.name: site}
        st.index, st.loop_error, st.push = new_index(self), None, None
        st.sync()
        got = [x["url"] for x in api.external_links(site, site.notes["Note.md"], "https://kura.test")]
        self.assertEqual(got, [
            "https://x.example/a", "https://x.example/paren", "https://x.example/brk", "https://x.example/brace",
            "https://x.example/list", "https://x.example/list2", "https://x.example/table", "gemini://gem.example/table",
            "gemini://gem.example/bare", "gopher://goph.example/1/bare", "HTTPS://X.EXAMPLE/UP",
            "gemini://gem.example/md", "gopher://goph.example/raw", "gemini://gem.example/auto", "https://x.example/auto",
            "https://x.example/wiki_(thing)", "https://x.example/quoted", "https://x.example/em", "https://x.example/a_b_c"])
        self.assertEqual(api.trim_url("https://x.example/a)]."), "https://x.example/a")
        self.assertEqual(api.trim_url("https://x.example/a_(b)"), "https://x.example/a_(b)")

    def test_an_escaped_pipe_alias_in_a_table_links(self):
        """`[[Note\\|alias]]` (how Obsidian writes an alias inside a table cell) is a link to Note and a backlink of it."""
        root = os.path.join(TMP, "pipealias")
        os.makedirs(root)
        with open(os.path.join(root, "Index.md"), "w") as f:
            f.write("| what | note |\n|---|---|\n| tea | [[Tea\\|the tea note]] |\n")
        with open(os.path.join(root, "Tea.md"), "w") as f:
            f.write("Hot water.\n")
        sh("git", "init", "-q", "-b", "main", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=root)
        made, srcs = sites.build({}, "", root, "", "", "", "token")
        site = made[0]
        st = kura.State.__new__(kura.State)
        st.sites, st.sources, st.default, st.by_name = made, srcs, site, {site.name: site}
        st.index, st.loop_error, st.push = new_index(self), None, None
        st.sync()
        html = site.render(site.notes["Index.md"], "", False, mode="kura", prefix="")
        self.assertIn('href="/n/Tea"', html)
        self.assertIn(">the tea note<", html)
        self.assertNotIn("\\", html)                                     # no backslash is left on the link
        self.assertEqual(sorted(site.backlinks.get("Tea.md", ())), ["Index.md"])

    def test_templates_never_appear(self):
        with open(os.path.join(REPO, "personal", "Templates", "Project.md")) as f:
            self.assertIn("template.example", f.read())                  # the fixture's template does hold a link
        for path in ("/api/links?folder=Templates", "/api/links?folder=Templates/"):
            self.assertEqual(getj(path)[1], {"total": 0, "notes": []})

    def test_links_at_the_repo_root_and_paging(self):
        root = os.path.join(TMP, "linkroot")
        os.makedirs(os.path.join(root, "Reading"))
        for rel, text in (("Home.md", "A [root link](https://root.example/a).\n"),
                          ("Reading/One.md", "[a](https://one.example/a) [b](https://one.example/b) [a again](https://one.example/a)\n"),
                          ("Reading/Two.md", "no links here\n"),
                          ("Reading/Three.md", "https://three.example/x, (https://three.example/y), and <https://three.example/z>.\n")):
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        sh("git", "init", "-q", "-b", "main", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=root)
        made, srcs = sites.build({}, "", root, "", "", "", "token")
        site = made[0]
        st = kura.State.__new__(kura.State)
        st.sites, st.sources, st.default, st.by_name = made, srcs, site, {site.name: site}
        st.index, st.loop_error, st.push = new_index(self), None, None
        st.sync()
        found = api.folder_links(site, "Reading", "https://kura.test", list(site.notes.values()))
        self.assertEqual([(n.rel, [x["url"] for x in links]) for n, links in found],
                         [("Reading/One.md", ["https://one.example/a", "https://one.example/b"]),
                          ("Reading/Three.md", ["https://three.example/x", "https://three.example/y", "https://three.example/z"])])
        self.assertEqual(api.folder_links(site, "Nope", "", list(site.notes.values())), [])

    def test_the_note_view_link_is_off_unless_asked(self):
        _, _, page = fetch("/n/Projects/Lantern")
        self.assertNotIn("shiori://", page)                               # KURA_SHIORI_LINKS unset
        api.SHIORI_LINKS = True
        try:
            _, _, page = fetch("/n/Projects/Lantern")
            self.assertIn('<a class="chip link thing" href="shiori://save-links?path=Projects/Lantern.md">Save Links in Shiori</a>', page)
            _, _, page = fetch("/n/Notes/Paper%20lanterns")
            self.assertIn("shiori://save-links?path=Notes/Paper%20lanterns.md", page)    # the vault path, percent-encoded
            _, _, page = fetch("/n/MOC/Crafts")
            self.assertNotIn("shiori://", page)                           # no external links, no action
            _, _, page = fetch("/v/work/n/Runbooks/Zebrafish%20deploy")
            self.assertNotIn("shiori://", page)                           # a work note has none, whatever the setting
        finally:
            api.SHIORI_LINKS = False


class SweepTest(unittest.TestCase):
    """Fixes from the 2026-10 security sweep (KURA-1, 3, 5, 6, 7, 8, 11)."""

    def test_a_vault_svg_never_runs_script_in_kuras_origin(self):             # KURA-1
        for path in ("/a/evil.svg", "/v/work/a/wevil.svg"):
            status, h, body = fetch(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(h["Content-Type"], "image/svg+xml", path)
            self.assertEqual(h["Content-Security-Policy"], websafe.ASSET_CSP, path)
            self.assertIn("sandbox", h["Content-Security-Policy"])
            self.assertEqual(h["X-Frame-Options"], "SAMEORIGIN", path)
            self.assertEqual(h["X-Content-Type-Options"], "nosniff", path)
        self.assertEqual(fetch("/a/pic.png")[1]["X-Content-Type-Options"], "nosniff")
        self.assertIn("sandbox", fetch("/a/pic.png")[1]["Content-Security-Policy"])    # websafe.asset_headers: every vault file
        self.assertEqual(fetch("/static/icons/kura.svg")[0], 200)                 # Kura's own icons stay as they are

    def test_api_answers_are_never_stored_except_what_is_public_by_design(self):    # KURA-3
        for path in ("/api/note?path=Notes/Tea%20brewing.md", "/api/note?path=Runbooks/Zebrafish%20deploy.md&vault=work",
                     "/api/search?q=zebrafish&vault=all", "/api/search?q=tea", "/api/notes?paths=Lantern.md", "/api/recent?vault=all",
                     "/api/tags", "/api/folders", "/api/vaults", "/api/links?folder=Notes", "/api/search?q=nothing-here", "/api/nope"):
            status, h, _ = fetch(path)
            self.assertEqual(h["Cache-Control"], "no-store", (path, status))
        for path in ("/api/status", "/api/offline"):
            self.assertEqual(fetch(path)[1]["Cache-Control"], "no-cache", path)
        self.assertEqual(fetch("/api/changelog")[1]["Cache-Control"], "no-cache")

    def test_non_ascii_file_names_keep_their_change_dates(self):               # KURA-5
        import vaultkit
        repo = os.path.join(TMP, "quotepath")
        os.makedirs(os.path.join(repo, "v"), exist_ok=True)
        sh("git", "init", "-q", "-b", "main", cwd=repo)
        for name in ("町家 notes.md", "café notes.md", "plain.md", 'quo"te.md'):
            with open(os.path.join(repo, "v", name), "w") as f:
                f.write(name)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=repo)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x", cwd=repo)
        with open(os.path.join(repo, "v", "plain.md"), "w") as f:
            f.write("changed")
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "y", cwd=repo)
        times = kura.changed_times(vaultkit.Git(repo).run, ["v", ""])
        self.assertEqual(sorted(times["v"]), sorted(["café notes.md", "町家 notes.md", "plain.md", 'quo"te.md']))
        self.assertTrue(all(isinstance(t, int) and t > 0 for t in times["v"].values()))
        self.assertEqual(sorted(times[""]), [])                                    # "v/…" belongs to the longest subdir

    def test_a_request_that_never_parsed_gets_an_answer_and_no_traceback(self):   # KURA-6
        import socket
        host, port = SERVER.server_address
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            for raw in (b"\x00\x01GARBAGE\r\n\r\n", b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n"):
                with socket.create_connection((host, port), timeout=5) as c:
                    c.sendall(raw)
                    reply = c.recv(200)
                self.assertTrue(reply, raw[:12])                                   # an answer, not a dropped connection
                if reply.startswith(b"HTTP/"):
                    self.assertIn(reply.split()[1], (b"400", b"414"), raw[:12])
                else:
                    self.assertIn(b"Error code: 400", reply)                         # a one-word line is read as HTTP/0.9
        self.assertNotIn("Traceback", log.getvalue())
        self.assertNotIn("AttributeError", log.getvalue())
        self.assertEqual(get("/api/status", user=None)[0], 200)                    # and the server still serves

    def test_the_link_cache_survives_concurrent_requests(self):                # KURA-7
        errors = []

        def hammer():
            try:
                for i in range(40):
                    g = kura.state.vault
                    for n in kura.pages.visible(g):
                        api.note_links(g, n)
                    api._links_head[id(g)] = "stale-%d" % i                    # a sync changing the head under the others
            except Exception as e:                                             # noqa: BLE001
                errors.append(repr(e))
        threads = [threading.Thread(target=hammer) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_an_empty_grant_shows_no_vault_but_nothing_set_shows_all(self):    # KURA-8
        old = getattr(kura.shell.view, "sites", None)
        try:
            kura.shell.view.sites = []
            self.assertEqual(kura.shell.sites(), [])
            kura.shell.view.sites = None
            self.assertEqual(kura.shell.sites(), kura.shell.SITES)
            del kura.shell.view.sites
            self.assertEqual(kura.shell.sites(), kura.shell.SITES)
        finally:
            if old is not None:
                kura.shell.view.sites = old

    def test_the_server_caps_its_connections_and_their_lifetime(self):         # KURA-10
        import socket
        import socketserver
        import capped
        self.assertTrue(issubclass(kura.CappedHTTPServer, capped.Capped))
        self.assertEqual((kura.CappedHTTPServer.max_connections, kura.CappedHTTPServer.lifetime), (64, 120))

        class Server(kura.CappedHTTPServer):
            allow_reuse_address = True
            max_connections = 2
            lifetime = 1
        server = Server(("127.0.0.1", 0), kura.Handler)                           # Kura's own handler, a held request
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        port = server.server_address[1]
        log = io.StringIO()
        redirect = contextlib.redirect_stderr(log)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(2)]
        for c in held:
            c.sendall(b"GET /api/status HTTP/1.1\r\nHost: x\r\nX-Slow: ")        # a request that never finishes
        self.addCleanup(lambda: [c.close() for c in held])
        time.sleep(0.3)
        third = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.addCleanup(third.close)
        third.settimeout(3)
        self.assertEqual(third.recv(1), b"")                                       # over the cap: closed at once
        held[0].settimeout(4)
        self.assertEqual(held[0].recv(1), b"")                                     # still open after `lifetime`: shut down
        time.sleep(0.3)
        again = socket.create_connection(("127.0.0.1", port), timeout=5)           # the slots came back
        self.addCleanup(again.close)
        again.sendall(b"GET /api/status HTTP/1.0\r\n\r\n")
        again.settimeout(3)
        self.assertTrue(again.recv(20).startswith(b"HTTP/"))                       # accepted and served
        self.assertNotIn("Traceback", log.getvalue())                              # a cut-off client is not an error to log

    def test_a_mirror_runs_git_with_a_fixed_identity_and_says_what_failed(self):
        import sites
        made, sources = sites.build({}, "https://git.example/vault.git", "/data/repo", "", "", "", "token")
        env = sources[0].git.env
        self.assertEqual((env["GIT_COMMITTER_NAME"], env["GIT_COMMITTER_EMAIL"]), ("kura", "kura@localhost"))   # no host lookup
        self.assertEqual((env["GIT_AUTHOR_NAME"], env["GIT_AUTHOR_EMAIL"]), ("kura", "kura@localhost"))

        class Failing:
            failed = "fatal: Unable to create '.git/HEAD.lock': File exists"

            def update(self):
                return "abc", False
        with self.assertRaises(RuntimeError) as cm:
            sites.Source(Failing(), "/x", True).update()
        self.assertNotIn("remote could not be reached", str(cm.exception))                # a local lock isn't the remote's fault
        self.assertIn("HEAD.lock", str(cm.exception))

    def test_every_answer_carries_the_base_headers(self):                      # websafe.base_headers (v0.22)
        for path in ("/api/status", "/api/search?q=tea", "/api/changelog", "/feed.xml", "/static/kura.css", "/sw.js",
                     "/a/pic.png", "/static/icons/kura.svg", "/api/nope", "/v/personal/n/X", "/theme?set=day"):
            status, h, _ = fetch(path)
            self.assertEqual(h["X-Content-Type-Options"], "nosniff", path)
            self.assertEqual(h["X-Frame-Options"], "SAMEORIGIN", path)
            self.assertEqual(h["Referrer-Policy"], "same-origin", path)
            self.assertEqual(len(h.get_all("X-Content-Type-Options")), 1, path)      # not added twice

    def test_a_failed_fetch_is_not_reported_as_synced(self):                   # MACH-F-4
        import sites

        class Failing:
            failed = "fetch failed: could not resolve host"

            def update(self):
                return "abc123", False
        src = sites.Source(Failing(), "/x", True)
        with self.assertRaises(RuntimeError) as cm:
            src.update()
        self.assertIn("could not resolve host", str(cm.exception))
        Failing.failed = ""
        self.assertEqual(sites.Source(Failing(), "/x", True).update(), "abc123")
        work = kura.state.by_name["work"]
        src = work.checkout
        old = src.update
        try:
            def refuse():
                raise RuntimeError("the remote could not be reached: boom")
            src.update = refuse
            kura.state.sync()
            self.assertIn("boom", work.error or "")                            # the vault says so, and keeps serving
            self.assertEqual(get("/v/work/n/Runbooks/Zebrafish%20deploy")[0], 200)
            self.assertNotIn("boom", get("/api/status", user=None)[1])        # the open view names no cause
        finally:
            src.update = old
            kura.state.sync()
        self.assertIsNone(work.error)

    def test_the_access_log_has_no_query_string(self):                         # KURA-11
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            get("/search?q=zebrafish-secret-term&vaults=all")
            get("/v/work/search?q=another-secret")
            get("/api/search?q=third-secret&vault=work")
        out = log.getvalue()
        self.assertIn("GET /search", out)
        for term in ("secret", "zebrafish", "vaults=all"):
            self.assertNotIn(term, out)

    def test_a_malformed_request_leaves_none_of_its_query_in_the_log(self):
        """Raw spaces in the address, a last word that isn't a version, a method Kura doesn't have: http.server quotes
        the request in its error, and the line itself has more words than three."""
        search, end = "GET /api/search?q=hush ", "\r\nHost: kura.test\r\n\r\n"
        for request, said in ((search + "hush hush HTTP/1.1", '"GET /api/search HTTP/1.1" 400 -'),
                              (search + "hush", '"GET /api/search" 400 -'), (search + '"hush" hush', '"GET /api/search" 400 -'),
                              (search + "HTTP/1.1 hush", '"GET /api/search" 400 -'),
                              (search + "HTTP/9.0", '"GET /api/search HTTP/9.0" 505 -'),
                              ("GET /api/search?q=hush? hush", '"GET /api/search" 400 -'),
                              ("PUSH /api/search?q=hush HTTP/1.1", '"PUSH /api/search HTTP/1.1" 501 -')):
            log = io.StringIO()
            with contextlib.redirect_stderr(log), socket.create_connection(SERVER.server_address, timeout=10) as c:
                c.sendall((request + end).encode())
                while c.recv(65536):
                    pass
            self.assertIn(said, log.getvalue(), request)
            self.assertIn("code %s, message " % said.split()[-2], log.getvalue(), request)
            self.assertNotIn("hush", log.getvalue().lower(), request)

    def test_control_characters_are_escaped_in_the_log(self):
        for request, said in ((b"GET /n/a\x1b[2Jb\x7f\x9bc\\d HTTP/1.1\r\nTailscale-User-Login: owner@test\r\n\r\n",
                               'owner@test "GET /n/a\\x1b[2Jb\\x7f\\x9bc\\\\d HTTP/1.1" 404 -\n'),
                              (b"GET /\rowner@test /x HTTP/1.1\r\n\r\n", '- "GET /\\x0downer@test /x HTTP/1.1" 400 -\n'),
                              (b"GET / HTTP/1.1\r\nTailscale-User-Login: a\x1b[2Jb\r\n\r\n", 'a\\x1b[2Jb "GET / HTTP/1.1" 403 -\n')):
            log = io.StringIO()
            with contextlib.redirect_stderr(log), socket.create_connection(SERVER.server_address, timeout=10) as c:
                c.sendall(request)
                while c.recv(65536):
                    pass
            self.assertTrue(log.getvalue().endswith(said), (request, log.getvalue()))
            self.assertNotRegex(log.getvalue(), r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", request)

    def test_an_api_line_in_the_log_names_the_vaults_asked_for_and_nothing_else(self):
        for path, said in (("/api/search?q=hush&vault=work", " vault=work"), ("/api/search?q=hush&vault=all", " vault=all"),
                           ("/api/recent?vault=WORK,%20personal&vault=work", " vault=work,personal"),
                           ("/api/search?q=hush&vault=hush-1&vault=hush%0A2,work", " vault=other,work"),
                           ("/%61pi/tags?vault=work", " vault=work"),
                           ("/api/notes?urls=https://kura.test/v/work/n/Hush,https://kura.test/n/Hush", " vault=work"),
                           ("/api/notes?urls=https://kura.test/v/hush/n/X", " vault=other"),
                           ("/api/search?q=vault:work+hush", ""), ("/api/search?q=hush", ""), ("/api/search?q=x&vault=", ""),
                           ("/api/search?q=%26vault=hush&folder=vault=hush", ""), ("/search?q=hush&vault=work", "")):
            log = io.StringIO()
            with contextlib.redirect_stderr(log):
                get(path)
            line = log.getvalue()
            self.assertRegex(line, r'^owner@test "GET [^ ?]+ HTTP/1\.1" [0-9]{3} -%s\n$' % re.escape(said), path)
            self.assertNotIn("hush", line.lower(), path)


class MalformedLinkTest(unittest.TestCase):
    """A link that isn't a URL (http://[x), in a note or a request, never breaks an answer."""

    def test_in_a_note(self):
        n = kura.state.default.notes["Notes/Tea brewing.md"]
        text = ("[a](http://[bad) <http://[bad2> http://[bad3 <a href=\"https://[bad4/x\">b</a> [c](//[bad5) ![d](//[bad6) "
                "![e](http://[bad7) <img src=\"/[ok\"> [f](https://good.example/x)")
        with mock.patch.object(n, "text", text), mock.patch.object(api, "_links", {}), \
                mock.patch.object(api, "_rendered", type(api._rendered)()), mock.patch.object(api, "_rendered_size", 0):
            st, d = getj("/api/note?path=Notes/Tea%20brewing.md")
            self.assertEqual((st, [x["url"] for x in d["external_links"]]), (200, ["https://good.example/x"]))
            st, d = getj("/api/links?folder=Notes")
            self.assertEqual((st, d["total"]), (200, 2))
            with mock.patch.object(api, "SHIORI_LINKS", True):
                for path in ("/n/Notes/Tea%20brewing", "/preview/Notes/Tea%20brewing", "/f/Notes?p=Notes/Tea%20brewing"):
                    self.assertEqual(get(path)[0], 200, path)
        self.assertEqual(api.sanitize('<a href="/\\t/[x">t</a><a href="//[x">u</a>', "https://kura.test").count("</a>"), 2)

    def test_in_a_request(self):
        st, d = getj("/api/notes?urls=http://[bad,https://kura.test/n/Projects/Lantern")
        self.assertEqual((st, d["missing"], [n["slug"] for n in d["notes"]]), (200, ["http://[bad"], ["Projects/Lantern"]))
        st, h, _ = fetch("/theme?set=day", headers={"Referer": "http://[bad"})
        self.assertEqual((st, h["Location"]), (302, "/"))

    def test_in_the_request_line(self):
        for method in (b"GET", b"HEAD", b"PUT", b"POST"):
            with socket.create_connection(SERVER.server_address, timeout=10) as s:
                s.sendall(method + b" http://[bad/api/note HTTP/1.1\r\nHost: kura.test\r\n\r\n")
                self.assertIn(b" 400 ", s.makefile("rb").readline(), method)

    def test_in_a_room_setting(self):
        with mock.patch.object(api.shell, "rooms", lambda: {"niwa": "http://[bad"}):
            self.assertEqual(getj("/api/note?path=Projects/Lantern.md")[0], 200)


class UnreadableNoteTest(unittest.TestCase):
    """One bad note never stops a vault: one whose front matter can't be read is shown without it, one that can't be read is
    left out, and both are named. An index that fails is tried again, and said."""
    BAD = {"Bad/Month.md": "title: 2026-13-45", "Bad/Nested.md": "title: " + "[" * 20000 + "]" * 20000,
           "Bad/Long title.md": "title: 0x" + "f" * 5000, "Bad/Long summary.md": "summary: 0x" + "f" * 5000,
           "Bad/Half.md": 'title: "\\ud800"', "Bad/Tag.md": 'tags: ["\\ud800"]',
           "Bad/Card.md": "status: wip\nproject: 0x" + "f" * 5000}
    PATHS = ("/", "/recent", "/n/Good", "/search?q=quokka", "/api/search?q=quokka", "/feed.xml", "/api/tags", "/t/")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        sh("git", "init", "-q", "-b", "main", cwd=self.dir)
        self.commit({"Good.md": "---\ntitle: Good\n---\nA quokka. See [[Month]].\n", "Zoo/Last.md": "Another quokka.\n"})
        st = self.st = kura.State.__new__(kura.State)
        st.sites, st.sources = sites.build({"KURA_VAULTS": "personal=%s" % self.dir}, "", self.dir, "", "", "", "token")
        st.default, st.by_name = st.sites[0], {x.name: x for x in st.sites}
        st.index, st.loop_error, st.push = new_index(self), None, None
        old = kura.state, kura.shell.SITES
        self.addCleanup(lambda: (setattr(kura, "state", old[0]), setattr(kura.shell, "SITES", old[1])))
        kura.state, kura.shell.SITES = st, st.sites

    def commit(self, notes):
        for rel, text in notes.items():
            os.makedirs(os.path.dirname(os.path.join(self.dir, rel)), exist_ok=True)
            with open(os.path.join(self.dir, rel), "w") as f:
                f.write(text)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=self.dir)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x", cwd=self.dir)

    def sync(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.st.sync()
        return out.getvalue()

    def titles(self):
        return sorted(n["title"] for n in getj("/api/recent?limit=100")[1]["results"])

    def named(self, paths):
        """Both owner's answers name these notes, and the open one names none."""
        st = getj("/api/status")[1]
        self.assertEqual((st["ready"], st["error"], st["vaults"]["personal"]["skipped"]), (True, None, paths))
        self.assertEqual(getj("/api/vaults")[1]["vaults"][0]["skipped"], paths)
        self.assertNotIn("Bad/", get("/api/status", user=None)[1])
        for path in self.PATHS:
            self.assertEqual(get(path)[0], 200, path)

    def test_a_note_whose_front_matter_cannot_be_read_is_shown_without_it_and_named(self):
        for start in (True, False):
            for rel, front in self.BAD.items():
                with self.subTest(rel, start=start):
                    self.setUp()
                    if not start:
                        self.sync()
                    self.commit({rel: "---\npublish: true\n%s\n---\nWords of a note.\n" % front})
                    log = self.sync()
                    name = rel[len("Bad/"):-len(".md")]
                    self.assertEqual(self.titles(), sorted(["Good", "Last", name]))         # by its file name
                    self.assertIn("%s: its frontmatter can't be read" % rel, log)
                    self.assertNotIn("Words of a note", log)
                    self.named([rel])
                    status, note = getj("/api/note?path=" + urllib.parse.quote(rel))
                    self.assertEqual((status, note["title"], note["tags"], note["published"]), (200, name, [], False))
                    self.assertIn("Words of a note.", note["html"])
                    self.assertEqual([r["title"] for r in getj("/api/search?q=words")[1]["results"]], [name])
                    self.assertNotIn(name, self.sync())                                     # said once, not at every sync
                    self.commit({rel: "Now it reads.\n"})
                    self.sync()
                    self.assertEqual((len(self.titles()), getj("/api/status")[1]["vaults"]["personal"]["skipped"]), (3, []))

    def test_a_note_that_cannot_be_read_is_left_out_and_named(self):
        for start in (True, False):
            with self.subTest(start=start):
                self.setUp()
                if not start:
                    self.sync()
                self.commit({"Bad/Huge.md": "Words of a note.\n" + "x" * 2_100_000})
                with open(os.path.join(os.fsencode(self.dir), b"Bad", b"caf\xe9.md"), "w") as f:      # a name no link can hold
                    f.write("Words of a note.\n")
                self.commit({"Bad/Fine.md": "Beside them.\n"})
                log = self.sync()
                self.assertEqual(self.titles(), ["Fine", "Good", "Last"])
                for said in ("Bad/Huge.md: left out: ", "Bad/caf\\xe9.md: left out: "):
                    self.assertIn(said, log)
                self.assertNotIn("Words of a note", log)
                self.named(["Bad/Huge.md", "Bad/caf\\xe9.md"])
                self.assertEqual(getj("/api/search?q=words")[1]["total"], 0)
                self.assertEqual(get("/n/Bad/Huge")[0], 404)
                self.commit({"Bad/Huge.md": "Now it reads.\n"})
                self.sync()
                self.assertEqual((self.titles(), getj("/api/status")[1]["vaults"]["personal"]["skipped"]),
                                 (["Fine", "Good", "Huge", "Last"], ["Bad/caf\\xe9.md"]))

    def test_a_vault_without_a_commit_is_in_the_log(self):
        with mock.patch.object(self.st.default.checkout, "update"):
            self.assertIn("kura: sync of personal failed: no commit yet", self.sync())

    def test_a_failed_index_shows_and_is_tried_again_and_the_last_good_one_is_served(self):
        self.sync()
        self.commit({"New.md": "A third quokka.\n"})
        for broken in ((self.st.default, "tended_dates"), (self.st.index, "rebuild")):
            with mock.patch.object(*broken, side_effect=RuntimeError("no room")):
                for _ in range(2):                                       # it stays, it isn't forgotten at the next sync
                    self.sync()
                    self.assertEqual(getj("/api/status")[1]["error"], "RuntimeError: no room", broken)
                    self.assertEqual(json.loads(get("/api/status", user=None)[1])["error"], "sync failed")
                    for path in ("/", "/n/Good", "/api/search?q=quokka", "/api/tags"):
                        self.assertEqual(get(path)[0], 200, path)
        self.assertEqual(self.titles(), ["Good", "Last"])
        self.sync()                                                     # the same commit
        self.assertEqual((self.titles(), getj("/api/status")[1]["error"]), (["Good", "Last", "New"], None))


class ChangelogTest(unittest.TestCase):
    """GET/HEAD /api/changelog: the landing page's "recent deploys", open like /api/status."""

    def setUp(self):
        self.file = kura.CHANGELOG
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(setattr, kura, "CHANGELOG", self.file)

    def test_served_as_markdown_with_an_etag_and_open_to_everyone(self):
        with open(os.path.join(os.path.dirname(HERE), "app", "CHANGELOG.md"), "rb") as f:
            want = f.read()
        for user in ("owner@test", None, "stranger@test"):          # no identity needed, like /api/status
            status, body = get("/api/changelog", user=user)
            self.assertEqual(status, 200, user)
            self.assertEqual(body.encode(), want, user)
        status, headers, body = fetch("/api/changelog")
        self.assertEqual(headers["Content-Type"], "text/markdown; charset=utf-8")
        self.assertTrue(headers["ETag"].startswith('"'))
        self.assertIn("## ", body)

    def test_a_matching_etag_is_a_304_and_head_has_no_body(self):
        _, headers, _ = fetch("/api/changelog")
        status, h2, body = fetch("/api/changelog", headers={"If-None-Match": headers["ETag"]})
        self.assertEqual((status, body), (304, ""))
        self.assertEqual(h2["ETag"], headers["ETag"])
        self.assertEqual(fetch("/api/changelog", headers={"If-None-Match": '"other"'})[0], 200)
        req = urllib.request.Request(BASE + "/api/changelog", method="HEAD", headers={"Tailscale-User-Login": "owner@test"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual((r.status, r.read(), r.headers["ETag"]), (200, b"", headers["ETag"]))

    def test_without_the_file_it_is_a_404_and_a_long_file_is_cut_at_a_whole_line(self):
        kura.CHANGELOG = os.path.join(self.tmp, "CHANGELOG.md")
        status, headers, body = fetch("/api/changelog")
        self.assertEqual((status, headers["Content-Type"]), (404, "text/plain; charset=utf-8"))
        with open(kura.CHANGELOG, "w") as f:
            f.write("".join("## 0.%d.0\n- a line of the changelog\n\n" % i for i in range(4000)))
        status, headers, body = fetch("/api/changelog")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(body.encode()), 64 * 1024)
        self.assertTrue(body.endswith("\n"))
        self.assertTrue(body.startswith("## 0.0.0\n"))


SID = "mhs_" + "A" * 43                     # a sign-in id the fake helper knows (the browser's machiya_sso cookie)
SID_APP = "mhs_" + "P" * 43                 # an app's sign-in id (Shiori), the owner's
SID_OTHER = "mhs_" + "B" * 43               # a Nogon account that isn't the owner's
SID_STRANGER = "mhs_" + "C" * 43            # one the helper has never seen
NOGON_TOKEN = "owner-token-for-tests"
ROOM_TOKEN = "mht_" + "T" * 43              # a room token: a script's or an agent's


class FakeHelper:
    """nogon-login's /v1/check, /healthz and /v1/signout, as nogonauth.NogonAuth's `fetch`."""
    ROOM = None                             # the room a room session (mhr_) belongs to

    def __init__(self):
        self.sessions = {SID: "owner", SID_OTHER: "someone", SID_APP: "owner", ROOM_TOKEN: "owner"}
        self.tokens = {NOGON_TOKEN: "owner"}
        self.down = False
        self.calls = []
        self.rev, self.prefs = 3, {"theme": "night", "palette": "nord", "text_size": "large"}   # the owner's account

    def __call__(self, method, path, headers, timeout, data=None):
        self.calls.append((method, path, dict(headers or {})))
        if self.down:
            raise OSError("helper is down")
        if path == "/healthz":
            return 200, b"{}"
        sid = headers.get("X-Machiya-Session", "")
        who = self.sessions.get(sid) or self.tokens.get(headers.get("X-Access-Token", ""))
        if path == "/v1/check":
            kind = "hister-token" if not sid else {"mhr_": "room", "mht_": "token"}.get(sid[:4]) or ("app" if sid == SID_APP else "browser")
            return (200, json.dumps({"username": who, "user_id": 7, "kind": kind, "room": self.ROOM, "prefs": self.prefs if who == "owner" else {}}).encode()) \
                if who else (401, b"{}")
        if path == "/v1/prefs":
            if not who:
                return 401, b"{}"
            if method == "PUT":
                for k, v in json.loads(data)["prefs"].items():
                    if v is None:
                        self.prefs.pop(k, None)
                    else:
                        self.prefs[k] = v
                self.rev += 1
            elif headers.get("If-None-Match") == '"%d"' % self.rev:
                return 304, b""
            return 200, json.dumps({"v": 1, "rev": self.rev, "prefs": self.prefs, "updated": {k: 1 for k in self.prefs}}).encode()
        if path == "/v1/signout":
            self.sessions.pop(headers.get("X-Machiya-Session", ""), None)
            return 204, b""
        return 404, b"{}"


class NogonModeTest(unittest.TestCase):
    """KURA_AUTH=nogon with no Tailscale fallback (the gate-0 checks for a `none` room). Off by default: every other test
    here runs without it."""
    SIGNIN = "https://nogon.test/machiya/signin"

    def setUp(self):
        self.helper = FakeHelper()
        old = (kura.NOGON, kura.ORIGINS, kura.shell.SIGNIN, kura.AUTH)
        kura.AUTH = "nogon"
        kura.NOGON = nogonauth.NogonAuth("kura", self.SIGNIN, ["owner"], "https://kura.test", "http://helper.test",
                                            fallback="none", fetch=self.helper)
        kura.ORIGINS, kura.shell.SIGNIN = ("https://kura.test",), True
        self.addCleanup(lambda: (setattr(kura, "NOGON", old[0]), setattr(kura, "ORIGINS", old[1]),
                                 setattr(kura.shell, "SIGNIN", old[2]),
                                 setattr(kura, "AUTH", old[3])))

    def call(self, path, headers=None, method="GET", body=None, tailscale=True):
        """(status, headers, body): no redirects followed; by default with the owner's Tailscale login, which must open nothing."""
        h = {"Tailscale-User-Login": "owner@test"} if tailscale else {}
        h.update(headers or {})
        req = urllib.request.Request(BASE + path, headers=h, method=method, data=body)
        try:
            with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as r:
                return r.status, r.headers, r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    def cookie(self, sid=SID):
        return {"Cookie": "machiya_sso=%s" % sid}

    def test_signed_out_a_page_goes_to_the_helper_and_an_api_call_gets_401_json(self):
        status, headers, _ = self.call("/n/Notes/Tea%20brewing")
        self.assertEqual(status, 302)                                   # the Tailscale login opens nothing
        self.assertRegex(headers["Location"], "^" + re.escape(self.SIGNIN + "?return=https%3A%2F%2Fkura.test%2Fn%2FNotes%2FTea%2520brewing&state=") + "[A-Za-z0-9_-]{43}$")
        cookies = " ".join(headers.get_all("Set-Cookie"))
        self.assertIn("__Host-machiya_sso_kura_try=1", cookies)         # the room's own host-only loop guard and trip nonce
        self.assertIn("__Host-machiya_sso_kura_state=", cookies)
        self.assertNotIn("Domain=", cookies)
        self.assertEqual(headers["Cache-Control"], "no-store")
        # the loop guard: the trip didn't stick, so a page with a link, not another redirect
        status, headers, body = self.call("/", headers={"Cookie": "__Host-machiya_sso_kura_try=1"})
        self.assertEqual(status, 401)
        self.assertIn(self.SIGNIN, body)
        self.assertNotIn("Work Notes", body)                            # nothing about the vaults to a stranger
        for path in ("/api/search?q=tea", "/api/vaults", "/api/note?path=Notes/Tea%20brewing.md", "/feed.xml"):
            status, headers, body = self.call(path)
            self.assertEqual(status, 401, path)
            self.assertNotIn("Location", headers)
            if path.startswith("/api/"):
                out = json.loads(body)
                self.assertEqual(out["error"], "sign in")
                self.assertTrue(out["signin"].startswith(self.SIGNIN + "?return=https%3A%2F%2Fkura.test%2Fapi%2F"), path)
        self.assertEqual(self.call("/api/search?q=tea", tailscale=False)[0], 401)
        self.assertEqual(self.call("/api/prefs", method="PUT", body=b"{}", headers={"Content-Length": "2"})[0], 401)

    def test_a_nogon_session_a_token_and_an_app_id_open_it_and_only_a_token_has_no_private_vault(self):
        every, open_ones = ["personal", "work"], ["personal"]
        for headers, vaults in ((self.cookie(), every), ({"Authorization": "Bearer " + SID}, every),
                                ({"X-Access-Token": NOGON_TOKEN}, open_ones), ({"Authorization": "Bearer " + NOGON_TOKEN}, open_ones),
                                ({"Authorization": "Bearer " + ROOM_TOKEN}, open_ones)):
            self.assertEqual(self.call("/", headers=headers, tailscale=False)[0], 200, headers)
            status, _, body = self.call("/api/vaults", headers=headers)
            self.assertEqual(status, 200, headers)
            self.assertEqual([v["name"] for v in json.loads(body)["vaults"]], vaults, headers)
            self.assertEqual(self.call("/api/search?q=tea", headers=headers)[0], 200, headers)
        status, _, body = self.call("/", headers=self.cookie())
        self.assertIn('<meta name="machiya-signin" content="/signout">', body)    # a Sign Out row; a 401 goes to sign-in

    def test_a_present_but_invalid_credential_is_never_passed_over(self):
        for headers in ({"X-Access-Token": "wrong-token"}, {"Authorization": "Bearer wrong-token"}, self.cookie(SID_STRANGER),
                        {"X-Access-Token": NOGON_TOKEN, "Cookie": "machiya_sso=" + SID_STRANGER}, {"Authorization": "Bearer mch_x"}):
            status, _, _ = self.call("/api/search?q=tea", headers=headers)
            expect = 200 if headers.get("X-Access-Token") == NOGON_TOKEN else 401      # the token comes first
            self.assertEqual(status, expect, headers)
        _, headers, _ = self.call("/", headers=self.cookie(SID_STRANGER))
        self.assertIn("machiya_sso=;", " ".join(headers.get_all("Set-Cookie")))       # a stale cookie is cleared

    def test_a_wrong_token_is_a_401_on_a_page_too_and_never_a_redirect(self):
        for headers in ({"X-Access-Token": "nope"}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer " + SID_STRANGER},
                        {"X-Access-Token": "nope", "Cookie": "machiya_sso=" + SID}):      # the explicit one is checked first
            for path in ("/", "/n/Notes/Tea%20brewing", "/v/work/", "/api/search?q=tea"):
                status, h, body = self.call(path, headers=headers)
                self.assertEqual(status, 401, (path, headers))
                self.assertNotIn("Location", h, (path, headers))
                self.assertNotIn("_try=", " ".join(h.get_all("Set-Cookie") or []), (path, headers))   # no loop guard: nothing was redirected
                self.assertEqual(json.loads(body)["error"], "sign in", (path, headers))
                self.assertNotIn("Zebrafish", body)
        status, h, _ = self.call("/n/Notes/Tea%20brewing", headers={"Cookie": "machiya_sso=" + SID_STRANGER})
        self.assertEqual(status, 302)                                      # a browser's stale cookie still goes to sign-in

    def test_preferences_are_the_accounts_forwarded_with_the_callers_own_credential(self):
        status, h, body = self.call("/api/prefs", headers=self.cookie(), tailscale=False)
        self.assertEqual(status, 200)
        out = json.loads(body)
        self.assertEqual((out["v"], out["rev"], out["prefs"]["palette"]), (1, 3, "nord"))
        self.assertEqual(h["Cache-Control"], "no-store")
        sent = [c for c in self.helper.calls if c[1] == "/v1/prefs"][-1]
        self.assertEqual(sent[2]["X-Machiya-Session"], SID)                      # the caller's credential, never a user id
        self.assertNotIn("user", " ".join(k.lower() for k in sent[2] if k != "X-Machiya-Session"))
        self.assertEqual(self.call("/api/prefs", headers=dict(self.cookie(), **{"If-None-Match": h["ETag"]}))[0], 304)
        put = json.dumps({"prefs": {"text_size": "xlarge"}}).encode()
        base = {"Content-Type": "application/json", "Content-Length": str(len(put))}
        self.assertEqual(self.call("/api/prefs", method="PUT", body=put, headers=dict(base, **self.cookie()))[0], 403)   # no Origin
        self.assertEqual(self.call("/api/prefs", method="PUT", body=put,
                                   headers=dict(base, Origin="https://evil.test", **self.cookie()))[0], 403)
        self.assertEqual(self.helper.prefs["text_size"], "large")
        status, _, body = self.call("/api/prefs", method="PUT", body=put, headers=dict(base, Origin="https://kura.test", **self.cookie()))
        self.assertEqual((status, json.loads(body)["prefs"]["text_size"], self.helper.prefs["text_size"]), (200, "xlarge", "xlarge"))
        put2 = json.dumps({"prefs": {"theme": "day"}}).encode()
        status, _, body = self.call("/api/prefs", method="PUT", body=put2,
                                    headers={"Content-Type": "application/json", "Content-Length": str(len(put2)),
                                             "X-Access-Token": NOGON_TOKEN})
        self.assertEqual((status, self.helper.prefs["theme"]), (200, "day"))          # a client with the token needs no Origin
        self.assertEqual([c for c in self.helper.calls if c[1] == "/v1/prefs"][-1][2]["X-Access-Token"], NOGON_TOKEN)
        self.assertEqual(self.call("/api/prefs", tailscale=True)[0], 401)             # signed out: no account for a Tailscale login
        self.assertEqual(self.call("/api/prefs", headers=self.cookie(SID_OTHER))[0], 403)
        self.helper.down = True
        kura.NOGON.cache.clear()
        self.assertEqual(self.call("/api/prefs", headers=self.cookie())[0], 503)
        self.helper.down = False

    def test_a_fresh_browser_is_drawn_in_the_accounts_settings_and_a_cookie_wins(self):
        _, _, body = self.call("/", headers=self.cookie(), tailscale=False)
        self.assertRegex(body, r'<body class="[^"]*theme-night')
        self.assertIn('data-text="large"', body)
        _, _, body = self.call("/", headers=dict(self.cookie(), Cookie="machiya_sso=%s; machiya_theme=day; machiya_textSize=small" % SID))
        self.assertRegex(body, r'<body class="[^"]*theme-day')
        self.assertIn('data-text="small"', body)

    def test_settings_name_the_account_and_have_a_sign_out(self):
        _, _, body = self.call("/settings", headers=self.cookie(), tailscale=False)
        self.assertIn('data-prefs-state="account"', body)
        self.assertIn("Saved to your account.", body)
        self.assertIn('<form class="item" method="post" action="/signout"><span>Signed in as owner</span>', body)
        self.assertEqual(re.findall(r"<h2 id=\"[a-z-]+\">([^<]+)</h2>", body), ["Appearance", "Reading", "Rooms", "Account", "About"])
        _, _, body = self.call("/settings", headers={"X-Access-Token": NOGON_TOKEN}, tailscale=False)
        self.assertIn('data-prefs-state="account"', body)
        self.assertNotIn("action=\"/signout\"", body)                                  # a token has nothing to sign out of

    def test_the_open_status_names_no_vault(self):
        for headers, ts in ((None, False), (None, True), (self.cookie(SID_OTHER), False), ({"X-Access-Token": "nope"}, False)):
            status, _, body = self.call("/api/status", headers=headers, tailscale=ts)
            self.assertEqual(status, 200, headers)
            out = json.loads(body)
            self.assertNotIn("vaults", out)
            self.assertEqual(out["vault_count"], 1)                         # a private vault isn't counted
            for name in ("work", "personal", "Work Notes"):
                self.assertNotIn(name, body, headers)
            self.assertEqual((out["ready"], out["auth"]), (True, "nogon"))
        out = json.loads(self.call("/api/status", headers=self.cookie(), tailscale=False)[2])
        self.assertEqual(sorted(out["vaults"]), ["personal", "work"])       # the signed-in owner gets the detail
        self.assertEqual(self.call("/api/changelog", tailscale=False)[0], 200)

    def test_a_nogon_account_that_is_not_the_owners_is_403(self):
        for path in ("/", "/api/search?q=tea", "/api/vaults"):
            status, _, body = self.call(path, headers=self.cookie(SID_OTHER))
            self.assertEqual(status, 403, path)
            self.assertNotIn("Zebrafish", body)
        status, _, body = self.call("/api/status", headers=self.cookie(SID_OTHER))
        self.assertNotIn('"repo"', body)                                  # and no more than a stranger of /api/status

    def test_a_helper_that_is_down_is_a_503_for_everyone_with_no_fallback(self):
        self.helper.down = True
        for headers, ts in ((None, True), (self.cookie(SID_STRANGER), True), ({"X-Access-Token": "t"}, False)):
            status, _, body = self.call("/", headers=headers, tailscale=ts)
            self.assertEqual(status, 503, headers)
            self.assertNotIn("Zebrafish", body)
            status, _, body = self.call("/api/search?q=tea", headers=headers, tailscale=ts)
            self.assertEqual((status, json.loads(body)["error"]), (503, "sign-in is unavailable"), headers)
        self.helper.down = False
        kura.NOGON.cache.clear()
        kura.NOGON.health = (None, True)
        self.assertEqual(self.call("/", headers=self.cookie())[0], 200)           # and back when it answers again

    def test_status_and_changelog_stay_open_and_status_names_the_mode(self):
        self.helper.down = True
        for path in ("/api/status", "/api/changelog"):
            status, _, body = self.call(path, tailscale=False)
            self.assertEqual(status, 200, path)
        status, _, body = self.call("/api/status", tailscale=False)
        out = json.loads(body)
        self.assertEqual((out["auth"], out["ready"]), ("nogon", True))
        self.assertNotIn("repo", out)                                     # the open view carries no configuration
        self.helper.down = False
        out = json.loads(self.call("/api/status", headers=self.cookie(), tailscale=False)[2])
        self.assertIn("repo", out)                                        # the signed-in owner gets the full answer
        self.assertEqual(self.helper.calls and [c for c in self.helper.calls if c[1] == "/v1/check"][-1][2]["X-Machiya-Session"], SID)

    def test_sign_out_is_same_origin_only_ends_the_session_and_lands_on_a_page_for_strangers(self):
        status, headers, _ = self.call("/signout", method="POST", body=b"", headers=dict(self.cookie(), Origin="https://evil.test",
                                                                                        **{"Content-Length": "0"}))
        self.assertEqual(status, 403)
        self.assertNotIn("/v1/signout", [c[1] for c in self.helper.calls])
        status, headers, _ = self.call("/signout", method="POST", body=b"", headers=dict(self.cookie(), Origin="https://kura.test",
                                                                                        **{"Content-Length": "0"}))
        self.assertEqual((status, headers["Location"]), (303, "/signed-out"))
        self.assertIn("machiya_sso=;", " ".join(headers.get_all("Set-Cookie")))
        self.assertIn(("POST", "/v1/signout"), [c[:2] for c in self.helper.calls])
        self.assertEqual(self.call("/api/search?q=tea", headers=self.cookie())[0], 401)        # signed out everywhere
        status, _, body = self.call("/signed-out", tailscale=False)                           # no credential needed
        self.assertEqual(status, 200)
        self.assertIn("signed out", body.lower())
        self.assertNotIn("Work Notes", body)
        self.assertEqual(self.call("/signin", method="POST", body=b"", headers={"Content-Length": "0"})[0], 404)   # no identity file
        self.assertEqual(self.call("/n/Notes/Tea%20brewing", method="POST", body=b"", headers={"Content-Length": "0"})[0], 405)

    def test_the_shared_stylesheet_loads_signed_out_and_kuras_own_files_do_not(self):
        self.assertEqual(self.call("/static/machiya.css", tailscale=False)[0], 200)        # the sign-in page needs it
        self.assertEqual(self.call("/static/machiya.js", tailscale=False)[0], 200)
        self.assertEqual(self.call("/static/kura.css", tailscale=False)[0], 401)
        self.assertEqual(self.call("/manifest.webmanifest", tailscale=False)[0], 401)

    def test_nothing_changes_without_the_mode(self):
        kura.NOGON = None
        kura.shell.SIGNIN = False
        _, _, body = self.call("/", tailscale=True)
        self.assertNotIn("machiya-signin", body)
        self.assertEqual(self.call("/api/status", tailscale=False)[0], 200)
        self.assertEqual(self.call("/api/search?q=tea", tailscale=False)[0], 403)          # the old gate, as before

    def test_start_up_settings(self):
        env = {"KURA_AUTH": "nogon", "KURA_AUTH_URL": "http://helper:8081", "KURA_AUTH_SIGNIN_URL": self.SIGNIN,
               "KURA_NOGON_USERS": "owner", "KURA_PUBLIC_URL": "https://kura.test"}
        old = kura.AUTH
        self.addCleanup(setattr, kura, "AUTH", old)
        kura.AUTH = "tailscale"
        self.assertIsNone(kura.nogon_auth(env, "0.0.0.0", True))                          # inert unless asked for
        kura.AUTH = "nogon"
        auth = kura.nogon_auth(env, "0.0.0.0", True)
        self.assertEqual((auth.fallback, sorted(auth.users)), ("none", ["owner"]))
        auth = kura.nogon_auth(dict(env, KURA_AUTH_ACCEPT_ORIGINS="https://shiori-hosted.test, https://kura.test"), "0.0.0.0", True)
        self.assertEqual(auth.audiences, ["https://kura.test", "https://shiori-hosted.test"])   # the hosted pages' room sessions
        with self.assertRaises(SystemExit):
            kura.nogon_auth(dict(env, KURA_AUTH_ACCEPT_ORIGINS="https://x.test/path"), "0.0.0.0", True)
        auth = kura.nogon_auth(dict(env, KURA_AUTH_FALLBACK=" Tailscale ", KURA_USERS="owner@test"), "127.0.0.1", True)
        self.assertEqual((auth.fallback, sorted(auth.fallback_users)), ("tailscale", ["owner@test"]))   # now allowed
        for flags in ({}, {"KURA_BIND_BEHIND_PROXY": "1"}):                                   # a non-loopback bind names the proxy
            with self.assertRaises(SystemExit, msg=flags):
                kura.nogon_auth(dict(env, KURA_AUTH_FALLBACK="tailscale", KURA_USERS="owner@test", **flags), "0.0.0.0", True)
        auth = kura.nogon_auth(dict(env, KURA_AUTH_FALLBACK="tailscale", KURA_USERS="owner@test",
                                     KURA_TRUSTED_PROXIES="192.0.2.10/32"), "0.0.0.0", True)
        self.assertEqual(auth.fallback, "tailscale")
        for bad in ({"KURA_AUTH_FALLBACK": "grace"}, {"KURA_USERS": "*", "KURA_AUTH_FALLBACK": "tailscale"},
                    {"KURA_PUBLIC_URL": ""}, {"KURA_NOGON_USERS": ""},
                    {"KURA_NOGON_USERS": "*"}, {"KURA_AUTH_URL": ""}, {"KURA_AUTH_SIGNIN_URL": ""}):
            with self.assertRaises(SystemExit, msg=bad):
                kura.nogon_auth(dict(env, **bad), "0.0.0.0", True)
        with self.assertRaises(SystemExit):
            kura.auth_mode("nogon", "/etc/identity.toml")                                 # not combined with the file yet
        self.assertEqual(kura.auth_mode(" Nogon ", ""), "nogon")

    def test_the_old_hister_names_stop_kura_naming_the_new_ones(self):
        """0.17.0, the rename's stage 3: KURA_AUTH=hister and the KURA_HISTER_* settings are no longer read. Set on
        their own they stop Kura, naming what to use instead; beside their new twin they are ignored."""
        with self.assertRaises(SystemExit) as cm:
            kura.auth_mode("hister", "")
        self.assertIn("KURA_AUTH=nogon", str(cm.exception.code))
        env = {"KURA_AUTH": "nogon", "KURA_AUTH_URL": "http://helper:8081", "KURA_AUTH_SIGNIN_URL": self.SIGNIN,
               "KURA_HISTER_USERS": "owner", "KURA_PUBLIC_URL": "https://kura.test"}
        old = kura.AUTH
        self.addCleanup(setattr, kura, "AUTH", old)
        kura.AUTH = "nogon"
        with self.assertRaises(SystemExit) as cm:
            kura.nogon_auth(env, "0.0.0.0", True)
        self.assertIn("KURA_NOGON_USERS", str(cm.exception.code))
        with contextlib.redirect_stderr(io.StringIO()):                                  # beside the new name: ignored
            self.assertEqual(sorted(kura.nogon_auth(dict(env, KURA_NOGON_USERS="owner2"), "0.0.0.0", True).users), ["owner2"])
        with self.assertRaises(SystemExit) as cm:
            with mock.patch.dict(os.environ, {"KURA_HISTER_URL": "http://h:1"}):
                kura.nogon_setting("KURA_NOGON_URL")
        self.assertIn("KURA_NOGON_URL", str(cm.exception.code))
        with contextlib.redirect_stderr(io.StringIO()):
            with mock.patch.dict(os.environ, {"KURA_HISTER_URL": "http://h:1", "KURA_NOGON_URL": ""}):
                self.assertEqual(kura.nogon_setting("KURA_NOGON_URL"), "")              # a set new name wins, even empty
        with mock.patch.dict(os.environ, {"KURA_NOGON_TOKEN_FILE": "/t"}):
            self.assertEqual(kura.nogon_setting("KURA_NOGON_TOKEN_FILE"), "/t")


class NogonFallbackTest(NogonModeTest):
    """KURA_AUTH=nogon with KURA_AUTH_FALLBACK=tailscale: only when nobody answers (the helper or Nogon is down), a
    Tailscale login listed in KURA_USERS is admitted as the owner, with a banner. A signed-out visitor still goes to the
    sign-in, and a login that isn't listed never gets in."""

    def setUp(self):
        super().setUp()
        kura.NOGON = nogonauth.NogonAuth("kura", self.SIGNIN, ["owner"], "https://kura.test", "http://helper.test",
                                            fallback="tailscale", fallback_users=["owner@test"], fetch=self.helper)

    # the `none` room's own checks (a Tailscale login opens nothing, a helper that is down is a 503) don't apply here
    test_signed_out_a_page_goes_to_the_helper_and_an_api_call_gets_401_json = None
    test_a_helper_that_is_down_is_a_503_for_everyone_with_no_fallback = None
    test_start_up_settings = None

    def test_a_helper_that_is_down_lets_the_listed_login_in_with_a_banner(self):
        self.helper.down = True
        status, headers, body = self.call("/")
        self.assertEqual(status, 200)
        self.assertIn('class="machiya-banner"', body)
        self.assertEqual(body.count('class="machiya-banner"'), 1)                # once, right after the first <main …> tag
        self.assertRegex(body, r'<main[^>]*><[^>]*class="machiya-banner"')
        self.assertIn("Signed in through the tailnet: sign-in is unavailable", body)
        status, _, body = self.call("/api/search?q=tea")                    # the API answers, with no banner to carry
        self.assertEqual(status, 200)
        self.assertIn("results", json.loads(body))
        status, _, body = self.call("/settings")
        self.assertEqual(status, 200)
        self.assertIn('data-prefs-state="unavailable"', body)

    def test_the_peer_address_reaches_vaultkits_own_proxy_check(self):          # v0.29: NOGON.resolve(client=…)
        """With trusted proxies set on the sign-in check and a peer that isn't one of them (the test client is 127.0.0.1),
        vaultkit itself refuses the Tailscale fallback, even though Kura's own header stripping is off here."""
        self.helper.down = True
        kura.NOGON = nogonauth.NogonAuth("kura", self.SIGNIN, ["owner"], "https://kura.test", "http://helper.test",
                                            fallback="tailscale", fallback_users=["owner@test"], fetch=self.helper,
                                            trusted=kura.trusted_proxies("192.0.2.10/32"))
        status, _, body = self.call("/")
        self.assertNotEqual(status, 200)
        self.assertNotIn("Recently Changed", body)
        kura.NOGON = nogonauth.NogonAuth("kura", self.SIGNIN, ["owner"], "https://kura.test", "http://helper.test",
                                            fallback="tailscale", fallback_users=["owner@test"], fetch=self.helper,
                                            trusted=kura.trusted_proxies("127.0.0.1"))
        self.assertEqual(self.call("/")[0], 200)                                # the listed peer is believed

    def test_the_fallback_is_for_a_browser_not_for_a_token_or_an_app(self):
        self.helper.down = True
        for headers in ({"X-Access-Token": NOGON_TOKEN}, {"Authorization": "Bearer " + ROOM_TOKEN}, {"Authorization": "Bearer " + SID_APP},
                        self.cookie(SID_APP)):
            for path in ("/", "/v/work/n/Lantern", "/api/vaults"):
                status, _, body = self.call(path, headers=headers)              # with the listed Tailscale login too
                self.assertEqual(status, 503, (path, headers))
                self.assertNotIn("work", body, (path, headers))
        self.assertEqual(self.call("/", headers={"Cookie": "__Host-machiya_sso_kura=mhr_" + "R" * 43})[0], 200)

    def test_a_login_that_is_not_listed_or_no_login_gets_nothing(self):
        self.helper.down = True
        status, _, body = self.call("/", headers={"Tailscale-User-Login": "stranger@test"})
        self.assertEqual(status, 403)
        self.assertNotIn("Zebrafish", body)
        self.assertEqual(self.call("/api/search?q=tea", headers={"Tailscale-User-Login": "stranger@test"})[0], 403)
        self.assertEqual(self.call("/", tailscale=False)[0], 503)         # nobody answers and nobody identified: refused
        self.assertEqual(self.call("/api/search?q=tea", tailscale=False)[0], 503)

    def test_a_signed_out_visitor_is_never_let_in_by_the_fallback(self):
        status, headers, _ = self.call("/n/Notes/Tea%20brewing")           # the helper answers: signed out, not down
        self.assertEqual(status, 302)
        self.assertTrue(headers["Location"].startswith(self.SIGNIN))
        self.assertEqual(self.call("/api/search?q=tea")[0], 401)

    def test_with_the_helper_up_a_signed_in_owner_sees_no_banner(self):
        status, _, body = self.call("/", headers=self.cookie())
        self.assertEqual(status, 200)
        self.assertNotIn("machiya-banner", body)

    def test_an_untrusted_peers_login_is_dropped_and_a_trusted_peers_counts(self):
        """KURA_TRUSTED_PROXIES: the test client is 127.0.0.1. Listed, its Tailscale login counts; another address is
        listed, it is anonymous, however the login reads."""
        self.helper.down = True
        with mock.patch.object(kura, "TRUSTED_PROXIES", kura.trusted_proxies("192.0.2.10/32")):
            status, _, body = self.call("/")
            self.assertEqual(status, 503)                                  # nobody identified: the header was dropped
            self.assertNotIn("Zebrafish", body)
            self.assertEqual(self.call("/api/search?q=tea")[0], 503)
        with mock.patch.object(kura, "TRUSTED_PROXIES", kura.trusted_proxies("127.0.0.0/8")):
            status, _, body = self.call("/")
            self.assertEqual(status, 200)
            self.assertIn("machiya-banner", body)
        with mock.patch.object(kura, "TRUSTED_PROXIES", kura.trusted_proxies("192.0.2.10/32")):
            self.assertEqual(self.call("/api/status", tailscale=False)[0], 200)   # status and the others stay open

    def test_the_fallback_is_off_in_the_none_room_and_status_stays_open(self):
        kura.NOGON = nogonauth.NogonAuth("kura", self.SIGNIN, ["owner"], "https://kura.test", "http://helper.test",
                                            fallback="none", fetch=self.helper)
        self.helper.down = True
        self.assertEqual(self.call("/")[0], 503)                           # fallback none: the listed login opens nothing
        self.assertEqual(self.call("/api/status", tailscale=False)[0], 200)


class TokenVaultsTest(unittest.TestCase):
    """KURA_AUTH=nogon, through vaultkit's own resolve with a fake helper: a token reads the default and the shared
    vaults, and a private vault answers it exactly like one that doesn't exist, on every path. The owner's browser,
    Shiori's apps and the Tailscale fallback keep every vault; signed out, nobody reads anything."""
    VAULTS = "personal=%s#personal, team+shared:Team=%s#team" % (REPO, REPO)
    TOKEN = {"Authorization": "Bearer " + ROOM_TOKEN}
    PATHS = ["/", "/recent", "/t/", "/t/topic/client", "/f/", "/f/Runbooks", "/settings", "/offline", "/sw.js",
             "/manifest.webmanifest", "/feed.xml", "/feed.xml?q=zebrafish", "/feed.xml?q=vault:work", "/search",
             "/search?q=zebrafish", "/search?q=zebrafish&vaults=all", "/search?q=lantern&vaults=all",
             "/search?q=vault:work+lantern&vaults=all", "/n/Projects/Lantern", "/n/Runbooks/Zebrafish%20deploy",
             "/preview/Lantern", "/a/wpic.png", "/v/team/", "/v/team/search?q=lantern&vaults=all", "/v/team/n/Lantern",
             "/v/work", "/v/work/", "/v/work/recent", "/v/work/t/topic/client", "/v/work/f/Runbooks", "/v/work/n/Lantern",
             "/v/work/n/Runbooks/Zebrafish%20deploy", "/v/work/n/Nope", "/v/work/preview/Lantern", "/v/work/a/wpic.png",
             "/v/work/search?q=zebrafish", "/v/work/feed.xml", "//v/work/n/Lantern", "/%76/work/n/Lantern", "/V/work/",
             "/api/vaults", "/api/offline", "/api/recent", "/api/recent?vault=all&limit=100", "/api/recent?vault=work",
             "/api/search?q=zebrafish", "/api/search?q=zebrafish&vault=all", "/api/search?q=zebrafish&vault=work",
             "/api/search?q=vault:work+lantern&vault=all", "/api/search?q=lantern&vault=all&sort=changed",
             "/api/search?q=x&vault=personal,work", "/api/search?q=x&vault=WORK", "/api/search?q=x&vault=work,all",
             "/api/tags?vault=work", "/api/tags?vault=work,personal", "/api/folders?vault=work", "/api/links?vault=work&folder=Runbooks",
             "/api/note?vault=work&path=Lantern.md", "/api/note?path=Runbooks/Zebrafish%20deploy.md",
             "/api/notes?vault=work&paths=Lantern.md",
             "/api/notes?urls=https://kura.test/v/work/n/Lantern,https://kura.test/%2576/work/n/Lantern",
             "/api/nope?vault=work", "/api/status"]

    def setUp(self):
        self.helper = FakeHelper()
        old = kura.AUTH, kura.NOGON, kura.ORIGINS, kura.shell.SIGNIN, kura.state, kura.shell.SITES
        self.addCleanup(lambda: self.put(*old))
        self.full = self.state(self.VAULTS + ", work:Work Notes=%s#work" % REPO)
        self.without = self.state(self.VAULTS)
        self.put("nogon", self.auth("tailscale"), ("https://kura.test",), True, self.full, self.full.sites)

    @staticmethod
    def put(auth, nogon, origins, signin, state, shown):
        kura.AUTH, kura.NOGON, kura.ORIGINS, kura.shell.SIGNIN = auth, nogon, origins, signin
        kura.state, kura.shell.SITES = state, shown

    def auth(self, fallback, url="http://helper.test"):
        return nogonauth.NogonAuth("kura", NogonModeTest.SIGNIN, ["owner"], "https://kura.test", url, fallback=fallback,
                                   fallback_users=["owner@test"] if fallback == "tailscale" else (), fetch=self.helper)

    def state(self, vaults):
        st = kura.State.__new__(kura.State)
        st.sites, st.sources = sites.build({"KURA_VAULTS": vaults}, "", REPO, "personal", "", "", "token")
        st.default, st.by_name = st.sites[0], {x.name: x for x in st.sites}
        st.index, st.loop_error, st.push = new_index(self), None, None
        with contextlib.redirect_stdout(io.StringIO()):
            st.sync()
        return st

    def use(self, st):
        kura.state, kura.shell.SITES = st, st.sites

    def ask(self, path, headers):
        """What a client can compare: the status, the headers that vary, and the body without its clock."""
        status, h, body = as_(path, **headers)
        body = re.sub(r'"(took_ms|synced_at)": \d+', r'"\1": 0', body)
        body = re.sub(r"synced (\w+) (just now|\d+ \w+ ago)", r"synced \1", body)
        return status, {k: h[k] for k in ("Content-Type", "Cache-Control", "Location", "Vary")}, body

    def same(self, paths):
        """Every path answers the token as it would in a Kura that has no private vault."""
        got = {}
        for st in (self.full, self.without):
            self.use(st)
            got[st] = [self.ask(p, self.TOKEN) for p in paths]
        self.use(self.full)
        for path, a, b in zip(paths, got[self.full], got[self.without]):
            self.assertEqual(a, b, path)
        return got[self.full]

    def test_a_private_vault_answers_a_token_like_one_that_does_not_exist(self):
        for path, (status, _, body) in zip(self.PATHS, self.same(self.PATHS)):
            self.assertNotIn("Work Notes", body, path)
            self.assertNotIn("Zebrafish runbook", body, path)
            self.assertNotIn(status, (401, 500, 503), path)
        self.assertEqual([v["name"] for v in json.loads(self.ask("/api/vaults", self.TOKEN)[2])["vaults"]], ["personal", "team"])
        self.assertEqual(json.loads(self.ask("/api/search?q=okapi&vault=team", self.TOKEN)[2])["total"], 2)    # shared: read

    def test_a_vaults_address_without_its_slash_goes_to_the_one_with_it(self):
        browser = {"Cookie": "machiya_sso=" + SID}
        for headers, path, to, cache in ((browser, "/v/work", "/v/work/", "no-store"),              # private
                                         (browser, "/v/work?p=Lantern&x=a%20b", "/v/work/?p=Lantern&x=a%20b", "no-store"),
                                         (browser, "/%76/work", "/v/work/", "no-store"), (browser, "//v/work", "/v/work/", "no-store"),
                                         (browser, "/v/team?p=Lantern", "/v/team/?p=Lantern", None),    # shared
                                         (self.TOKEN, "/v/team", "/v/team/", None),
                                         (browser, "/v/personal?p=x", "/?p=x", None),                  # the default: its own address
                                         (self.TOKEN, "/v/personal", "/", None)):
            status, h, body = self.ask(path, headers)
            self.assertEqual((status, h["Location"], h["Cache-Control"], body), (301, to, cache, ""), path)
        self.assertEqual(self.ask("/v/work/", browser)[0], 200)
        for path in ("/v/work", "/v/work?p=Lantern"):                                              # a token: no such vault
            (status, h, body), = self.same([path])
            self.assertEqual((status, h["Location"], h["Cache-Control"]), (404, None, "no-store"), path)
            self.assertEqual(body.replace("/v/work", "/v/nope"), self.ask(path.replace("work", "nope"), self.TOKEN)[2], path)
        self.assertEqual(self.ask("/v/nope", browser)[0], 404)

    def ranked_vaults(self):
        """Three notes about tea and rice in the default vault, where tea is the rare word and the note with more of it
        comes first; in the private vault it is common. -> (the folder, KURA_VAULTS without the private vault, it)"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        notes = {"own/More tea.md": "tea tea tea tea rice", "own/Even.md": "tea tea rice rice", "own/More rice.md": "tea rice rice rice rice",
                 "shared/Pot.md": "tea rice rice rice in a pot"}
        notes.update({"own/Rice %d.md" % i: "rice and other words" for i in range(5)})
        notes.update({"private/Tea %d.md" % i: "tea " * 9 + "and many other words " * 9 for i in range(60)})
        self.commit(tmp.name, notes)
        return tmp.name, "personal=%s#own, team+shared:Team=%s#shared" % (tmp.name, tmp.name), ", work:Work Notes=%s#private" % tmp.name

    @staticmethod
    def commit(repo, notes):
        for rel, body in notes.items():
            os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
            with open(os.path.join(repo, rel), "w") as f:
                f.write(body + "\n")
        if not os.path.isdir(os.path.join(repo, ".git")):
            sh("git", "init", "-q", "-b", "main", cwd=repo)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=repo)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x", cwd=repo)

    def test_a_private_vaults_words_never_rank_a_tokens_results(self):
        repo, vaults, private = self.ranked_vaults()
        self.full, self.without = self.state(vaults + private), self.state(vaults)
        paths = ["/api/search?q=" + q + more for q in ("tea+rice", "tea", "rice", "te*+rice", "rice+-pot", "title:rice", "tea+vault:personal")
                 for more in ("", "&vault=all&offset=1&limit=2")]
        paths += ["/search?q=tea+rice", "/search?q=tea+rice&vaults=all", "/v/team/search?q=tea+rice", "/feed.xml?q=tea+rice"]

        def order(headers, path="/api/search?q=tea+rice"):
            self.use(self.full)
            return [n["title"] for n in json.loads(self.ask(path, headers)[2])["results"]]
        browser = {"Cookie": "machiya_sso=" + SID}
        self.same(paths)
        self.assertEqual(order(self.TOKEN), ["More tea", "Even", "More rice"])
        self.assertEqual(order(browser), ["More rice", "Even", "More tea"])        # the owner reads the private notes: they count
        self.commit(repo, {"own/New.md": "rice again", "private/New.md": "rice " * 50})
        for st in (self.full, self.without):                                       # the token's own table follows a sync
            with contextlib.redirect_stdout(io.StringIO()):
                st.sync()
        self.same(paths)
        self.assertEqual(order(self.TOKEN), ["More tea", "Even", "More rice"])
        self.assertEqual(order(self.TOKEN, "/api/search?q=again"), ["New"])
        self.assertEqual(len(order(browser, "/api/search?q=rice&vault=work")), 1)

    def test_a_browser_an_app_and_the_fallback_keep_every_vault(self):
        room = "mhr_" + "R" * 43                        # this room's own cookie, and the shared one before it
        self.helper.sessions[room] = "owner"
        with mock.patch.object(FakeHelper, "ROOM", "https://kura.test"):
            for headers in ({"Cookie": "__Host-machiya_sso_kura=" + room}, {"Cookie": "machiya_sso=" + SID}, {"Authorization": "Bearer " + SID_APP}):
                self.reads_every_vault(headers)
        self.helper.down = True
        kura.NOGON = self.auth("tailscale")             # nobody answers: the listed Tailscale login
        self.reads_every_vault({"Tailscale-User-Login": "owner@test"})
        kura.NOGON = self.auth("tailscale", url="")     # no helper at all: the Tailscale identity only
        self.reads_every_vault({"Tailscale-User-Login": "owner@test"})

    def reads_every_vault(self, headers):
        self.assertEqual([v["name"] for v in json.loads(self.ask("/api/vaults", headers)[2])["vaults"]],
                         ["personal", "team", "work"], headers)
        self.assertEqual(self.ask("/v/work/n/Runbooks/Zebrafish%20deploy", headers)[0], 200, headers)
        self.assertEqual(json.loads(self.ask("/api/search?q=zebrafish&vault=all", headers)[2])["total"], 1, headers)
        self.assertIn('href="/v/work/"', self.ask("/", headers)[2], headers)

    def test_a_kind_of_credential_kura_does_not_know_gets_no_private_vault(self):
        real = nogonauth.NogonAuth._resolve

        def renamed(auth, headers, is_page, path):
            res = real(auth, headers, is_page, path)
            res.principal.via = "something-new"
            return res
        with mock.patch.object(nogonauth.NogonAuth, "_resolve", renamed):
            self.assertEqual(self.ask("/v/work/n/Lantern", {"Cookie": "machiya_sso=" + SID})[0], 404)
            self.assertNotIn("work", self.ask("/api/vaults", {"Cookie": "machiya_sso=" + SID})[2])

    def test_the_log_says_a_token_asked_for_a_private_vault(self):
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            self.assertEqual(self.ask("/api/search?q=hush&vault=work", self.TOKEN)[0], 400)
        self.assertEqual(log.getvalue(), 'token:owner "GET /api/search HTTP/1.1" 400 - vault=work\n')
        self.assertNotIn(ROOM_TOKEN, log.getvalue())

    def test_signed_out_reads_nothing(self):
        for headers in ({}, {"Authorization": "Bearer mht_" + "X" * 43}, {"Tailscale-User-Login": "owner@test"}):
            for path in ("/api/vaults", "/api/search?q=zebrafish&vault=work", "/api/note?vault=work&path=Lantern.md"):
                status, _, body = self.ask(path, headers)
                self.assertEqual(status, 401, (path, headers))
                self.assertNotIn("Zebrafish", body)
            self.assertIn(self.ask("/v/work/n/Lantern", headers)[0], (302, 401), headers)
            self.assertNotIn("Work Notes", self.ask("/api/status", headers)[2])

    def test_a_tokens_status_is_full_but_for_the_private_vaults(self):
        class Push:
            error = None

            def status(self):
                return {"docs": 7, "missing": 0, "complete": True, "error": self.error}

            def due(self):
                return False
        self.full.push = self.without.push = Push()
        work = self.full.by_name["work"]
        for error, ready in ((None, True), ("RuntimeError: git fetch of work-notes failed", True), ("KeyError: 'Lantern'", False)):
            work.error, work.ready = error, ready
            st = json.loads(self.same(["/api/status"])[0][2])
            self.assertEqual((st["error"], st["ready"], sorted(st["vaults"])), (None, True, ["personal", "team"]))
            self.assertEqual(st["push"], {"docs": 7, "missing": 0, "complete": True, "error": None})        # what a metrics job reads
            self.assertIn("repo", st)
            owner = json.loads(self.ask("/api/status", {"Cookie": "machiya_sso=" + SID})[2])
            self.assertEqual((owner["error"], owner["ready"], owner["vaults"]["work"]["error"]), (error, ready, error))
        work.error, work.ready = None, True
        self.full.by_name["team"].error = self.without.by_name["team"].error = "RuntimeError: team fetch failed"
        self.assertEqual(json.loads(self.same(["/api/status"])[0][2])["error"], "RuntimeError: team fetch failed")
        Push.error = "nogon unreachable: timed out"
        self.assertEqual(json.loads(self.ask("/api/status", self.TOKEN)[2])["push"]["error"], Push.error)
        Push.error = 'HTTP 500: can\'t delete url:"https://kura.test/v/work/n/Lantern"'         # a vault made private, being withdrawn
        self.assertEqual(json.loads(self.ask("/api/status", self.TOKEN)[2])["push"]["error"], "push failed")
        self.assertEqual(json.loads(self.ask("/api/status", {"Cookie": "machiya_sso=" + SID})[2])["push"]["error"], Push.error)

    def test_a_private_vault_that_cannot_be_indexed_is_no_news_to_a_token(self):
        """Its failure is its own error, not the whole Kura's, and the vaults after it are still read."""
        st = kura.State.__new__(kura.State)
        st.sites, st.sources = sites.build({"KURA_VAULTS": "personal=%s#personal, work:Work Notes=%s#work, team+shared:Team=%s#team"
                                            % (REPO, REPO, REPO)}, "", REPO, "personal", "", "", "token")
        st.default, st.by_name = st.sites[0], {x.name: x for x in st.sites}
        st.index, st.loop_error, st.push = new_index(self), None, None
        with mock.patch.object(st.by_name["work"], "source", side_effect=ValueError("Runbooks/Zebrafish deploy.md")), \
                contextlib.redirect_stdout(io.StringIO()):
            st.sync()
        self.full = st
        self.same(["/api/status", "/api/vaults", "/", "/v/team/", "/v/work/", "/api/recent?vault=all", "/api/recent?vault=work"])
        owner = json.loads(self.ask("/api/status", {"Cookie": "machiya_sso=" + SID})[2])
        self.assertEqual(owner["vaults"]["work"], {"error": "ValueError: Runbooks/Zebrafish deploy.md"})


class StatusViewTest(unittest.TestCase):
    """/api/status answers without identity (the probes read it), so that view carries no configuration."""

    def test_the_open_view_has_no_repo_or_folder(self):
        status, body = get("/api/status", user=None)
        self.assertEqual(status, 200)
        d = json.loads(body)
        self.assertNotIn("repo", d)
        self.assertNotIn("subdir", d)
        self.assertNotIn(REPO, body)                                     # no path of the checkout either
        self.assertEqual(sorted(d), ["auth", "error", "head", "notes", "push", "ready", "synced_at", "vault_count", "vaultkit", "version"])
        self.assertEqual(d["vault_count"], 1)                            # the default vault: the private one isn't counted
        self.assertNotIn("work", body)                                   # no vault names, private or not, for a caller who is no owner
        self.assertNotIn("personal", body)
        self.assertIn('"ready": true', body)                             # what the monitoring probe matches on
        self.assertNotIn('"error": "', body)
        d = json.loads(get("/api/status", user="stranger@test")[1])      # a login that isn't allowed is no owner
        self.assertNotIn("repo", d)
        owner = getj("/api/status")[1]
        self.assertEqual(owner["subdir"], "personal")
        self.assertIn("repo", owner)

    def test_error_texts_are_short_in_the_open_view(self):
        home, text = kura.state.default, "RuntimeError: git fetch https://forge.example/team/vault.git failed in /srv/vault"
        home.error = text
        try:
            status, body = get("/api/status", user=None)
            self.assertEqual(status, 200)
            self.assertNotIn("forge.example", body)
            self.assertNotIn("/srv/vault", body)
            d = json.loads(body)
            self.assertEqual(d["error"], "sync failed")                  # the failure still trips the probe, unnamed
            self.assertNotIn("vaults", d)
            self.assertIn('"error": "sync failed"', body)                # still trips a probe that looks for `"error": "`
            d = getj("/api/status")[1]                                   # the owner gets the text
            self.assertEqual((d["error"], d["vaults"]["personal"]["error"]), (text, text))
        finally:
            home.error = None
        self.assertIsNone(json.loads(get("/api/status", user=None)[1])["error"])

    def test_a_private_vault_shows_in_no_field_of_the_open_view(self):
        work, kept = kura.state.by_name["work"], [x for x in kura.state.sites if x.name != "work"]
        with mock.patch.object(kura.state, "sites", kept):
            without = get("/api/status", user=None)
        for error, ready in ((None, True), ("RuntimeError: git fetch failed", True), ("no commit yet", False)):
            with mock.patch.object(work, "error", error), mock.patch.object(work, "ready", ready):
                for user in (None, "stranger@test"):
                    self.assertEqual(get("/api/status", user=user), without, (error, user))
                owner = getj("/api/status")[1]                           # the owner's view has it
                self.assertEqual((owner["error"], owner["ready"], owner["vaults"]["work"]), (error, ready, {"error": error}))

    def test_a_shared_vault_counts_in_the_open_view(self):
        work = kura.state.by_name["work"]
        with mock.patch.object(work, "private", False), mock.patch.object(work, "error", "boom"), mock.patch.object(work, "ready", False):
            d = json.loads(get("/api/status", user=None)[1])
        self.assertEqual((d["error"], d["ready"], d["vault_count"]), ("sync failed", False, 2))

    def test_the_push_error_is_short_too(self):
        class Stub:
            def status(self):
                return {"docs": 3, "error": "ConnectionError: http://nogon.internal:4433 refused"}
        kura.state.push = Stub()
        try:
            _, body = get("/api/status", user=None)
            self.assertNotIn("nogon.internal", body)
            self.assertEqual(json.loads(body)["push"], {"docs": 3, "error": "push failed"})
            self.assertIn("nogon.internal", getj("/api/status")[1]["push"]["error"])
        finally:
            kura.state.push = None

    def test_open_mode_shows_everything_it_would_show_the_owner(self):
        kura.AUTH = "open"
        try:
            d = json.loads(get("/api/status", user=None)[1])
            self.assertIn("repo", d)                                     # no identity check in this mode: same as the notes
        finally:
            kura.AUTH = "tailscale"


class MirrorModeTest(unittest.TestCase):
    def test_clone_from_url(self):
        """Standalone: a git URL in KURA_VAULTS is cloned once, under KURA_REPO_DIR, and both vaults read it."""
        dest = os.path.join(TMP, "clones")
        url = "file://" + REPO
        env = {"KURA_VAULTS": "personal=%s#personal, work=%s#work" % (url, url)}
        st = kura.State.__new__(kura.State)
        st.sites, st.sources = sites.build(env, "", dest, "personal", "", "", "token")
        st.default, st.by_name = st.sites[0], {x.name: x for x in st.sites}
        st.index, st.loop_error, st.push = new_index(self), None, None
        self.assertEqual(len(st.sources), 1)                      # one clone for two vaults
        st.sync()
        self.assertTrue(st.ready)
        self.assertEqual(st.index.counts, {"personal": 4, "work": 2})

    def test_single_vault_from_repo_settings(self):
        """KURA_VAULTS unset: the KURA_REPO_* settings describe one vault, notes (sites.DEFAULT_NAME)."""
        made, srcs = sites.build({}, "", REPO, "personal", "", "", "token")
        self.assertEqual([(x.name, x.title, x.default, x.prefix, x.private) for x in made],
                         [("notes", "Notes", True, "", False)])
        self.assertEqual((made[0].subdir, made[0].obsidian), ("personal", "personal"))   # the folder, not the name
        self.assertEqual(len(srcs), 1)
        st = kura.State.__new__(kura.State)
        st.sites, st.sources = made, srcs
        st.default, st.by_name = made[0], {"notes": made[0]}
        st.index, st.loop_error, st.push = new_index(self), None, None
        st.sync()
        self.assertEqual(st.index.count, 4)

    def test_a_vault_at_the_repo_root(self):
        """The default KURA_REPO_SUBDIR is empty: the repo itself is the vault (what a fresh install has)."""
        root = os.path.join(TMP, "rootvault")
        os.makedirs(os.path.join(root, "Projects"))
        for rel, text in (("Home.md", "---\ntitle: Home\n---\nSee [[Idea]]. Bamboo.\n"),
                          ("Projects/Idea.md", "---\ntags: [topic/x]\n---\nA bamboo idea.\n")):
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        sh("git", "init", "-q", "-b", "main", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=root)
        sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=root)
        made, srcs = sites.build({}, "", root, "", "", "", "token")
        site = made[0]
        self.assertEqual((site.name, site.subdir, site.obsidian), ("notes", "", "notes"))
        st = kura.State.__new__(kura.State)
        st.sites, st.sources, st.default, st.by_name = made, srcs, site, {"notes": site}
        st.index, st.loop_error, st.push = new_index(self), None, None
        st.sync()
        self.assertEqual(st.index.count, 2)
        self.assertEqual(sorted(site.notes), ["Home.md", "Projects/Idea.md"])
        self.assertEqual(sorted(site.changed_at), ["Home.md", "Projects/Idea.md"])       # the git log covers the root
        self.assertEqual(site.changed_at, kura.changed_times(site.checkout.git.run, [""])[""])   # vaultkit's walk gives the same seconds
        self.assertFalse(kura.nested(["notes"]) or kura.nested(["a", "b"]) or kura.nested(["a/x", "a/y"]))
        self.assertTrue(kura.nested(["", "v"]) and kura.nested(["a", "a/b"]) and not kura.nested(["ab", "a"]))
        total, rows, _ = st.index.search("bamboo", vaults=["notes"])
        self.assertEqual((total, sorted(r[1] for r in rows)), (2, ["Home.md", "Projects/Idea.md"]))

    def test_config_is_strict(self):
        self.assertEqual(sites.parse("a=/x#p, b:Big B=https://h/r.git#"),
                         [("a", "A", "/x", "p", False), ("b", "Big B", "https://h/r.git", "", False)])
        self.assertEqual(sites.parse("a=/x#p, b+shared:C++ & B=/x#b, c + shared =/x#c"),
                         [("a", "A", "/x", "p", False), ("b", "C++ & B", "/x", "b", True), ("c", "C", "/x", "c", True)])
        for bad in ("a", "A=/x", "v=/x", "a=/x, a=/y", "a b=/x", "=/x",
                    "a+shared=/x",                              # the default vault is never private: no flag
                    "a=/x, b+public=/x", "a=/x, b+=/x", "a=/x, b+Shared=/x", "a=/x, b:Work+shared=/x#b",
                    "a=/x, +shared=/x", "a=/x, v+shared=/x"):
            with self.assertRaises(SystemExit, msg=bad):
                sites.parse(bad)
        made, _ = sites.build({"KURA_VAULTS": "p=/x#personal, client=/x#client", "KURA_VAULT_CLIENT_OBSIDIAN": "Work Client"},
                              "", "/d", "personal", "", "", "token")
        self.assertEqual([(x.name, x.title, x.default, x.prefix, x.obsidian) for x in made],
                         [("p", "P", True, "", "personal"), ("client", "Client", False, "/v/client", "Work Client")])


class FakeNogon(kura.BaseHTTPRequestHandler):
    calls = []
    tokens = []                     # the X-Access-Token of each call (None: none sent)
    redirect = False                # answer 302 to another address
    refuse = False                  # answer 500 to every delete
    delete_status = 0               # answer this status to every delete (0: as usual)
    stuck = {}                      # {address: the status every delete of it gets}
    add_status = 0                  # answer this status to every add (0: as usual)
    failing = {}                    # {address: the status every add of it gets}
    slow = {}                       # {address: "answer" or "body"}: that much of the answer to any call about it never comes

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeNogon.calls.append((self.path, self.headers.get("Origin"), body))
        FakeNogon.tokens.append(self.headers.get("X-Access-Token"))
        late = FakeNogon.slow.get(body.get("url") or body["query"][len('url:"'):-1])
        if late:
            if late == "body":
                self.send_response(500)
                self.send_header("Content-Length", "2")
                self.end_headers()
            self.rfile.read(1)      # until Kura hangs up
            self.close_connection = True
            return
        if FakeNogon.redirect:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        refused = FakeNogon.refuse and self.path == "/api/delete"
        stuck = FakeNogon.stuck.get(body["query"][len('url:"'):-1]) if self.path == "/api/delete" else FakeNogon.failing.get(body["url"])
        self.send_response(stuck if stuck else FakeNogon.add_status if FakeNogon.add_status and self.path == "/api/add"
                           else FakeNogon.delete_status if FakeNogon.delete_status and self.path == "/api/delete"
                           else 500 if refused else 200 if self.headers.get("Origin") == "nogon://" else 403)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class StoringNogon(kura.BaseHTTPRequestHandler):
    """A Nogon that keeps what is added, answers GET and HEAD /api/document, and can lose documents."""
    docs = {}
    calls = []
    head = True                     # False: HEAD answers 405
    document_status = 0             # answer this status to /api/document (0: as usual)
    add_status = 0                  # answer this status to /api/add and keep nothing (0: as usual)
    works = ()                      # the addresses whose add works all the same

    def log_message(self, *args):
        pass

    def answer(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        StoringNogon.calls.append(("POST", self.path))
        if self.path == "/api/add":
            if StoringNogon.add_status and body["url"] not in StoringNogon.works:
                return self.answer(StoringNogon.add_status, b"{}")
            StoringNogon.docs[body["url"]] = body
        elif self.path == "/api/delete":
            StoringNogon.docs.pop(body["query"][len('url:"'):-1].replace("%22", '"'), None)
        self.answer(201 if self.path == "/api/add" else 200, b"{}")

    def lookup(self):
        StoringNogon.calls.append((self.command, self.path.split("?")[0]))
        if self.command == "HEAD" and not StoringNogon.head:
            return self.answer(405)
        if StoringNogon.document_status:
            return self.answer(StoringNogon.document_status)
        url = urllib.parse.unquote(self.path.split("url=", 1)[1])
        doc = StoringNogon.docs.get(url)
        self.answer(200 if doc else 404, json.dumps(doc).encode() if doc else b"")

    do_GET = do_HEAD = lookup


class PushTest(unittest.TestCase):
    def setUp(self):
        import push
        self.srv = kura.ThreadingHTTPServer(("127.0.0.1", 0), FakeNogon)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        FakeNogon.calls = []
        self.db = os.path.join(TMP, "push-%s.sqlite3" % self.id().rsplit(".", 1)[-1])
        self.p = closed_after(self, push.Push("http://127.0.0.1:%d" % self.srv.server_address[1], self.db, "personal", "https://kura.test"))
        self.notes = kura.pages.visible(kura.state.vault)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def nogon_with(self, token_file):
        import push
        FakeNogon.calls, FakeNogon.tokens, FakeNogon.redirect = [], [], False
        db = os.path.join(TMP, "push-token-%s.sqlite3" % self.id().rsplit(".", 1)[-1])
        return closed_after(self, push.Push("http://127.0.0.1:%d" % self.srv.server_address[1], db, "personal", "https://kura.test", token_file))

    def test_a_refusal_about_the_caller_is_retried_and_never_recorded_as_the_notes_own(self):
        import push
        self.addCleanup(setattr, FakeNogon, "add_status", 0)
        for status, calls in ((401, 2), (403, 2), (429, 1), (503, len(self.notes))):
            FakeNogon.add_status = status
            p = self.nogon_with("")
            with contextlib.redirect_stdout(io.StringIO()):
                r = p.run_once(kura.state.vault, self.notes)
            self.assertEqual((r["pushed"], r["failed"], r["complete"]), (0, 0, False), status)   # to send again, not "refused"
            self.assertTrue(p.pending, status)
            self.assertEqual(p.rows(), {}, status)                                           # nothing recorded
            self.assertEqual(len(FakeNogon.calls), calls, status)        # each note once, unless it's about the caller or a pause
            self.assertTrue(p.h.error.startswith("HTTP %d" % status))
        FakeNogon.add_status = 0
        with contextlib.redirect_stdout(io.StringIO()):
            r = p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], r["complete"]), (4, True))                            # the next sync sends them
        FakeNogon.add_status = 400                                                          # a note's own refusal still sticks
        p2 = self.nogon_with("")
        p2.db.execute("DELETE FROM hister_docs")
        p2.db.commit()
        with contextlib.redirect_stdout(io.StringIO()):
            r = p2.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["failed"], r["complete"]), (4, True))
        FakeNogon.calls = []
        FakeNogon.add_status = 0
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(p2.run_once(kura.state.vault, self.notes)["pushed"], 0)         # not retried until the note changes
        self.assertEqual(FakeNogon.calls, [])

    def test_notes_refused_with_401_before_the_token_was_set_are_sent_again(self):
        p = self.nogon_with("")
        with contextlib.redirect_stdout(io.StringIO()):
            p.run_once(kura.state.vault, self.notes)
        for rel, row in p.rows().items():                                                    # what an older Kura recorded
            p.save_row(rel, row["url"], row["sha"], "refused: HTTP 401: sign in")
        FakeNogon.calls = []
        with contextlib.redirect_stdout(io.StringIO()):
            r = p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], r["complete"]), (4, True))
        self.assertTrue(all(row["status"] == "ok" for row in p.rows().values()))

    def test_unreachable_rows_old_and_new_are_sent_again(self):
        """Rows stored before 0.17.0 say "refused: hister unreachable" (stored text stays as it is), newer ones "nogon
        unreachable": RETRY_ROW matches both, so neither sticks as the note's own refusal."""
        import push
        self.assertTrue(push.RETRY_ROW.match("refused: hister unreachable: <urlopen error refused>"))
        self.assertTrue(push.RETRY_ROW.match("refused: nogon unreachable: <urlopen error refused>"))
        self.assertFalse(push.RETRY_ROW.match("refused: HTTP 400: sensitive content"))
        for text in ("refused: hister unreachable: timed out", "refused: nogon unreachable: timed out"):
            p = self.nogon_with("")
            with contextlib.redirect_stdout(io.StringIO()):
                p.run_once(kura.state.vault, self.notes)
            for rel, row in p.rows().items():
                p.save_row(rel, row["url"], row["sha"], text)
            FakeNogon.calls = []
            with contextlib.redirect_stdout(io.StringIO()):
                r = p.run_once(kura.state.vault, self.notes)
            self.assertEqual((r["pushed"], r["complete"]), (4, True), text)
            self.assertTrue(all(row["status"] == "ok" for row in p.rows().values()), text)

    def reconciling(self):
        import push
        StoringNogon.docs, StoringNogon.calls, StoringNogon.head, StoringNogon.document_status = {}, [], True, 0
        self.addCleanup(setattr, StoringNogon, "add_status", 0)
        self.addCleanup(setattr, StoringNogon, "head", True)
        self.addCleanup(setattr, StoringNogon, "document_status", 0)
        srv = kura.ThreadingHTTPServer(("127.0.0.1", 0), StoringNogon)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        db = os.path.join(TMP, "reconcile-%s.sqlite3" % self.id().rsplit(".", 1)[-1])
        return closed_after(self, push.Push("http://127.0.0.1:%d" % srv.server_address[1], db, "personal", "https://kura.test"))

    def run_all(self, p):
        v = kura.state.vault
        with contextlib.redirect_stdout(io.StringIO()) as out:
            r = p.run([(v, kura.pages.visible(v), v.head)], [])
        return r, out.getvalue()

    def test_reconcile_sends_again_what_nogon_lost(self):
        p = self.reconciling()
        r, out = self.run_all(p)
        self.assertEqual((r["pushed"], r["complete"], p.missing), (4, True, 0))
        self.assertIn("reconcile: 0 missing (0 checked)", out)                    # nothing to check on the first run
        self.assertEqual(len(StoringNogon.docs), 4)
        lost = sorted(StoringNogon.docs)[:2]
        for url in lost:
            del StoringNogon.docs[url]                                           # Nogon drops two documents on its own
        self.assertFalse(p.due())                                                 # checked today: nothing to do yet
        p.reconciled -= 24 * 3600 + 1                                             # a day later
        self.assertTrue(p.due())
        StoringNogon.calls.clear()
        r, out = self.run_all(p)
        self.assertEqual((r["pushed"], r["complete"], p.missing, p.restored), (2, True, 0, 2))   # found gone, sent again, back
        self.assertEqual(sorted(StoringNogon.docs), sorted(set(StoringNogon.docs) | set(lost)))
        self.assertTrue(set(lost) <= set(StoringNogon.docs))                     # both are back
        self.assertEqual(len(StoringNogon.docs), 4)
        self.assertIn("kura push: reconcile: 2 missing, re-pushed (4 checked)", out)
        self.assertEqual([c for c in StoringNogon.calls if c[0] == "HEAD"].__len__(), 4)   # one cheap check per document
        self.assertEqual((p.status()["missing"], p.status()["restored"]), (0, 2))   # "missing" is what is STILL gone
        self.assertEqual(p.status()["error"], None)                              # a 404 on the check is not an error to show
        self.assertFalse(p.due())
        StoringNogon.calls.clear()
        r, out = self.run_all(p)                                                  # not due: nothing sent, nothing asked
        self.assertEqual((r["pushed"], StoringNogon.calls), (0, []))

    def test_a_delete_makes_the_next_run_check_everything_else(self):
        p = self.reconciling()
        self.run_all(p)
        self.assertFalse(p.due())
        v = kura.state.vault
        notes = [n for n in kura.pages.visible(v) if n.rel != "MOC/Crafts.md"]        # a note is deleted
        with contextlib.redirect_stdout(io.StringIO()):
            r = p.run_once(v, notes)
        self.assertEqual(r["deleted"], 1)
        self.assertIsNone(p.reconciled)                                              # a delete-by-query may take more than one
        self.assertTrue(p.due())
        collateral = next(u for u in StoringNogon.docs if u.endswith("Lantern"))
        del StoringNogon.docs[collateral]                                           # what such a delete took with it
        r, out = self.run_all(p)
        self.assertIn(collateral, StoringNogon.docs)                                # healed on the very next run
        self.assertEqual((p.missing, p.restored), (0, 1))

    def test_missing_counts_only_what_is_still_gone_after_the_re_push(self):
        p = self.reconciling()
        self.run_all(p)
        lost = sorted(StoringNogon.docs)[:3]
        for url in lost:
            del StoringNogon.docs[url]
        p.reconciled = None
        StoringNogon.add_status = 503                                             # Nogon takes the check but not the adds
        self.addCleanup(setattr, StoringNogon, "add_status", 0)
        r, out = self.run_all(p)
        self.assertFalse(r["complete"])
        self.assertEqual((p.missing, p.restored), (3, 0))                          # all three are still gone: a warning may fire
        self.assertEqual((p.status()["missing"], p.status()["restored"]), (3, 0))
        StoringNogon.add_status = 0
        r, out = self.run_all(p)                                                   # the next sync sends them (not due: no new check)
        self.assertTrue(r["complete"])
        self.assertEqual((p.missing, p.restored), (0, 3))                          # now it is 0, and the history says 3
        self.assertTrue(set(lost) <= set(StoringNogon.docs))
        r, out = self.run_all(p)                                                   # nothing changes until the next reconcile
        self.assertEqual((p.missing, p.restored), (0, 3))
        p.reconciled -= 24 * 3600 + 1
        self.run_all(p)
        self.assertEqual((p.missing, p.restored), (0, 0))                          # a later check that finds nothing says so

    def test_a_note_that_left_the_vault_is_not_missing(self):
        p = self.reconciling()
        self.run_all(p)
        gone_url = sorted(StoringNogon.docs)[0]
        del StoringNogon.docs[gone_url]
        v = kura.state.vault
        stays = [n for n in kura.pages.visible(v) if api.note_url("https://kura.test", n) != gone_url]
        p.reconciled = None
        with contextlib.redirect_stdout(io.StringIO()):
            p.run([(v, stays, v.head)], [])                                        # the note is no longer in the vault
        self.assertEqual((p.missing, p.restored), (0, 0))                          # nothing to restore, so nothing missing

    def test_the_check_runs_at_start_and_a_healthy_nogon_costs_nothing_more(self):
        p = self.reconciling()
        self.run_all(p)
        fresh = closed_after(self, type(p)(p.h.api, p.db.execute("PRAGMA database_list").fetchone()[2], "personal", "https://kura.test"))
        self.assertIsNone(fresh.reconciled)                                       # a restarted Kura checks once at start
        self.assertTrue(fresh.due())
        r, out = self.run_all(fresh)
        self.assertEqual((fresh.missing, r["pushed"]), (0, 0))
        self.assertIn("reconcile: 0 missing (4 checked)", out)

    def test_a_nogon_that_cannot_say_stops_the_check_and_re_sends_nothing(self):
        p = self.reconciling()
        self.run_all(p)
        lost = sorted(StoringNogon.docs)[0]
        del StoringNogon.docs[lost]
        for status in (401, 403, 429, 503):
            p.reconciled = None
            StoringNogon.document_status = status
            StoringNogon.calls.clear()
            r, _ = self.run_all(p)
            self.assertFalse(r["complete"], status)
            self.assertTrue(p.pending and p.due(), status)                        # asked again at the next sync
            self.assertEqual(len([c for c in StoringNogon.calls if c[0] == "HEAD"]), 1, status)   # one call, then stop
            self.assertEqual(len(p.rows()), 4, status)                            # no row forgotten on a guess
            self.assertEqual(p.h.error[:8], "HTTP %d" % status, status)
        StoringNogon.document_status = 0
        r, _ = self.run_all(p)
        self.assertEqual((r["complete"], r["pushed"], p.missing, p.restored), (True, 1, 0, 1))   # and it heals once Nogon answers
        self.assertIn(lost, StoringNogon.docs)

    def test_without_head_the_check_asks_with_get(self):
        p = self.reconciling()
        self.run_all(p)
        StoringNogon.head = False
        lost = sorted(StoringNogon.docs)[0]
        del StoringNogon.docs[lost]
        p.reconciled = None
        StoringNogon.calls.clear()
        r, _ = self.run_all(p)
        self.assertEqual((p.missing, p.restored, r["pushed"]), (0, 1, 1))
        self.assertEqual(sorted({c[0] for c in StoringNogon.calls if c[1] == "/api/document"}), ["GET", "HEAD"])
        self.assertFalse(p.h.head_ok)                                             # asked with GET from then on
        self.assertIn(lost, StoringNogon.docs)

    def test_the_owner_token_goes_on_every_call_when_a_file_is_set(self):
        secret = "tok-7f3a9c0d51e24b86"
        tf = os.path.join(TMP, "nogon-token")
        with open(tf, "w") as f:
            f.write(secret + "\n")
        os.chmod(tf, 0o600)
        p = self.nogon_with(tf)
        err = io.StringIO()
        with contextlib.redirect_stdout(err), contextlib.redirect_stderr(err):
            r = p.run_once(kura.state.vault, self.notes)
            p.h.delete("https://kura.test/n/gone")
            with open(tf, "w") as f:                    # a regenerated token is used from the next call on, no restart
                f.write("tok-new-0000\n")
            p.h.delete("https://kura.test/n/gone2")
        self.assertEqual(r["pushed"], 4)
        adds_and_deletes = [c[0] for c in FakeNogon.calls]
        self.assertEqual(adds_and_deletes.count("/api/add"), 4)
        self.assertEqual(FakeNogon.tokens, [secret] * 5 + ["tok-new-0000"])      # four adds, a delete, then the new token
        self.assertTrue(all(o == "nogon://" for _, o, _ in FakeNogon.calls))
        out = err.getvalue() + json.dumps(p.status())                               # never in a log or in the status
        self.assertNotIn(secret, out)
        self.assertNotIn("tok-new", out)
        self.assertNotIn(secret, json.dumps(FakeNogon.calls))                     # nor in a body or a URL

    def test_no_token_file_sends_no_token(self):
        p = self.nogon_with("")
        p.run_once(kura.state.vault, self.notes)
        p.h.delete("https://kura.test/n/gone")
        self.assertEqual(len(FakeNogon.tokens), 5)
        self.assertEqual(set(FakeNogon.tokens), {None})

    def test_a_token_file_that_is_missing_or_empty_stops_the_call(self):
        for content in (None, "", "two words\n"):
            tf = os.path.join(TMP, "nogon-token-bad")
            if content is None:
                if os.path.exists(tf):
                    os.remove(tf)
            else:
                with open(tf, "w") as f:
                    f.write(content)
            p = self.nogon_with(tf)
            with contextlib.redirect_stdout(io.StringIO()):
                r = p.run_once(kura.state.vault, self.notes)
            self.assertEqual(FakeNogon.calls, [], content)                      # fail closed: nothing goes out
            self.assertFalse(r["complete"], content)                             # and the next sync tries again
            self.assertTrue(p.pending, content)
            self.assertIn("KURA_NOGON_TOKEN_FILE", p.status()["error"])

    def test_the_token_does_not_follow_a_redirect(self):
        tf = os.path.join(TMP, "nogon-token")
        with open(tf, "w") as f:
            f.write("tok-redirect-1\n")
        p = self.nogon_with(tf)
        FakeNogon.redirect = True
        self.addCleanup(setattr, FakeNogon, "redirect", False)
        self.assertFalse(p.h.add({"url": "https://kura.test/n/x"}))
        self.assertEqual(len(FakeNogon.tokens), 1)                                # one call; the 302 was not followed
        self.assertTrue(p.h.error.startswith("HTTP 302"))

    def test_push_then_nothing(self):
        r = self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], r["deleted"], r["complete"]), (4, 0, True))
        adds = [b for path, origin, b in FakeNogon.calls if path == "/api/add"]
        self.assertTrue(all(o == "nogon://" for _, o, _ in FakeNogon.calls))
        lantern = next(b for b in adds if b["title"] == "Lantern")
        self.assertEqual(lantern["url"], "https://kura.test/n/Projects/Lantern")      # a card note -> its Kura page
        self.assertEqual(lantern["label"], "vault")
        meta = lantern["metadata"]                    # Nogon's convention: source + vault_* keys
        self.assertEqual((meta["source"], meta["vault_card"]), ("vault", "lantern"))
        self.assertEqual(meta["vault_path"], "personal/Projects/Lantern.md")
        self.assertIs(meta["vault_published"], True)                    # publish: true
        self.assertTrue(meta["ignore_skip_rules"])
        self.assertFalse({"path", "card", "published"} & set(meta))    # Nogon's own `published` is a date
        self.assertNotIn("<script", lantern["html"])
        self.assertNotIn("---", lantern["text"][:3])
        FakeNogon.calls = []
        r = self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], FakeNogon.calls), (0, []))

    def test_an_obsidian_comment_is_not_sent(self):
        from vaultkit.notes import Note
        doc = self.p.doc(kura.state.vault, Note("T.md", {}, "---\ntitle: T\n---\nTea %%an aside%% here.\n"), "https://kura.test/n/T")
        self.assertEqual(doc["text"], "Tea here.")
        self.assertIn("Tea here.", doc["html"])

    def test_new_doc_version_resends_every_note_once(self):
        import push
        self.p.run_once(kura.state.vault, self.notes)
        FakeNogon.calls = []
        old = push.DOC_V
        try:
            push.DOC_V = old + 1
            self.assertEqual(self.p.run_once(kura.state.vault, self.notes)["pushed"], len(self.notes))
            self.assertEqual(self.p.run_once(kura.state.vault, self.notes)["pushed"], 0)
        finally:
            push.DOC_V = old
        self.assertFalse([c for c in FakeNogon.calls if c[0] == "/api/delete"])    # re-sent in place, same URLs

    def test_moved_url_and_deleted_note(self):
        self.p.run_once(kura.state.vault, self.notes)
        self.p.save_row("Projects/Lantern.md", "https://konbini.test/p/lantern", "old", "ok")   # a row seeded earlier
        self.p.save_row("Gone.md", "https://kura.test/n/Gone", "x", "ok")
        FakeNogon.calls = []
        r = self.p.run_once(kura.state.vault, self.notes)
        paths = [(path, b.get("url") or b.get("query")) for path, _, b in FakeNogon.calls]
        self.assertIn(("/api/delete", 'url:"https://konbini.test/p/lantern"'), paths)
        self.assertIn(("/api/add", "https://kura.test/n/Projects/Lantern"), paths)
        self.assertIn(("/api/delete", 'url:"https://kura.test/n/Gone"'), paths)
        self.assertEqual((r["pushed"], r["deleted"]), (1, 2))
        self.assertNotIn("Gone.md", self.p.rows())

    def test_a_delete_nogon_refuses_is_remembered_and_tried_again(self):
        """A 400 is about the request, a 500 about the moment: either way the document is still there, so Kura says the
        run isn't complete and asks again, also after a restart, until Nogon has deleted it."""
        import push
        home, old, gone = kura.state.vault, "https://old.test/n/Projects/Lantern", "https://kura.test/n/Gone"
        job = [(home, self.notes, "h")]
        self.addCleanup(setattr, FakeNogon, "delete_status", 0)
        self.addCleanup(setattr, FakeNogon, "refuse", False)

        def deletes():
            found = [b["query"] for path, _, b in FakeNogon.calls if path == "/api/delete"]
            FakeNogon.calls = []
            return sorted(found)
        for status in (400, 401, 403, 429, 500):
            with self.subTest(status), contextlib.redirect_stdout(io.StringIO()):
                FakeNogon.delete_status = 0
                p = closed_after(self, push.Push(self.p.h.api, "%s-%d" % (self.db, status), "personal", "https://kura.test"))
                p.reconcile_every, p.reconciled = 10 ** 9, time.time()
                p.run_once(home, self.notes)
                p.save_row("Projects/Lantern.md", old, "old", "ok")             # it was at another address
                p.save_row("Gone.md", gone, "x", "ok")
                FakeNogon.calls, FakeNogon.delete_status = [], status
                r = p.run(job, [])
                self.assertEqual((r["complete"], r["deleted"], p.pending, p.due()), (False, 0, True, True))
                self.assertIn('url:"%s"' % old, deletes())
                self.assertIn(old, [x["url"] for x in p.rows().values()])
                if status != 429:                                               # the note itself is at its new address
                    self.assertEqual(p.rows()["Projects/Lantern.md"]["url"], "https://kura.test/n/Projects/Lantern")
                    self.assertEqual((p.status()["docs"], p.status()["refused"]), (len(self.notes) + 1, 0))
                else:                                                           # too many calls: nothing more was asked of it
                    self.assertEqual(p.rows()["Projects/Lantern.md"]["url"], old)
                p = closed_after(self, push.Push(self.p.h.api, "%s-%d" % (self.db, status), "personal", "https://kura.test"))   # a restart
                p.reconcile_every, p.reconciled = 10 ** 9, time.time()
                FakeNogon.delete_status = 0
                r = p.run(job, [])
                self.assertEqual((deletes(), r["complete"], r["deleted"], p.pending),
                                 (['url:"%s"' % gone, 'url:"%s"' % old], True, 2, False))
                self.assertEqual(sorted(p.rows()), sorted(n.rel for n in self.notes))
                p.run(job, [])
                self.assertEqual(deletes(), [])

    def moved(self, *rels):
        """Everything is in Nogon, then the notes `rels` get a new address. -> their old addresses"""
        FakeNogon.stuck = {}
        self.addCleanup(setattr, FakeNogon, "stuck", {})
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.run_once(kura.state.vault, self.notes)
        for rel in rels:
            self.p.save_row(rel, "https://old.test/n/" + rel, "old", "ok")
        FakeNogon.calls = []
        return ["https://old.test/n/" + rel for rel in rels]

    def asked(self):
        got = [(path[len("/api/"):], b.get("url") or b["query"][len('url:"'):-1]) for path, _, b in FakeNogon.calls]
        FakeNogon.calls = []
        return got

    def test_one_delete_that_always_fails_holds_up_nothing(self):
        import push
        rels = [n.rel for n in self.notes]
        new = {n.rel: kura.api.note_url("https://kura.test", n) for n in self.notes}
        for status in (500, 503, 401, 403):
            with self.subTest(status), contextlib.redirect_stdout(io.StringIO()):
                old = self.moved(*rels)
                self.p.save_row("Gone.md", "https://kura.test/n/Gone", "x", "ok")
                FakeNogon.stuck = {old[0]: status}                              # the first note's: every other one comes after it
                r = self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual((r["pushed"], r["deleted"], r["complete"], self.p.pending), (len(rels), len(rels), False, True))
                self.assertEqual({k: v["url"] for k, v in self.p.rows().items()}, dict(new, **{push.LEFT + old[0]: old[0]}))
                self.asked()
                for _ in range(2):                                              # asked once at every sync, and shown
                    self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
                    self.assertEqual(self.asked(), [("delete", old[0])])
                    self.assertTrue(self.p.status()["error"].startswith("HTTP %d" % status))
                gone = ["https://kura.test/n/Gone %d" % i for i in range(9)]    # nor the deletes beside it
                for url in gone:
                    self.p.save_row(url[len("https://kura.test/n/"):] + ".md", url, "x", "ok")
                self.p.save_row("/v/team/A.md", old[0], "x", "ok")              # nor a vault's that is no longer shared
                self.p.save_row("/v/team/B.md", "https://kura.test/v/team/n/B", "x", "ok")
                self.assertEqual(self.p.withdraw(set()), (1, False))
                self.p.save_row("/v/team/A.md", None, None, None)
                self.asked()
                self.assertEqual(self.p.run_once(kura.state.vault, self.notes)["deleted"], 9)
                self.assertEqual(sorted(self.asked()), sorted(("delete", u) for u in gone + [old[0]]))
                FakeNogon.stuck = {}
                self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual(sorted(self.p.rows()), sorted(rels))

    def test_one_add_that_always_fails_holds_up_nothing(self):
        self.impatient()
        self.addCleanup(setattr, FakeNogon, "failing", {})
        rels = [n.rel for n in self.notes]
        new = [kura.api.note_url("https://kura.test", n) for n in self.notes]
        for status in (500, 503, 401, 403, 408, "answer"):
            with self.subTest(status), contextlib.redirect_stdout(io.StringIO()):
                FakeNogon.failing, FakeNogon.slow = {}, {}
                old = self.moved(*rels[1:])                                     # they moved, and the first note is new
                self.p.save_row(rels[0], None, None, None)
                self.p.save_row("Gone.md", "https://kura.test/n/Gone", "x", "ok")
                if status == "answer":
                    FakeNogon.slow = {new[0]: status}
                else:
                    FakeNogon.failing = {new[0]: status}
                r = self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual((r["pushed"], r["deleted"], r["failed"], r["complete"], self.p.pending),
                                 (len(rels) - 1, len(old) + 1, 0, False, True))
                self.assertEqual(sorted(self.p.rows()), sorted(rels[1:]))       # no row says it was refused
                self.assertEqual(self.p.status()["refused"], 0)
                self.asked()
                for _ in range(2):
                    self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
                    self.assertEqual(self.asked(), [("add", new[0])])           # asked once at every sync
                FakeNogon.failing, FakeNogon.slow = {}, {}
                r = self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual((r["pushed"], r["complete"], sorted(self.p.rows())), (1, True, sorted(rels)))

    def test_the_status_shows_the_runs_first_failure(self):
        self.addCleanup(setattr, FakeNogon, "failing", {})
        new = [kura.api.note_url("https://kura.test", n) for n in self.notes]
        self.p.reconcile_every, self.p.reconciled = 10 ** 9, time.time()
        run = lambda: self.p.run([(kura.state.vault, self.notes, "h")], [])     # noqa: E731
        with contextlib.redirect_stdout(io.StringIO()):
            FakeNogon.failing = {new[0]: 503, new[2]: 400}
            run()
            self.assertTrue(self.p.status()["error"].startswith("HTTP 503"))        # not the last one, and not cleared by a success
            self.assertTrue(self.p.rows()[self.notes[2].rel]["status"].startswith("refused: HTTP 400"))     # each row says its own
            FakeNogon.failing = {new[0]: 500}
            run()
            self.assertTrue(self.p.status()["error"].startswith("HTTP 500"))        # this run's, not the last one's
            self.p.save_row("/v/team/A.md", "https://kura.test/v/team/n/A", "x", "ok")
            FakeNogon.failing, FakeNogon.stuck = {}, {"https://kura.test/v/team/n/A": 502}
            self.addCleanup(setattr, FakeNogon, "stuck", {})
            self.assertEqual(run()["pushed"], 1)
            self.assertTrue(self.p.status()["error"].startswith("HTTP 502"))        # a withdrawal's, through the vaults after it
            self.p.save_row("/v/team/A.md", None, None, None)
            self.assertEqual((run()["complete"], self.p.status()["error"]), (True, None))

    def test_a_moved_note_whose_add_always_fails(self):
        """Its old address is deleted once, not at every sync (a delete makes the next run check every document); one that
        Nogon doesn't delete either is kept in mind."""
        self.addCleanup(setattr, FakeNogon, "failing", {})
        note = self.notes[0]
        new = kura.api.note_url("https://kura.test", note)
        with contextlib.redirect_stdout(io.StringIO()):
            old = self.moved(note.rel)[0]
            FakeNogon.failing = {new: 500}
            for calls in ([("delete", old), ("add", new)], [("add", new)], [("add", new)]):
                self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
                self.assertEqual(self.asked(), calls)
                self.assertNotIn(note.rel, self.p.rows())
            FakeNogon.failing = {}
            old = self.moved(note.rel)[0]
            FakeNogon.failing, FakeNogon.stuck = {new: 500}, {old: 500}
            for _ in range(2):
                self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
                self.assertEqual(self.asked(), [("delete", old), ("add", new)])
                self.assertEqual(self.p.rows()[note.rel]["url"], old)
            FakeNogon.failing, FakeNogon.stuck = {}, {}
            r = self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], r["deleted"], r["complete"], self.p.rows()[note.rel]["url"]), (1, 1, True, new))

    def many(self, n=12):
        """n notes, all waiting, and their addresses."""
        from vaultkit.notes import Note
        notes = [Note("Many/%02d.md" % i, {}, "Note %d.\n" % i) for i in range(n)]
        self.addCleanup(setattr, FakeNogon, "failing", {})
        self.addCleanup(setattr, FakeNogon, "add_status", 0)
        self.addCleanup(setattr, FakeNogon, "stuck", {})
        return notes, [kura.api.note_url("https://kura.test", x) for x in notes]

    def test_a_nogon_that_fails_every_call_gets_five(self):
        notes, urls = self.many()
        for status in (500, 503):
            with self.subTest(status), contextlib.redirect_stdout(io.StringIO()):
                FakeNogon.add_status = status
                for _ in range(2):                                              # at every sync, not five in all
                    r = self.p.run_once(kura.state.vault, notes)
                    self.assertEqual(self.asked(), [("add", u) for u in urls[:5]])
                    self.assertEqual((r["pushed"], r["failed"], r["complete"], self.p.rows()), (0, 0, False, {}))
        with contextlib.redirect_stdout(io.StringIO()):                         # it counts over a whole run, not each part of it
            self.p.reconciled = time.time()
            FakeNogon.stuck = {u: 500 for u in ("https://kura.test/v/team/n/%d" % i for i in range(3))}
            for i, u in enumerate(FakeNogon.stuck):
                self.p.save_row("/v/team/%d.md" % i, u, "x", "ok")
            self.p.run([(kura.state.vault, notes, "h")], [])
            self.assertEqual([kind for kind, _ in self.asked()], ["delete"] * 3 + ["add"] * 2)
            for i in range(3):
                self.p.save_row("/v/team/%d.md" % i, None, None, None)
            FakeNogon.add_status = 0
            self.assertEqual(self.p.run_once(kura.state.vault, notes)["pushed"], len(notes))      # and it heals

    def test_a_nogon_that_fails_every_delete_gets_five(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.moved()
            gone = ["https://kura.test/n/Gone %d" % i for i in range(9)]
            for i, url in enumerate(gone):
                self.p.save_row("Gone %d.md" % i, url, "x", "ok")
                self.p.save_row("/v/team/%d.md" % i, url, "x", "ok")
            FakeNogon.stuck = {u: 500 for u in gone}
            self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
            self.assertEqual(len(self.asked()), 5)
            self.p.h.begin()
            self.assertEqual(self.p.withdraw(set()), (0, False))
            self.assertEqual(len(self.asked()), 5)

    def test_the_first_run_of_a_new_document_shape_with_a_nogon_that_cannot_write(self):
        """Every note waits, and Kura has just started: it checks every document first. The checks answer 200, which says
        nothing about the adds."""
        import push
        self.addCleanup(setattr, StoringNogon, "works", ())
        notes, urls = self.many()
        for status, works, adds, pushed in ((503, (), 5, 0), (500, (), 5, 0), (503, urls[2:3], 12, 1), (503, urls[4:5], 12, 1)):
            with self.subTest(status, works=works), contextlib.redirect_stdout(io.StringIO()):
                StoringNogon.add_status = 0
                p = self.reconciling()
                p.db.execute("DELETE FROM hister_docs")
                p.db.commit()
                with mock.patch.object(push, "DOC_V", push.DOC_V - 1):          # the Kura before it sent them
                    self.assertEqual(p.run([(kura.state.vault, notes, "h")], [])["pushed"], 12)
                p.reconciled = None                                             # a restart
                StoringNogon.calls, StoringNogon.add_status, StoringNogon.works = [], status, works
                r = p.run([(kura.state.vault, notes, "h")], [])
                self.assertEqual(StoringNogon.calls, [("HEAD", "/api/document")] * 12 + [("POST", "/api/add")] * adds)
                self.assertEqual((r["pushed"], r["failed"], r["complete"], p.pending), (pushed, 0, False, True))
                self.assertTrue(p.status()["error"].startswith("HTTP %d" % status))
                self.assertEqual((len(StoringNogon.docs), p.status()["refused"]), (12, 0))    # Nogon keeps the old ones
                StoringNogon.add_status = 0
                r = p.run([(kura.state.vault, notes, "h")], [])
                self.assertEqual((r["pushed"], r["complete"]), (12 - pushed, True))

    def test_one_good_answer_and_failing_notes_hold_up_nothing(self):
        notes, urls = self.many()
        for good in (0, 4):                                                     # the first call, or the last one that can
            with self.subTest(good), contextlib.redirect_stdout(io.StringIO()):
                for n in notes:
                    self.p.save_row(n.rel, None, None, None)
                FakeNogon.failing = {u: 500 for i, u in enumerate(urls) if i not in (good, 11)}
                r = self.p.run_once(kura.state.vault, notes)
                self.assertEqual(self.asked(), [("add", u) for u in urls])
                self.assertEqual((r["pushed"], r["complete"]), (2, False))
        with contextlib.redirect_stdout(io.StringIO()):                         # a refusal of the note's own is an answer too
            for n in notes:
                self.p.save_row(n.rel, None, None, None)
            FakeNogon.failing = dict({u: 500 for u in urls[:11]}, **{urls[0]: 400})
            self.assertEqual(self.p.run_once(kura.state.vault, notes)["pushed"], 1)
            self.assertEqual(len(self.asked()), 12)

    def test_timeouts_among_the_failures_count(self):
        self.impatient()
        notes, urls = self.many()
        FakeNogon.add_status, FakeNogon.slow = 500, {urls[1]: "answer", urls[3]: "answer"}
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.run_once(kura.state.vault, notes)
        self.assertEqual(len(self.asked()), 5)

    def test_a_nogon_that_refuses_every_call_or_asks_for_a_pause_is_left_alone(self):
        self.addCleanup(setattr, FakeNogon, "delete_status", 0)
        self.addCleanup(setattr, FakeNogon, "add_status", 0)
        import push
        first = self.notes[0].rel
        for status, calls in ((401, 2), (403, 2), (429, 1)):
            with self.subTest(status), contextlib.redirect_stdout(io.StringIO()):
                FakeNogon.delete_status = FakeNogon.add_status = 0
                old = self.moved(*[n.rel for n in self.notes])
                FakeNogon.delete_status = FakeNogon.add_status = status
                self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
                self.assertEqual(len(self.asked()), calls)
                self.assertEqual((self.p.rows()[first]["url"], [k for k in self.p.rows() if k.startswith(push.LEFT)]), (old[0], []))
                FakeNogon.delete_status = FakeNogon.add_status = 0
                self.moved()
                for i in range(9):                                              # deletes alone, and a vault's withdrawal
                    self.p.save_row("Gone %d.md" % i, "https://kura.test/n/Gone %d" % i, "x", "ok")
                    self.p.save_row("/v/team/%d.md" % i, "https://kura.test/v/team/n/%d" % i, "x", "ok")
                FakeNogon.delete_status = status
                self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual(len(self.asked()), calls)
                self.assertEqual(self.p.withdraw(set()), (0, False))
                self.assertEqual(len(self.asked()), calls)

    def test_an_unreachable_nogon_gets_one_call(self):
        self.moved(*[n.rel for n in self.notes])
        self.p.save_row("Gone.md", "https://kura.test/n/Gone", "x", "ok")
        with mock.patch.object(self.p.h, "api", "http://127.0.0.1:9"), contextlib.redirect_stdout(io.StringIO()):
            self.p.run_once(kura.state.vault, self.notes)
            self.assertEqual(self.p.h.calls, 1)
        self.assertEqual(len(self.p.rows()), len(self.notes) + 1)

    def impatient(self):
        """Kura waits a fifth of a second for an answer, not 30."""
        real = type(self.p.h).call
        patch = mock.patch.object(type(self.p.h), "call", lambda h, method, path, body=None: real(h, method, path, body, timeout=0.2))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, FakeNogon, "slow", {})

    def test_one_delete_that_always_times_out_holds_up_nothing(self):
        import push
        self.impatient()
        rels = [n.rel for n in self.notes]
        for late in ("answer", "body"):
            with self.subTest(late), contextlib.redirect_stdout(io.StringIO()):
                FakeNogon.slow = {}
                old = self.moved(*rels)
                self.p.save_row("Gone.md", "https://kura.test/n/Gone", "x", "ok")
                FakeNogon.slow = {old[0]: late}
                r = self.p.run_once(kura.state.vault, self.notes)
                self.assertEqual((r["pushed"], r["deleted"], r["complete"], self.p.pending), (len(rels), len(rels), False, True))
                self.assertEqual(self.p.rows()[push.LEFT + old[0]]["status"], push.LEFT_STATUS)
                self.asked()
                self.p.save_row("/v/team/A.md", old[0], "x", "ok")              # nor a vault's withdrawal
                self.p.save_row("/v/team/B.md", "https://kura.test/v/team/n/B", "x", "ok")
                self.assertEqual(self.p.withdraw(set()), (1, False))
                self.p.save_row("/v/team/A.md", None, None, None)

    def test_a_nogon_that_never_answers_gets_two_calls(self):
        self.impatient()
        old = self.moved(*[n.rel for n in self.notes])
        FakeNogon.slow = {url: "answer" for url in old + [kura.api.note_url("https://kura.test", n) for n in self.notes]}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
        self.assertEqual(len(self.asked()), 2)
        self.assertEqual([r["url"] for r in self.p.rows().values()], old)       # nothing recorded
        for i in range(9):
            self.p.save_row("/v/team/%d.md" % i, old[0], "x", "ok")
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.run([(kura.state.vault, self.notes, "h")], [])
        self.assertEqual(len(self.asked()), 3)                                  # two withdrawals, and one more to see if it's back

    def test_an_answer_that_is_not_http_stops_the_run_not_kura(self):
        import http.client
        import push
        with mock.patch.object(push.OPENER, "open", side_effect=http.client.BadStatusLine("x")), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(self.p.run_once(kura.state.vault, self.notes)["complete"])
        self.assertEqual((self.p.h.calls, self.p.rows()), (1, {}))

    def test_a_moved_note_alone_keeps_the_run_open(self):
        self.addCleanup(setattr, FakeNogon, "delete_status", 0)
        self.p.run_once(kura.state.vault, self.notes)
        self.p.save_row("Projects/Lantern.md", "https://old.test/n/Projects/Lantern", "old", "ok")
        FakeNogon.delete_status = 400
        r = self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual((r["pushed"], r["deleted"], r["complete"], self.p.pending), (1, 0, False, True))

    def test_an_old_address_a_note_is_at_again_is_not_deleted(self):
        import push
        self.p.run_once(kura.state.vault, self.notes)
        url = "https://kura.test/n/Projects/Lantern"
        self.p.save_row(push.LEFT + url, url, "", push.LEFT_STATUS)
        FakeNogon.calls = []
        r = self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual((FakeNogon.calls, r["complete"], len(self.p.rows())), ([], True, len(self.notes)))

    def test_an_old_address_of_a_shared_vault_goes_with_the_vault(self):
        import push
        old = "https://old.test/v/team/n/X"
        self.p.save_row("/v/team/" + push.LEFT + old, old, "", push.LEFT_STATUS)
        self.p.run_once(kura.state.vault, self.notes)
        self.assertEqual(len(self.p.rows()), len(self.notes) + 1)               # not the default vault's to delete
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.p.withdraw(set()), (1, True))

    def test_unreachable_nogon_retries(self):
        import push
        p = closed_after(self, push.Push("http://127.0.0.1:9", self.db + "-down", "personal", "https://kura.test"))
        r = p.run_once(kura.state.vault, self.notes)
        self.assertFalse(r["complete"])
        self.assertTrue(p.pending)
        self.assertEqual(p.rows(), {})
        self.assertTrue(p.h.error.startswith("nogon unreachable: "), p.h.error)


class SharedVaultTest(unittest.TestCase):
    """A vault marked +shared in KURA_VAULTS is treated like the default vault at its /v/<name>/ addresses: stored on
    devices, external links, its own feed, pushed to Nogon. It still gets no Niwa or Konbini links (those rooms read
    the default vault only), and a client that never sends `vault` still sees the default vault alone. An unflagged
    vault next to it stays private."""

    @classmethod
    def setUpClass(cls):
        import push
        cls.nogon = kura.ThreadingHTTPServer(("127.0.0.1", 0), FakeNogon)
        threading.Thread(target=cls.nogon.serve_forever, daemon=True).start()
        FakeNogon.calls = []
        env = {"KURA_VAULTS": "personal=%s#personal, work:Work Notes=%s#work, team+shared:Team=%s#team" % (REPO, REPO, REPO)}
        st = kura.State.__new__(kura.State)
        st.sites, st.sources = sites.build(env, "", REPO, "personal", "", "", "token")
        st.default, st.by_name = st.sites[0], {x.name: x for x in st.sites}
        st.index, st.loop_error = new_index(cls), None
        cls.db = os.path.join(TMP, "push-shared.sqlite3")
        st.push = closed_after(cls, push.Push("http://127.0.0.1:%d" % cls.nogon.server_address[1], cls.db, "personal", "https://kura.test"))
        cls.saved = kura.state, kura.shell.SITES
        kura.state, kura.shell.SITES = st, st.sites
        st.sync()
        cls.st = st

    @classmethod
    def tearDownClass(cls):
        kura.state, kura.shell.SITES = cls.saved
        cls.nogon.shutdown()
        cls.nogon.server_close()

    def test_flags(self):
        team, work = self.st.by_name["team"], self.st.by_name["work"]
        self.assertEqual((team.shared, team.private, team.prefix), (True, False, "/v/team"))
        self.assertEqual((work.shared, work.private), (False, True))
        self.assertEqual((self.st.default.shared, self.st.default.private), (False, False))

    def test_vaults_and_status(self):
        _, d = getj("/api/vaults")
        self.assertEqual([(v["name"], v["default"], v["private"]) for v in d["vaults"]],
                         [("personal", True, False), ("work", False, True), ("team", False, False)])
        st = json.loads(get("/api/status", user=None)[1])
        self.assertNotIn("vaults", st)                                     # the open view names no vault at all, shared or not
        self.assertEqual(st["vault_count"], 2)                             # the default and the shared one
        self.assertNotIn("team", json.dumps(st))
        self.assertNotIn("work", json.dumps(st))
        full = getj("/api/status")[1]                                      # the owner: a shared vault in full, a private one's error
        self.assertEqual(sorted(full["vaults"]["team"]), ["error", "head", "notes", "skipped", "synced_at"])
        self.assertEqual(full["vaults"]["team"]["notes"], 3)
        self.assertEqual(full["vaults"]["work"], {"error": None})

    def test_reader_keeps_a_shared_vault(self):
        st, h, body = fetch("/v/team/n/Guides/Onboarding")
        self.assertEqual(st, 200)
        self.assertNotEqual(h["Cache-Control"], "no-store")
        self.assertIn('<span class="chip">Team</span>', body)              # named, not yellow
        self.assertNotIn('class="chip private"', body.split("<main", 1)[-1])
        self.assertNotIn("View in Niwa", body)                             # publish: true: Niwa reads the default vault only
        self.assertNotIn("View Card in Konbini", body)
        self.assertIn("machiya-offline", body)                             # offline: true counts here
        self.assertIn('href="/v/team/n/Lantern"', body)
        api.SHIORI_LINKS = True
        try:
            self.assertNotIn("shiori://save-links", fetch("/v/team/n/Guides/Onboarding")[2])   # the scheme has no vault
        finally:
            api.SHIORI_LINKS = False
        for path in ("/v/team/", "/v/team/recent", "/v/team/f/Guides", "/v/team/t/topic/team", "/v/team/a/tpic.png"):
            self.assertNotEqual(fetch(path)[1]["Cache-Control"], "no-store", path)
        for path in ("/v/team/n/Archive/Old", "/v/team/f/Archive"):
            self.assertEqual(fetch(path)[1]["Cache-Control"], "no-store", path)   # Archive/ is never kept, in any vault
        self.assertEqual(fetch("/v/work/n/Runbooks/Zebrafish%20deploy")[1]["Cache-Control"], "no-store")

    def test_api_and_links(self):
        _, d = getj("/api/note?path=Guides/Onboarding.md&vault=team")
        self.assertEqual((d["vault"], d["url"]), ("team", "https://kura.test/v/team/n/Guides/Onboarding"))
        self.assertEqual((d["published"], d["card_url"]), (False, None))
        self.assertEqual([x["url"] for x in d["external_links"]],
                         ["https://team.example.com/wiki", "https://team.example.com/bare"])
        st, d = getj("/api/links?vault=team&folder=Guides")
        self.assertEqual((st, d["total"], d["notes"][0]["url"]), (200, 1, "https://kura.test/v/team/n/Guides/Onboarding"))
        self.assertEqual(get("/api/links?vault=work&folder=Runbooks")[0], 400)
        _, d = getj("/api/note?path=Runbooks/Zebrafish%20deploy.md&vault=work")
        self.assertEqual(d["external_links"], [])

    def test_no_vault_parameter_still_means_the_default_vault(self):
        for path in ("/api/search?q=okapi", "/api/search?q=vault:team+okapi", "/api/recent?limit=50", "/api/tags"):
            body = get(path)[1]
            self.assertNotIn("okapi", body.lower(), path)
            self.assertNotIn("/v/", body, path)
        self.assertEqual(getj("/api/search?q=okapi&vault=team")[1]["total"], 2)

    def test_feeds(self):
        st, h, body = fetch("/v/team/feed.xml")
        self.assertEqual((st, h["Content-Type"].split(";")[0]), (200, "application/rss+xml"))
        self.assertIn("<title>Kura · Team</title>", body)
        self.assertIn("<link>https://kura.test/v/team/n/Guides/Onboarding</link>", body)
        self.assertNotIn("Zebrafish", body)
        self.assertNotIn("okapi", get("/feed.xml")[1].lower())             # the default feed stays the default vault's
        self.assertNotIn("Archive/Old", body)                              # never Archive/
        self.assertIn('href="/v/team/feed.xml"', get("/v/team/")[1])         # the footer and autodiscovery: its own feed
        self.assertIn('<link rel="alternate" type="application/rss+xml" title="Team - Kura" href="/v/team/feed.xml">',
                      get("/v/team/")[1])
        work = get("/v/work/")[1]
        self.assertNotIn("feed.xml", work)
        self.assertIn("· private</small>", work)                            # the vault menu says which is which
        self.assertIn("· shared</small>", work)                                  # a private vault has no feed to link
        self.assertIn('href="/feed.xml"', get("/")[1])
        self.assertIn("Okapi", get("/v/team/feed.xml?q=okapi")[1])
        st, h, _ = fetch("/v/work/feed.xml")
        self.assertEqual((st, h["Cache-Control"]), (404, "no-store"))

    def test_an_agent_reads_the_shared_vault(self):
        from vaultkit import identity
        folder = os.path.join(TMP, "identity-shared")
        tokens = write_identity(folder)
        saved, kura.IDENTITY = kura.IDENTITY, identity.Identity(os.path.join(folder, "identity.toml"), "kura")
        try:
            agent = {"Authorization": "Bearer " + tokens["mcp"]}
            _, _, body = as_("/api/vaults", **agent)
            self.assertEqual([v["name"] for v in json.loads(body)["vaults"]], ["personal", "team"])   # not work
            self.assertEqual(json.loads(as_("/api/search?q=okapi&vault=team", **agent)[2])["total"], 2)
            self.assertEqual(as_("/v/team/n/Guides/Onboarding", **agent)[0], 200)
            self.assertEqual(as_("/v/work/n/Runbooks/Zebrafish%20deploy", **agent)[0], 404)
        finally:
            kura.IDENTITY = saved

    def test_offline_pins(self):
        urls = getj("/api/offline")[1]["urls"]
        self.assertIn("/v/team/n/Guides/Onboarding", urls)
        self.assertIn("/n/Notes/Tea%20brewing", urls)
        self.assertNotIn("/v/team/n/Archive/Old", urls)
        self.assertFalse([u for u in urls if u.startswith("/v/work/")])

    def test_service_worker_stores_only_shared_prefixes(self):
        import re
        text = fetch("/sw.js")[2]
        cfg = json.loads(text[text.index("machiyaSW(") + 10:].rsplit(")", 1)[0])
        net = [re.compile(x) for x in cfg["network"]]
        note, asset = re.compile(cfg["notes"]["match"]), [re.compile(x) for x in cfg["assetMatch"]]
        for p in ("/v/work/n/Lantern", "/v/work/", "/v/work/a/wpic.png", "/v/teams/n/x", "/v/te/n/x", "/v/nope/",
                  "/v/team-b/n/x", "/search", "/v/team/search"):
            self.assertTrue(any(r.search(p) for r in net), p)              # network-only: never stored
        for p in ("/v/team/n/Lantern", "/v/team/", "/v/team/f/Guides", "/n/Lantern"):
            self.assertFalse(any(r.search(p) for r in net), p)
        self.assertTrue(note.search("/v/team/n/Lantern") and note.search("/n/Lantern"))
        self.assertFalse(note.search("/v/work/n/Lantern"))
        self.assertTrue(any(r.search("/v/team/a/tpic.png") for r in asset))
        self.assertFalse(any(r.search("/v/work/a/wpic.png") for r in asset))

    def test_push_sends_shared_and_withdraws_when_private(self):
        adds = {b["url"]: b for path, _, b in FakeNogon.calls if path == "/api/add"}
        self.assertIn("https://kura.test/n/Projects/Lantern", adds)
        doc = adds["https://kura.test/v/team/n/Guides/Onboarding"]
        self.assertEqual((doc["label"], doc["metadata"]["source"], doc["metadata"]["vault_path"]),
                         ("vault", "vault", "team/Guides/Onboarding.md"))
        self.assertTrue(doc["metadata"]["ignore_skip_rules"])
        self.assertIn('href="https://kura.test/v/team/n/Lantern"', doc["html"])
        self.assertFalse([u for u in adds if "/v/work/" in u])
        self.assertNotIn("Zebrafish", json.dumps(FakeNogon.calls))
        self.assertEqual(len(adds), 4 + 3)
        r = self.st.push.last
        self.assertEqual((r["pushed"], r["complete"], self.st.push.pending), (7, True, False))
        FakeNogon.calls = []
        self.st.push.run([(self.st.default, kura.pages.visible(self.st.default), self.st.default.head)], [])
        gone = sorted(b["query"] for path, _, b in FakeNogon.calls if path == "/api/delete")
        self.assertEqual(len(gone), 3)                                     # team made private: its documents leave Nogon
        self.assertTrue(all("/v/team/n/" in q for q in gone))
        self.assertFalse([k for k in self.st.push.rows() if k.startswith("/v/")])
        self.assertEqual(len(self.st.push.rows()), 4)                      # the default vault's rows are untouched
        self.st.push.save_row("/v/gone/X.md", "https://kura.test/v/gone/n/X", "x", "ok")
        FakeNogon.refuse = True
        try:
            r = self.st.push.run([(self.st.default, kura.pages.visible(self.st.default), self.st.default.head)], [])
        finally:
            FakeNogon.refuse = False
        self.assertIn("/v/gone/X.md", self.st.push.rows())                # Nogon said no: kept, and tried again
        self.assertEqual((r["complete"], self.st.push.pending), (False, True))
        self.st.push.run([(self.st.default, kura.pages.visible(self.st.default), self.st.default.head)], [])
        self.assertNotIn("/v/gone/X.md", self.st.push.rows())
        with self.assertRaises(ValueError):
            self.st.push.run_once(self.st.by_name["work"], kura.pages.visible(self.st.by_name["work"]))


def write_identity(folder):
    """An identity file (vaultkit.identity) for the tests: the owner, an agent with a token, a person allowed the work
    vault only, a person with nothing, and a service without a kura grant. -> {name: token}."""
    from vaultkit import identity
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "session.key"), "w") as f:
        f.write("k" * 43)
    data = {"version": 1, "session_key_file": "session.key", "principals": {
        "owner": {"id": "ownerid000000001", "kind": "person", "owner": True, "tailscale": ["owner@test"]},
        "mcp": {"kind": "agent", "grants": {"kura": ["read"]}},
        "partner": {"id": "partnerid0000001", "kind": "person", "tailscale": ["partner@test"],
                    "grants": {"kura": {"read": True, "vaults": ["work"]}}},
        "nobody": {"id": "nobodyid00000001", "kind": "person", "tailscale": ["nobody@test"]},
        "niwa": {"kind": "service", "grants": {"konbini": ["read"]}}}}
    tokens = {n: identity.new_token(data, n, "test") for n in ("mcp", "niwa")}
    identity.write_file(os.path.join(folder, "identity.toml"), data)
    return tokens


def as_(path, **headers):
    """GET with these headers only (no owner login added): (status, headers, body)."""
    req = urllib.request.Request(BASE + path, headers={k.replace("_", "-"): v for k, v in headers.items()})
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


class IdentityTest(unittest.TestCase):
    """Machiya's identity file (MACHIYA_IDENTITY_FILE, vaultkit.identity): who may read Kura, and which vaults. An agent
    gets the default and shared vaults only, whatever it asks; a private vault is readable only when its grant names
    it, and one that isn't granted answers like one that doesn't exist."""

    @classmethod
    def setUpClass(cls):
        from vaultkit import identity
        folder = os.path.join(TMP, "identity")
        cls.tokens = write_identity(folder)
        cls.saved = kura.IDENTITY
        kura.IDENTITY = identity.Identity(os.path.join(folder, "identity.toml"), "kura")

    @classmethod
    def tearDownClass(cls):
        kura.IDENTITY = cls.saved

    def agent(self, path):
        return as_(path, Authorization="Bearer " + self.tokens["mcp"])

    def test_who_gets_in(self):
        self.assertEqual(as_("/", Tailscale_User_Login="owner@test")[0], 200)
        self.assertEqual(self.agent("/api/search?q=bamboo")[0], 200)
        st, _, body = as_("/", Tailscale_User_Login="stranger@test")
        self.assertEqual((st, body.strip()), (403, "this login has no access"))
        self.assertEqual(as_("/", Tailscale_User_Login="nobody@test")[0], 403)    # in the file, granted nothing
        self.assertEqual(as_("/api/search?q=x", Authorization="Bearer " + self.tokens["niwa"])[0], 403)   # no kura grant
        self.assertEqual(as_("/", Authorization="Bearer mch_zzzzzz_nope")[0], 401)
        self.assertEqual(as_("/", Authorization="Bearer mch_zzzzzz_nope", Tailscale_User_Login="owner@test")[0], 401)
        self.assertEqual(as_("/")[0], 401)                                                     # no proof at all
        self.assertEqual(as_("/api/status")[0], 200)                                           # still open

    def test_the_full_status_is_the_owners(self):
        self.assertIn("repo", json.loads(as_("/api/status", Tailscale_User_Login="owner@test")[2]))
        self.assertNotIn("repo", json.loads(self.agent("/api/status")[2]))
        view = json.loads(self.agent("/api/status")[2])
        self.assertNotIn("vaults", view)                                  # no vault names for a caller who isn't the owner
        self.assertNotIn("work", json.dumps(view))
        self.assertEqual(view["vault_count"], 1)

    def test_an_agent_never_reads_a_private_vault(self):
        _, _, body = self.agent("/api/vaults")
        self.assertEqual([v["name"] for v in json.loads(body)["vaults"]], ["personal"])
        for path in ("/api/search?q=zebrafish&vault=work", "/api/recent?vault=work", "/api/tags?vault=work",
                     "/api/note?path=Runbooks/Zebrafish%20deploy.md&vault=work", "/api/search?q=x&vault=personal,work"):
            st, _, body = self.agent(path)
            self.assertEqual(st, 400, path)
            self.assertNotIn("Zebrafish", body, path)
        for path in ("/api/search?q=zebrafish&vault=all", "/api/search?q=vault:work+zebrafish&vault=all",
                     "/api/recent?vault=all&limit=50", "/api/offline", "/feed.xml?q=zebrafish",
                     "/search?q=zebrafish&vaults=all", "/"):
            st, _, body = self.agent(path)
            self.assertEqual(st, 200, path)
            self.assertNotIn("Zebrafish", body, path)
            self.assertNotIn("/v/work", body, path)
        for path in ("/v/work/", "/v/work/n/Runbooks/Zebrafish%20deploy", "/v/work/search?q=zebrafish",
                     "/v/work/a/wpic.png", "//v/work/n/Runbooks/Zebrafish%20deploy", "/%76/work/"):
            st, _, body = self.agent(path)
            self.assertEqual(st, 404, path)                                                 # like no such vault
            self.assertNotIn("Zebrafish runbook", body, path)                               # (the 404 echoes the path)
            self.assertEqual(body, as_(path.replace("work", "nope"), Authorization="Bearer " + self.tokens["mcp"])[2]
                             .replace("nope", "work"), path)                               # the same page, word for word
        st, _, body = self.agent("/api/notes?urls=https://kura.test/v/work/n/Runbooks/Zebrafish%20deploy")
        self.assertEqual(json.loads(body)["notes"], [])                                    # only echoed in missing
        self.assertNotIn('class="vaults"', self.agent("/")[2])                             # one vault: no switch
        self.assertNotIn('class="tabsheet"', self.agent("/")[2])                        # nor a Vault tab

    def test_a_person_granted_one_private_vault(self):
        partner = dict(Tailscale_User_Login="partner@test")
        st, _, body = as_("/api/search?q=zebrafish&vault=work", **partner)
        self.assertEqual((st, json.loads(body)["total"]), (200, 1))
        self.assertEqual(as_("/v/work/n/Runbooks/Zebrafish%20deploy", **partner)[0], 200)
        for path in ("/", "/n/Projects/Lantern", "/feed.xml", "/api/search?q=bamboo", "/api/note?path=Projects/Lantern.md"):
            self.assertIn(as_(path, **partner)[0], (400, 404), path)                       # the default isn't granted
        self.assertEqual([v["name"] for v in json.loads(as_("/api/vaults", **partner)[2])["vaults"]], ["work"])
        _, _, body = as_("/api/search?q=lantern&vault=all", **partner)
        self.assertEqual({n["vault"] for n in json.loads(body)["results"]}, {"work"})

    def test_the_owner_sees_everything(self):
        owner = dict(Tailscale_User_Login="owner@test")
        self.assertEqual(json.loads(as_("/api/search?q=zebrafish&vault=work", **owner)[2])["total"], 1)
        self.assertEqual(as_("/v/work/n/Runbooks/Zebrafish%20deploy", **owner)[0], 200)
        self.assertIn('href="/v/work/"', as_("/", **owner)[2])

    def test_default_vault_only_holds_for_agents_too(self):
        """DefaultVaultOnlyTest's rule with an agent's token instead of the owner's login."""
        for q in ("vault:work zebrafish", "title:zebrafish", "tag:topic/client", "folder:Runbooks"):
            st, _, body = self.agent("/api/search?q=%s&vault=all" % q.replace(" ", "+"))
            self.assertEqual((st, json.loads(body)["total"]), (200, 0), q)

    def test_header_mode_needs_the_identity_file(self):
        with self.assertRaises(SystemExit):
            kura.auth_mode("header")
        self.assertEqual(kura.auth_mode("header", "/etc/machiya/identity.toml"), "header")

    def test_identity_settings_at_start(self):
        """With an identity file a Tailscale header mode refuses a public bind unless KURA_TRUSTED_PROXIES names the proxy."""
        folder = os.path.join(TMP, "identity-start")
        write_identity(folder)
        code = "import kura; print(kura.IDENTITY.auth, kura.IDENTITY.room)"
        env = {"MACHIYA_IDENTITY_FILE": os.path.join(folder, "identity.toml"), "KURA_VAULTS": ""}
        r = AuthTest.run_kura(self, dict(env, KURA_BIND="0.0.0.0"), code)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("127.0.0.1", r.stderr)
        r = AuthTest.run_kura(self, dict(env, KURA_BIND="127.0.0.1"), code)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "tailscale kura"), r.stderr)
        r = AuthTest.run_kura(self, dict(env, KURA_BIND_BEHIND_PROXY="1"), code)
        self.assertNotEqual(r.returncode, 0)                                  # the flag alone no longer opens a public bind
        self.assertIn("KURA_TRUSTED_PROXIES", r.stderr)
        r = AuthTest.run_kura(self, dict(env, KURA_TRUSTED_PROXIES="192.0.2.10/32"), code)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "tailscale kura"), r.stderr)

    def test_reserved_vault_names(self):
        for bad in ("a=/x, shared=/x", "a=/x, default:Default=/x", "a=/x, shared+shared=/x"):
            with self.assertRaises(SystemExit, msg=bad):
                sites.parse(bad)


def send(path, body=b"", method="POST", **headers):
    """A POST (or PUT) with these headers only: (status, headers, body). Content-Length is urllib's own."""
    req = urllib.request.Request(BASE + path, data=body, method=method,
                                 headers={k.replace("_", "-"): v for k, v in headers.items()})
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def session_of(headers):
    """The machiya_session=... pair from a response's Set-Cookie headers ("" when none sets a value)."""
    for c in headers.get_all("Set-Cookie") or []:
        pair = c.split(";", 1)[0]
        if pair.startswith("machiya_session=") and pair != "machiya_session=":
            return pair
    return ""


class SignInTest(unittest.TestCase):
    """The built-in sign-in, Shiori's pairing and per-user preferences (vaultkit.signin, identity plan phase 6), with an
    identity file whose sign-in is on (KURA_SIGNIN=1). The sign-in routes sit before the gate, /api/prefs after it."""

    SITE = "https://kura.test"
    FORM = "application/x-www-form-urlencoded"

    @classmethod
    def setUpClass(cls):
        from vaultkit import identity
        cls.folder = os.path.join(TMP, "identity-signin")
        cls.tokens = write_identity(cls.folder)
        path = os.path.join(cls.folder, "identity.toml")
        import tomllib
        with open(path, "rb") as f:
            data = tomllib.load(f)
        data["principals"]["reader"] = {"id": "readerid00000001", "kind": "person", "password":
                                        identity.hash_password("lantern-reader"), "grants": {"kura": ["read"]}}
        data["principals"]["other"] = {"id": "otherid000000001", "kind": "person", "password":
                                       identity.hash_password("lantern-other"), "grants": {"kura": ["read"]}}
        data["principals"]["nobody"]["password"] = identity.hash_password("lantern-nobody")
        cls.code, _ = identity.new_pairing(data, "reader", "iPhone")
        identity.write_file(path, data)
        cls.path = path
        cls.saved = (kura.IDENTITY, kura.ORIGINS, kura.PREFS_DB)
        kura.PREFS_DB = os.path.join(TMP, "prefs-signin.sqlite3")

    @classmethod
    def tearDownClass(cls):
        kura.IDENTITY, kura.ORIGINS, kura.PREFS_DB = cls.saved

    def setUp(self):
        from vaultkit import identity
        kura.IDENTITY = identity.Identity(self.path, "kura", signin=True)      # fresh throttles for every test
        kura.ORIGINS = (self.SITE,)

    def sign_in(self, name, password, origin=SITE, nxt="/"):
        from urllib.parse import urlencode
        body = urlencode({"name": name, "password": password, "next": nxt}).encode()
        return send("/signin", body, Origin=origin, Content_Type=self.FORM)

    def test_the_sign_in_page_has_its_stylesheet(self):
        """A signed-out browser loads the shared UI the sign-in page needs, and nothing of Kura's own."""
        self.assertEqual(as_("/static/machiya.css")[0], 200)
        self.assertEqual(as_("/static/icons/kura.svg")[0], 200)
        for path in ("/static/kura.css", "/static/kura.js", "/", "/api/search?q=bamboo"):
            self.assertEqual(as_(path)[0], 401, path)
        from vaultkit import identity
        kura.IDENTITY = identity.Identity(self.path, "kura", signin=False)          # sign-in off: all behind the gate
        self.assertEqual(as_("/static/machiya.css")[0], 401)

    def test_sign_in_read_sign_out(self):
        st, _, body = as_("/signin?next=/n/Projects/Lantern")
        self.assertEqual(st, 200)
        self.assertIn('action="/signin"', body)
        self.assertIn('value="/n/Projects/Lantern"', body)
        st, h, body = self.sign_in("reader", "lantern-reader", nxt="/n/Projects/Lantern")
        self.assertEqual((st, h["Location"]), (303, "/n/Projects/Lantern"), body)
        cookie = session_of(h)
        self.assertTrue(cookie)
        self.assertIn("Secure", h["Set-Cookie"])
        st, _, body = as_("/n/Projects/Lantern", Cookie=cookie)
        self.assertEqual(st, 200)
        self.assertIn("Lantern", body)
        self.assertIn('title="Signed in as reader"', body)                 # the person button, to Account
        self.assertIn('<meta name="machiya-prefs" content="/api/prefs">', body)
        self.assertNotIn("Zebrafish", as_("/api/search?q=zebrafish&vault=all", Cookie=cookie)[2])   # default and shared only
        st, _, body = as_("/settings", Cookie=cookie)
        self.assertIn('action="/signout"', body)
        self.assertIn("Signed in as reader", body)
        self.assertNotIn('action="/signout"', as_("/settings", Tailscale_User_Login="owner@test")[2])
        st, h, _ = send("/signout", Origin=self.SITE, Cookie=cookie)
        self.assertEqual((st, h["Location"]), (303, "/"))
        self.assertEqual(h["Clear-Site-Data"], '"cache"')
        cleared = [c for c in h.get_all("Set-Cookie") if c.startswith("machiya_session=")]
        self.assertEqual(len(cleared), 1)                                   # only the clearing one, nothing renewed
        self.assertIn("Max-Age=0", cleared[0])

    def test_wrong_password_and_cross_site(self):
        st, h, body = self.sign_in("reader", "wrong")
        self.assertEqual((st, session_of(h)), (401, ""))
        self.assertIn("Wrong name or password.", body)
        self.assertNotIn("wrong", body.replace("Wrong", ""))
        st, h, _ = self.sign_in("reader", "lantern-reader", origin="https://evil.test")
        self.assertEqual((st, session_of(h)), (403, ""))
        st, h, _ = send("/signin", b"name=reader&password=lantern-reader", Content_Type=self.FORM)   # no Origin at all
        self.assertEqual((st, session_of(h)), (403, ""))
        cookie = session_of(self.sign_in("reader", "lantern-reader")[1])
        self.assertEqual(send("/signout", Origin="https://evil.test", Cookie=cookie)[0], 403)
        self.assertEqual(self.sign_in("reader", "lantern-reader", nxt="//evil.test/x")[1]["Location"], "/")

    def test_a_page_without_a_session_links_to_sign_in(self):
        st, h, body = as_("/n/Projects/Lantern?p=x")
        self.assertEqual((st, h["Cache-Control"]), (401, "no-store"))
        self.assertIn('href="/signin?next=%2Fn%2FProjects%2FLantern%3Fp%3Dx"', body)
        self.assertNotIn("Work Notes", body)                               # nothing about the vaults
        self.assertNotIn("/v/work", body)
        self.assertNotIn('class="rooms"', body)                            # nor the other rooms' addresses
        self.assertIn("script-src 'self'", h["Content-Security-Policy"])
        st, h, body = as_("/api/search?q=lantern")
        self.assertEqual((st, h["Content-Type"].split(";")[0]), (401, "text/plain"))
        self.assertNotIn("/signin", as_("/feed.xml")[2])
        from vaultkit import identity
        kura.IDENTITY = identity.Identity(self.path, "kura")                 # sign-in off: no link, no form
        self.assertNotIn("/signin", as_("/")[2])
        self.assertEqual(as_("/signin")[0], 404)
        self.assertEqual(self.sign_in("reader", "lantern-reader")[0], 404)

    def test_over_plain_http(self):
        """Over http the same-origin check needs KURA_PUBLIC_URL: without it Host and Origin prove nothing."""
        from vaultkit import identity
        kura.IDENTITY = identity.Identity(self.path, "kura", signin=True, secure=False)
        kura.ORIGINS = ("http://kura.test",)
        st, h, _ = self.sign_in("reader", "lantern-reader", origin="http://kura.test")
        self.assertEqual(st, 303)
        self.assertNotIn("Secure", h["Set-Cookie"])
        self.assertEqual(as_("/", Cookie=session_of(h))[0], 200)
        self.assertEqual(self.sign_in("reader", "lantern-reader", origin="http://evil.test")[0], 403)
        kura.ORIGINS = ()
        host = "127.0.0.1:%d" % SERVER.server_address[1]
        self.assertEqual(self.sign_in("reader", "lantern-reader", origin="http://" + host)[0], 403)

    def test_pairing(self):
        st, _, body = send("/api/pair", json.dumps({"code": "ZZZZ-ZZZZ", "device": "iPhone"}).encode(),
                           Content_Type="application/json")
        self.assertEqual(st, 401, body)
        st, _, body = send("/api/pair", json.dumps({"code": self.code.lower(), "device": "iPhone"}).encode(),
                           Content_Type="application/json")
        self.assertEqual(st, 200, body)
        d = json.loads(body)
        self.assertEqual(d["principal"], "reader")
        self.assertTrue(d["token"].startswith("mcd_"))
        device = {"Authorization": "Bearer " + d["token"]}
        st, _, body = as_("/api/search?q=bamboo", **device)
        self.assertEqual((st, json.loads(body)["total"]), (200, 1))
        self.assertEqual(as_("/v/work/n/Runbooks/Zebrafish%20deploy", **device)[0], 404)     # still its own grant
        self.assertEqual(send("/api/pair", b"{}", Content_Type="text/plain")[0], 415)

    def test_prefs(self):
        st, h, body = as_("/api/prefs", Tailscale_User_Login="owner@test")
        self.assertEqual((st, json.loads(body), h["Cache-Control"]),
                         (200, {"v": 1, "rev": 0, "prefs": {}, "updated": {}}, "no-store"))
        reader = session_of(self.sign_in("reader", "lantern-reader")[1])
        other = session_of(self.sign_in("other", "lantern-other")[1])
        put = json.dumps({"prefs": {"theme": "night", "kura.previewpane": "false"}}).encode()
        st, _, body = send("/api/prefs", put, "PUT", Cookie=reader, Content_Type="application/json")
        self.assertEqual(st, 403, body)                                    # a cookie: same-origin only
        st, _, body = send("/api/prefs", put, "PUT", Cookie=reader, Origin="https://evil.test",
                           Content_Type="application/json")
        self.assertEqual(st, 403, body)
        st, _, body = send("/api/prefs", put, "PUT", Cookie=reader, Origin=self.SITE, Content_Type="application/json")
        self.assertEqual((st, json.loads(body)["prefs"]["theme"]), (200, "night"), body)
        self.assertEqual(json.loads(as_("/api/prefs", Cookie=reader)[2])["prefs"],
                         {"kura.previewpane": "false", "theme": "night"})
        self.assertEqual(json.loads(as_("/api/prefs", Cookie=other)[2])["prefs"], {})       # one principal's alone
        self.assertEqual(json.loads(as_("/api/prefs", Tailscale_User_Login="owner@test")[2])["prefs"], {})
        agent = {"Authorization": "Bearer " + self.tokens["mcp"]}
        st, _, body = send("/api/prefs", json.dumps({"prefs": {"theme": "day"}}).encode(), "PUT",
                           Content_Type="application/json", **agent)
        self.assertEqual(st, 200, body)                                    # a token needs no Origin
        self.assertEqual(json.loads(as_("/api/prefs", **agent)[2])["prefs"], {"theme": "day"})
        self.assertEqual(json.loads(as_("/api/prefs", Cookie=reader)[2])["prefs"]["theme"], "night")
        st, _, _ = send("/api/prefs", json.dumps({"prefs": {"theme": None}}).encode(), "PUT",
                        Content_Type="application/json", **agent)
        self.assertEqual(json.loads(as_("/api/prefs", **agent)[2])["prefs"], {})
        st, _, _ = send("/api/prefs", json.dumps({"prefs": {"Bad Key": "x"}}).encode(), "PUT",
                        Content_Type="application/json", **agent)
        self.assertEqual(st, 400)
        self.assertEqual(oct(os.stat(kura.PREFS_DB).st_mode & 0o777), "0o600")

    def test_prefs_need_read(self):
        nobody = session_of(self.sign_in("nobody", "lantern-nobody")[1])   # signed in, but no kura grant
        self.assertTrue(nobody)
        self.assertEqual(as_("/api/prefs", Cookie=nobody)[0], 403)
        self.assertEqual(send("/api/prefs", b'{"prefs": {}}', "PUT", Cookie=nobody, Origin=self.SITE,
                              Content_Type="application/json")[0], 403)
        self.assertEqual(as_("/api/prefs", Authorization="Bearer " + self.tokens["niwa"])[0], 403)
        self.assertEqual(as_("/api/prefs")[0], 401)
        self.assertEqual(send("/api/prefs", b'{"prefs": {}}', "PUT", Content_Type="application/json")[0], 401)

    def test_routes(self):
        self.assertEqual(send("/api/search", b"")[0], 405)                 # Kura is read-only
        self.assertEqual(send("/n/Projects/Lantern", b"", "PUT")[0], 405)
        self.assertEqual(send("/api/prefs", b"", "POST")[0], 405)
        self.assertEqual(send("/signin", b"", "PUT")[0], 405)
        st, _, _ = send("/signin", b"x" * (8 * 1024), Origin=self.SITE, Content_Type=self.FORM)
        self.assertEqual(st, 413)
        saved, kura.IDENTITY = kura.IDENTITY, None                         # no identity file: as before
        try:
            for path in ("/signin", "/signout", "/api/pair"):
                self.assertEqual(send(path, b"", Origin=self.SITE)[0], 404, path)
            self.assertEqual(send("/api/prefs", b"{}", "PUT", Origin=self.SITE, Content_Type="application/json")[0], 403)
            self.assertEqual(get("/api/prefs", user="stranger@test")[0], 403)   # prefs sit behind the old gate
            self.assertEqual(get("/signin")[0], 404)
            self.assertEqual(get("/signin", user="stranger@test")[0], 403)  # the old gate first, as before
            self.assertEqual(send("/api/search", b"")[0], 405)
        finally:
            kura.IDENTITY = saved


class PrefsWithoutIdentityTest(unittest.TestCase):
    """No identity file: the one person KURA_USERS admits (identity.ambient, keyed ts:<hash> of the login) keeps theme
    and text size on the server; pages point machiya.js at /api/prefs. Nobody else gets in, nobody is named."""

    def setUp(self):
        self.saved = kura.PREFS_DB
        kura.PREFS_DB = os.path.join(TMP, "ambient-prefs-%s.sqlite3" % self._testMethodName)

    def tearDown(self):
        kura.PREFS_DB = self.saved

    def put(self, body, **headers):
        h = {"Tailscale_User_Login": "owner@test", "Content_Type": "application/json", "Origin": "https://kura.test"}
        h.update(headers)
        return send("/api/prefs", json.dumps(body).encode(), "PUT", **h)

    def test_the_owner_keeps_preferences(self):
        self.assertIsNone(kura.IDENTITY)
        st, _, body = self.put({"prefs": {"theme": "day", "text_size": "large"}})
        self.assertEqual(st, 200, body)
        self.assertEqual(getj("/api/prefs")[1]["prefs"], {"theme": "day", "text_size": "large"})
        self.assertEqual(self.put({"prefs": {"theme": "night"}}, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.put({"prefs": {"theme": "night"}}, Tailscale_User_Login="stranger@test")[0], 403)
        self.assertEqual(get("/api/prefs", user=None)[0], 403)
        import sqlite3
        with contextlib.closing(sqlite3.connect(kura.PREFS_DB)) as db:
            keys = {r[0] for r in db.execute("SELECT principal FROM prefs")}
        self.assertEqual(keys, {identity.tailscale_uid("owner@test")})               # no email in the database

    def test_open_mode_over_plain_http(self):
        """KURA_AUTH=open on localhost without KURA_PUBLIC_URL: the request's own (allowed) Host is the origin, so a
        prefs PUT from the page works over http; a page on another name never gets past the Host check."""
        saved = (kura.AUTH, kura.ORIGINS, kura.SECURE)
        kura.AUTH, kura.ORIGINS, kura.SECURE = "open", (), False
        here = BASE.split("//", 1)[1]
        try:
            st, _, body = self.put({"prefs": {"theme": "night"}}, Origin="http://" + here)
            self.assertEqual(st, 200, body)
            self.assertEqual(self.put({"prefs": {"theme": "day"}}, Origin="http://evil.example")[0], 403)
            self.assertEqual(self.put({"prefs": {"theme": "day"}}, Origin="http://evil.example", Host="evil.example")[0], 403)
        finally:
            kura.AUTH, kura.ORIGINS, kura.SECURE = saved

    def test_the_hosted_shiori_may_write(self):
        """Shiori serves Kura's /api/prefs at /kura/ on its own origin: its address in MACHIYA_ROOMS counts for a prefs
        PUT, and only there (sign-out keeps to Kura's own origin)."""
        os.environ["MACHIYA_ROOMS"] = "shiori=https://shiori.test,kura=https://kura.test"
        try:
            self.assertEqual(self.put({"prefs": {"theme": "day"}}, Origin="https://shiori.test")[0], 200)
            self.assertEqual(self.put({"prefs": {"theme": "day"}}, Origin="https://other.test")[0], 403)
        finally:
            del os.environ["MACHIYA_ROOMS"]
        self.assertEqual(self.put({"prefs": {"theme": "day"}}, Origin="https://shiori.test")[0], 403)

    def test_pages_sync_and_name_nobody(self):
        for path in ("/", "/n/Projects/Lantern", "/settings"):
            body = get(path)[1]
            self.assertIn('<meta name="machiya-prefs" content="/api/prefs">', body, path)
            self.assertNotIn("Signed in as", body, path)                 # no identity file: no account to show
        self.assertIn("notes open beside the list.", get("/settings")[1])
        self.assertIn('data-prefs-state="room"', get("/settings")[1])           # Kura's own store, named by no one


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()
    kura.state.index.db.close()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
