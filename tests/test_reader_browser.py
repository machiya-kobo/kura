"""The reader in a real browser: the preview pane's steps (Back and Forward) and dates in tables, in Chromium and WebKit.

Needs Playwright for Python; without it, or without one of its browsers, those tests skip. KURA_TEST_APP names another
app/ to run them against (an older version, to see a test fail there). It starts a Kura of its own, on a random port."""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    sync_playwright = None

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("KURA_TEST_APP") or os.path.join(HERE, "..", "app")
WIDE, PHONE = {"width": 1440, "height": 900}, {"width": 393, "height": 852}
WAIT = 20000
LONG = "\n\n".join("Paragraph %d: measure twice, then write the number down here." % i for i in range(60))
NAMES = ["Kiln", "Lathe", "Mast", "Needle", "Oven", "Press"]


def notes():
    out = {"personal/Notes/%s.md" % n: "---\ntitle: %s\n---\n# %s\n\nSee [[%s]].\n\n%s\n"
           % (n, n, NAMES[(i + 1) % len(NAMES)], LONG) for i, n in enumerate(NAMES)}
    out["personal/Notes/Diagram.md"] = "# Diagram\n\n```mermaid\nflowchart TD\n  A-->B-->C-->D-->E-->F\n```\n\n%s\n" % LONG
    out["personal/Logs/Dates.md"] = (
        "# Dates\n\n| Date | Change | Details |\n|---|---|---|\n"
        "| 2026-11-27 | Ordered the second set from the shop on the corner | Measure twice, then write the number down here, since "
        "the pencil mark never survives the winter in the shed |\n"
        "| [[2026-11-24]] | From 2026-11-20 on, one a week until the box is empty and the shelf is clear | done |\n")
    out["personal/Logs/Wide.md"] = "# Wide\n\n|%s\n|%s\n|%s\n" % (
        "".join(" Try %d |" % i for i in range(12)), "---|" * 12, " 2026-11-27 |" * 12)
    out["personal/Logs/2026-11-24.md"] = "A day.\n"
    out["personal/Archive/Old one.md"] = "# Old one\n\nLong ago.\n"
    out["personal/Archive/Old two.md"] = "# Old two\n\nLong ago.\n"
    out["work/Plans/Budget.md"] = "# Budget\n\nSee [[Lathe]] and [[Roster]].\n"
    out["work/Plans/Roster.md"] = "# Roster\n\nWho does what.\n"
    out["work/Plans/Lathe.md"] = "# Lathe\n\nThe work lathe.\n"
    return out


def setUpModule():
    global WORK, SERVER, BASE, PW
    if sync_playwright is None:
        raise unittest.SkipTest("no Playwright for Python")
    WORK = tempfile.mkdtemp(prefix="kura-browser-")
    repo = os.path.join(WORK, "vault")
    for rel, text in notes().items():
        path = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(git + args, cwd=repo, check=True, capture_output=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KURA_", "MACHIYA_"))}
    env.update(KURA_AUTH="open", KURA_BIND="127.0.0.1", KURA_PORT=str(port), KURA_POLL="3600", KURA_DB=os.path.join(WORK, "k.sqlite3"),
               KURA_VAULTS="personal=%s#personal, work:Work=%s#work" % (repo, repo), PYTHONDONTWRITEBYTECODE="1")
    SERVER = subprocess.Popen([sys.executable, "kura.py"], cwd=APP, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    BASE = "http://127.0.0.1:%d" % port
    unittest.addModuleCleanup(shutil.rmtree, WORK, True)
    unittest.addModuleCleanup(SERVER.wait)
    unittest.addModuleCleanup(SERVER.terminate)
    for _ in range(100):
        try:
            with urllib.request.urlopen(BASE + "/f/Notes", timeout=2) as r:
                if b"Kiln" in r.read():
                    break
        except OSError:
            pass
        time.sleep(0.1)
    else:
        raise RuntimeError("Kura didn't start")
    PW = sync_playwright().start()
    unittest.addModuleCleanup(PW.stop)


class InBrowser:
    engine = "chromium"

    @classmethod
    def setUpClass(cls):
        try:
            cls.browser = getattr(PW, cls.engine).launch()
        except Exception as err:
            raise unittest.SkipTest("no %s: %s" % (cls.engine, str(err).splitlines()[0]))
        cls.addClassCleanup(cls.browser.close)

    def open(self, path, size=WIDE, **kw):
        ctx = self.browser.new_context(viewport=size, service_workers="block", **kw)
        self.addCleanup(ctx.close)
        ctx.set_default_timeout(WAIT)
        page = ctx.new_page()
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(page.errors, []))
        page.goto(BASE + path)
        return page

    def until(self, page, js, arg=None):
        """Wait until `js` (a function) is true: Playwright's own wait_for_function needs eval, which Kura's CSP refuses."""
        end = time.monotonic() + WAIT / 1000
        while True:
            try:
                if page.evaluate(js, arg):
                    return
            except PlaywrightError:                                  # between two pages
                pass
            if time.monotonic() > end:
                self.fail("never true at %s: %s (%r)" % (page.url, js, arg))
            page.wait_for_timeout(30)


class Steps(InBrowser):
    """Each note opened in the preview pane is a step for Back and Forward (0.21.3)."""

    def row(self, page, name):
        page.locator(".klist a.kn[href$='/%s']" % name).click()

    def shows(self, page, name, title=None, selected=True):
        """The pane shows `name`, its row (if the list has one) is the only one selected, and the tab says so too."""
        try:
            self.until(page, "n => document.querySelector('.kpreview h1')?.textContent === n"
                             " && !document.querySelector('.kpreview.loading')", name)
        except AssertionError:
            self.fail("the pane shows %r, not %r, at %s" % (page.evaluate(
                "document.querySelector('.kpreview h1')?.textContent"), name, page.url))
        if selected:
            self.until(page, "n => [...document.querySelectorAll('.klist .kn.sel')].map(a => a.pathname.split('/').pop()).join() === n", name)
        if title:
            self.until(page, "t => document.title === t", title)

    def tops(self, page):
        return page.evaluate("['.kpreview', '.klist'].map(s => Math.round(document.querySelector(s).scrollTop))")

    def scroll(self, page, sel, top):
        page.evaluate("([s, t]) => document.querySelector(s).scrollTo(0, t)", [sel, top])
        self.until(page, "([s, t]) => Math.abs(document.querySelector(s).scrollTop - t) < 2", [sel, top])

    def start(self, path="/f/Notes"):
        page = self.open("/recent")
        page.goto(BASE + path)
        return page, page.locator(".kpreview h1").text_content()

    def others(self, first):
        return [n for n in NAMES if n != first]

    def test_back_and_forward_go_through_the_notes(self):
        page, first = self.start()
        a, b = self.others(first)[:2]
        self.row(page, a)
        self.shows(page, a, a + " - Kura")
        self.scroll(page, ".kpreview", 500)
        self.row(page, b)
        self.shows(page, b, b + " - Kura")
        self.assertEqual(self.tops(page)[0], 0)
        self.scroll(page, ".kpreview", 300)
        page.go_back()
        self.shows(page, a, a + " - Kura")
        self.assertEqual(self.tops(page)[0], 500)
        page.go_back()
        self.shows(page, first, "Notes - Kura")
        self.assertNotIn("p=", page.url)
        page.go_forward()
        page.go_forward()
        self.shows(page, b, b + " - Kura")
        self.assertEqual(self.tops(page)[0], 300)
        for _ in range(3):
            page.go_back()
        page.wait_for_url(BASE + "/recent")                          # and then the page before the list

    def test_a_link_in_the_pane_is_a_step(self):
        page, first = self.start("/?p=Notes/Kiln")
        page.locator(".kpreview .nbody a.wikilink").click()
        self.shows(page, "Lathe")
        page.locator(".kpreview .nbody a.wikilink").click()
        self.shows(page, "Mast")
        page.go_back()
        self.shows(page, "Lathe", "Lathe - Kura")
        page.go_back()
        self.shows(page, "Kiln", "Kiln - Kura")

    def test_the_same_note_twice_is_one_step(self):
        page, first = self.start()
        a = self.others(first)[0]
        steps = page.evaluate("history.length")
        self.row(page, first)                                        # already in the pane: only its address is new
        page.wait_for_url(re.compile("p="))
        self.assertEqual(page.evaluate("history.length"), steps)
        self.row(page, a)
        self.shows(page, a)
        self.row(page, a)
        page.locator(".klist a.kn[href$='/%s']" % a).dblclick()
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("history.length"), steps + 1)
        page.go_back()
        self.shows(page, first)

    def test_reload_keeps_the_note_the_place_and_the_steps(self):
        page, first = self.start()
        a, b = self.others(first)[:2]
        for n in (a, b):
            self.row(page, n)
            self.shows(page, n)
            self.scroll(page, ".kpreview", 400)
        page.reload()
        self.shows(page, b, b + " - Kura")
        self.until(page, "() => Math.abs(document.querySelector('.kpreview').scrollTop - 400) < 2")
        page.go_back()
        self.shows(page, a, a + " - Kura")
        self.until(page, "() => Math.abs(document.querySelector('.kpreview').scrollTop - 400) < 2")
        page.go_back()
        self.shows(page, first, "Notes - Kura")

    def test_back_from_another_page_finds_the_note(self):
        page, first = self.start()
        a, b = self.others(first)[:2]
        for n in (a, b):
            self.row(page, n)
            self.shows(page, n)
        self.scroll(page, ".kpreview", 350)
        page.evaluate("() => document.querySelector('.kopen').click()")          # Playwright's click would scroll up to it first
        page.wait_for_url(BASE + "/n/Notes/" + b)
        page.go_back()
        self.shows(page, b, b + " - Kura")
        self.until(page, "() => Math.abs(document.querySelector('.kpreview').scrollTop - 350) < 2")
        page.go_back()
        self.shows(page, a)

    def test_a_search_typed_while_a_note_is_open(self):
        page, first = self.start()
        a = self.others(first)[0]
        self.row(page, a)
        self.shows(page, a)
        page.locator("form.searchbar input[type=search]").fill("budget OR kiln")
        page.locator("form.searchbar input[type=search]").fill("measure")
        page.wait_for_selector(".live-main", state="attached")
        hit = page.locator(".kpreview h1").text_content()
        other = [n for n in NAMES if n not in (hit, a)][0]
        self.row(page, other)
        self.shows(page, other, other + " - Kura")
        page.go_back()                                               # the results as they came
        self.shows(page, hit, "measure - Kura")
        self.assertIn("q=measure", page.url)
        page.go_back()                                               # the folder, and the note that was open in it
        page.wait_for_url(re.compile("/f/Notes"))
        self.shows(page, a, a + " - Kura")
        self.until(page, "() => !document.querySelector('.live-main')")

    def test_the_place_is_kept_through_a_search(self):
        page, first = self.start()
        a = self.others(first)[0]
        self.row(page, a)
        self.shows(page, a)
        self.scroll(page, ".kpreview", 420)
        page.locator("form.searchbar input[type=search]").fill("roster OR diagram")
        self.until(page, "() => document.querySelector('.live-main')")
        page.go_back()
        page.wait_for_url(re.compile("/f/Notes"))
        self.shows(page, a, a + " - Kura")
        self.until(page, "() => Math.abs(document.querySelector('.kpreview').scrollTop - 420) < 2")

    def test_back_twice_through_a_search(self):
        """Back over live results reloads the page: a second Back before that is done must not leave the results at the folder's address."""
        page, first = self.start()
        a = self.others(first)[0]
        self.row(page, a)
        self.shows(page, a)
        page.locator("form.searchbar input[type=search]").fill("measure")
        self.until(page, "() => document.querySelector('.live-main')")
        page.locator(".klist a.kn:not(.sel)").first.click()
        self.until(page, "() => location.search.includes('p=')")
        page.evaluate("() => { history.back(); setTimeout(() => history.back(), 30); }")
        self.until(page, "() => location.pathname === '/f/Notes' && !document.querySelector('.live-main')")
        self.shows(page, a, a + " - Kura")

    def test_a_new_search_on_the_search_page(self):
        """The search page puts each new search in place of the last: Back to an older one must show its results."""
        page, _ = self.start("/search?q=kiln")
        page.locator(".klist a.kn[href$='/Press']").click()          # it links to Kiln
        self.shows(page, "Press")
        page.locator("form.searchbar input[type=search]").fill("roster OR diagram")
        page.locator("form.searchbar input[type=search]").fill("diagram")
        page.wait_for_url(re.compile("q=diagram"))
        self.shows(page, "Diagram")
        page.go_back()
        self.until(page, "() => document.querySelector('.klist a.kn[href$=\"/Kiln\"]')")
        self.assertIn("q=kiln", page.url)
        self.shows(page, "Kiln")

    def test_a_note_that_cannot_load(self):
        page, first = self.start()
        a, b, c = self.others(first)[:3]
        self.row(page, a)
        self.shows(page, a)
        self.row(page, b)
        self.shows(page, b)
        page.route("**/preview/**", lambda r: r.abort())
        page.go_back()                                               # read on this page before: it needs no network
        self.shows(page, a)
        page.go_forward()
        self.shows(page, b)
        self.row(page, c)                                            # a new one opens the plain way
        page.wait_for_url(BASE + "/n/Notes/" + c)
        page.go_back()
        self.shows(page, b)

    def test_back_to_a_note_that_cannot_load(self):
        """After a reload the pane has to fetch it: when that fails its own page takes the step's place, and the steps around stay."""
        page, first = self.start()
        a, b = self.others(first)[:2]
        for n in (a, b):
            self.row(page, n)
            self.shows(page, n)
        page.reload()
        self.shows(page, b)
        page.route("**/preview/**", lambda r: r.abort())
        page.go_back()
        page.wait_for_url(BASE + "/n/Notes/" + a)
        page.go_forward()
        self.shows(page, b)

    def test_quick_back_presses_the_last_one_wins(self):
        page, first = self.start()
        a, b, c = self.others(first)[:3]
        for n in (a, b, c):
            self.row(page, n)
            self.shows(page, n)
        page.reload()                                                # nothing is in memory: each step has to fetch
        self.shows(page, c)
        def slow(route):
            if route.request.url.endswith(b):
                time.sleep(0.4)
            route.continue_()
        page.route("**/preview/**", slow)
        page.evaluate("history.back(); setTimeout(() => history.back(), 60)")
        self.shows(page, a, a + " - Kura")
        page.wait_for_timeout(700)                                   # b's answer comes late and changes nothing
        self.shows(page, a, a + " - Kura")
        self.assertIn(a, page.url)

    def test_back_while_a_note_loads(self):
        page, first = self.start()
        a, b = self.others(first)[:2]
        self.row(page, a)
        self.shows(page, a)
        page.route("**/preview/**", lambda r: (time.sleep(0.4), r.continue_()))
        page.evaluate("n => { document.querySelector(`.klist a.kn[href$='/${n}']`).click(); setTimeout(() => history.back(), 60); }", b)
        self.shows(page, first)
        page.wait_for_timeout(700)
        self.shows(page, first, "Notes - Kura")

    def test_vaults(self):
        page, first = self.start("/v/work/f/Plans?p=Plans/Budget")
        page.locator(".kpreview .nbody a.wikilink", has_text="Lathe").click()
        self.shows(page, "Lathe", "Lathe · Work - Kura")
        self.assertIn("The work lathe", page.locator(".kpreview").text_content())
        page.go_back()
        self.shows(page, "Budget")
        # every vault: ?p= can't say which vault's note it is, the step can
        page.goto(BASE + "/search?q=lathe&vaults=all")
        self.shows(page, page.locator(".kpreview h1").text_content(), selected=False)
        for href, text in (("/v/work/n/Plans/Lathe", "The work lathe"), ("/n/Notes/Lathe", "Paragraph 1:")):
            page.locator(".klist a.kn[href='%s']" % href).click()
            self.until(page, "t => document.querySelector('.kpreview .nbody').textContent.includes(t)", text)
        page.go_back()
        self.until(page, "() => document.querySelector('.kpreview .nbody').textContent.includes('The work lathe')")
        page.reload()
        self.until(page, "() => document.querySelector('.kpreview .nbody').textContent.includes('The work lathe')")
        self.assertEqual(page.locator(".klist a.kn.sel").get_attribute("href"), "/v/work/n/Plans/Lathe")

    def test_back_to_the_empty_pane(self):
        page = self.open("/recent")
        page.goto(BASE + "/f/Archive")                               # an archive's list opens no note by itself
        page.locator(".kpreview .kempty").wait_for()
        page.locator(".klist a.kn").first.click()
        page.locator(".kpreview .kopen").wait_for()
        page.go_back()
        page.locator(".kpreview .kempty").wait_for()
        self.assertEqual(page.locator(".klist a.kn.sel").count(), 0)

    def test_the_place_waits_for_a_diagram(self):
        """A diagram is drawn after the note is shown, so the note is shorter at first."""
        page, _ = self.start()
        self.row(page, "Diagram")
        page.locator(".kpreview .mermaid-diagram svg").wait_for()
        bottom = page.evaluate("() => { const p = document.querySelector('.kpreview'); return Math.floor(p.scrollHeight - p.clientHeight); }")
        self.scroll(page, ".kpreview", bottom)
        self.row(page, "Oven")
        self.shows(page, "Oven")
        page.go_back()
        page.locator(".kpreview .mermaid-diagram svg").wait_for()
        self.until(page, "t => Math.abs(document.querySelector('.kpreview').scrollTop - t) < 3", bottom)
        page.reload()                                                # shown from the server: shorter until it's drawn again
        page.locator(".kpreview .mermaid-diagram svg").wait_for()
        self.until(page, "t => Math.abs(document.querySelector('.kpreview').scrollTop - t) < 3", bottom)

    def test_back_closes_an_open_menu(self):
        page, first = self.start()
        a = self.others(first)[0]
        self.row(page, a)
        self.shows(page, a)
        menus = page.locator("details.vaults, details.tabsheet")    # the shared script closes these on popstate
        self.assertEqual(menus.count(), 2)
        menus.evaluate_all("l => l.forEach((d) => { d.open = true; })")
        page.go_back()
        self.shows(page, first)
        self.assertEqual(menus.evaluate_all("l => l.map((d) => d.open)"), [False, False])

    def test_escape_in_the_vault_menu_keeps_the_place_on_the_keyboard(self):
        page = self.open("/f/Notes")
        menu = page.locator("details.vaults")
        menu.locator("summary").focus()
        page.keyboard.press("Enter")
        menu.locator("a").first.focus()
        page.keyboard.press("Escape")
        self.assertFalse(menu.evaluate("d => d.open"))
        self.assertTrue(menu.locator("summary").evaluate("s => s === document.activeElement"))
        menu.locator("summary").click()                              # and a click outside closes it, as before
        self.assertTrue(menu.evaluate("d => d.open"))
        page.locator(".klist").click(position={"x": 5, "y": 5})
        self.assertFalse(menu.evaluate("d => d.open"))

    def test_a_note_tapped_while_back_is_loading(self):
        """A note tapped while Back is still loading another one is a new step, from the step the browser is on."""
        page, first = self.start()
        a, b = self.others(first)[:2]
        for n in (a, b):
            self.row(page, n)
            self.shows(page, n)
        page.reload()
        self.shows(page, b)
        page.route("**/preview/**", lambda r: (time.sleep(0.4), r.continue_()))
        page.evaluate("n => { history.back(); setTimeout(() => document.querySelector(`.klist a.kn[href$='/${n}']`).click(), 100); }", b)
        page.wait_for_timeout(1200)
        self.shows(page, b, b + " - Kura")
        page.go_back()
        self.shows(page, a, a + " - Kura")

    def test_a_phone_opens_the_note_itself(self):
        page = self.open("/f/Notes", PHONE, has_touch=True)
        steps = page.evaluate("history.length")
        page.locator(".klist a.kn[href$='/Oven']").click()
        page.wait_for_url(BASE + "/n/Notes/Oven")
        self.assertEqual(page.evaluate("history.length"), steps + 1)
        page.go_back()
        page.wait_for_url(BASE + "/f/Notes")
        self.assertEqual(page.title(), "Notes - Kura")
        page.goto(BASE + "/f/Notes?p=Notes/Oven")                    # an address from a wide screen: here it is the list
        self.assertEqual(page.title(), "Notes - Kura")


DATES = """sel => {                                         // how many lines each ISO date in a table takes
  const out = [];
  for (const cell of document.querySelectorAll(sel + ' .nbody :is(td, th)')) {
    const w = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    while (w.nextNode()) for (const m of w.currentNode.data.matchAll(/\\d{4}-\\d{2}-\\d{2}/g)) {
      const r = document.createRange();
      r.setStart(w.currentNode, m.index); r.setEnd(w.currentNode, m.index + 10);
      out.push(new Set([...r.getClientRects()].map(x => Math.round(x.top))).size);
    }
  }
  return out;
}"""


class Dates(InBrowser):
    """An ISO date in a table cell stays on one line (0.21.3)."""

    def check(self, page, sel):
        self.assertEqual(page.evaluate(DATES, sel), [1, 1, 1])
        lines = page.evaluate("s => { const c = document.querySelectorAll(s + ' .nbody tr')[2].children[1], r = document.createRange();"
                              " r.selectNodeContents(c); return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size; }", sel)
        self.assertGreater(lines, 1)                                 # the text around a date still wraps

    def sideways(self, page):
        return page.evaluate("document.documentElement.scrollWidth - innerWidth")

    def test_a_note_on_the_phone_and_on_a_wide_screen(self):
        for size in (PHONE, WIDE):
            page = self.open("/n/Logs/Dates", size)
            self.check(page, "main")
            self.assertLessEqual(self.sideways(page), 0)

    def test_the_preview_pane(self):
        for width in (1440, 1100):
            self.check(self.open("/f/Logs?p=Logs/Dates", {"width": width, "height": 800}), ".kpreview")

    def test_a_table_too_wide_scrolls_and_the_page_does_not(self):
        for size in (PHONE, WIDE):
            page = self.open("/n/Logs/Wide", size)
            self.assertEqual(set(page.evaluate(DATES, "main")), {1})
            t = page.evaluate("() => { const t = document.querySelector('.nbody table'); return [t.scrollWidth, t.clientWidth]; }")
            self.assertGreater(t[0], t[1])
            self.assertLessEqual(self.sideways(page), 0)


class StepsChromium(Steps, unittest.TestCase):
    pass


class StepsWebKit(Steps, unittest.TestCase):
    engine = "webkit"


class DatesChromium(Dates, unittest.TestCase):
    pass


class DatesWebKit(Dates, unittest.TestCase):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
