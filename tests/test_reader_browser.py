"""The reader in a real browser: dates in tables, in Chromium and WebKit.

Needs Playwright for Python; without it, or without one of its browsers, those tests skip. KURA_TEST_APP names another
app/ to run them against (an older version, to see a test fail there). It starts a Kura of its own, on a random port."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("KURA_TEST_APP") or os.path.join(HERE, "..", "app")
WIDE, PHONE = {"width": 1440, "height": 900}, {"width": 393, "height": 852}
WAIT = 8000


def notes():
    return {
        "personal/Logs/Dates.md":
            "# Dates\n\n| Date | Change | Details |\n|---|---|---|\n"
            "| 2026-11-27 | Ordered the second set from the shop on the corner | Measure twice, then write the number down here, since "
            "the pencil mark never survives the winter in the shed |\n"
            "| [[2026-11-24]] | From 2026-11-20 on, one a week until the box is empty and the shelf is clear | done |\n",
        "personal/Logs/Wide.md": "# Wide\n\n|%s\n|%s\n|%s\n" % (
            "".join(" Try %d |" % i for i in range(12)), "---|" * 12, " 2026-11-27 |" * 12),
        "personal/Logs/2026-11-24.md": "A day.\n",
    }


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
               KURA_VAULTS="personal=%s#personal" % repo, PYTHONDONTWRITEBYTECODE="1")
    SERVER = subprocess.Popen([sys.executable, "kura.py"], cwd=APP, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    BASE = "http://127.0.0.1:%d" % port
    unittest.addModuleCleanup(shutil.rmtree, WORK, True)
    unittest.addModuleCleanup(SERVER.wait)
    unittest.addModuleCleanup(SERVER.terminate)
    for _ in range(100):
        try:
            with urllib.request.urlopen(BASE + "/f/Logs", timeout=2) as r:
                if b"Dates" in r.read():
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


class DatesChromium(Dates, unittest.TestCase):
    pass


class DatesWebKit(Dates, unittest.TestCase):
    engine = "webkit"


if __name__ == "__main__":
    unittest.main()
