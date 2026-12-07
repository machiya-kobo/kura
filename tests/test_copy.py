"""Kura's own words and styles stay plain (Machiya's docs/voice.md and style guide): no emoji, no marketing verbs, no
"Built with"/"Powered by" line, and in kura.css no shouting labels, animations or gradients. python3 -m unittest
tests.test_copy (stdlib only).

It reads app/*.py, app/static/*.js and app/static/*.css as text, comments included, but not app/vaultkit/ (vendored:
fix it in Machiya) or app/static/mermaid.min.js (a vendored library). The test prints the path, line and text of
every finding.

When it fails: say it plainly, or drop it. A normal state gets no badge, and copy talks about the reader's task. ALLOWED
is only for something that has to stay, each entry with its reason; don't add one to silence a finding.
"""
import fnmatch
import glob
import os
import re
import unittest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
VENDORED = {"app/static/mermaid.min.js"}

# Characters that render as emoji: the pictographs (U+1F000 to U+1FAFF), the misc symbols and dingbats (U+2600 to
# U+27BF), the arrows and stars block (U+2B00 to U+2BFF) and the emoji variation selector. Plain arrows (→), the
# ellipsis and the middle dot are fine.
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]+)\}|\\U([0-9a-fA-F]{8})|\\u([0-9a-fA-F]{4})")      # "\u2705" in a string
# voice.md's "not salesy" list, and the verbs the UI-smells review names
MARKETING = re.compile(r"\b(elevat(?:e|es|ed|ing)|supercharg\w*|unleash\w*|streamlin\w*|seamless\w*|effortless\w*|"
                       r"empower\w*|unlock\w*|powerful\w*|intuitive\w*|next-generation)\b", re.I)
CREDIT = re.compile(r"\b(built with|powered by)\b", re.I)                # the stack is not the reader's task
CSS = re.compile(r"text-transform\s*:\s*uppercase|@keyframes|linear-gradient\(", re.I)

# (path glob, the exact text allowed, why). The allowed text is cut out of a line before it is checked, so anything
# else on that line still counts. Keep this list short and give every entry a reason.
ALLOWED = [
    ("app/static/kura.js", "✕",
     "the close glyph of the full-size diagram dialog (U+2715, text presentation, not an emoji); it carries an "
     "aria-label"),
]


def files():
    paths = glob.glob(os.path.join(ROOT, "app", "*.py")) + glob.glob(os.path.join(ROOT, "app", "static", "*.js")) + \
        glob.glob(os.path.join(ROOT, "app", "static", "*.css"))
    return sorted(rel for rel in (os.path.relpath(p, ROOT) for p in paths) if rel not in VENDORED)


def allowed_cut(rel, line):
    for pattern, text, _why in ALLOWED:
        if fnmatch.fnmatch(rel, pattern):
            line = line.replace(text, "")
    return line


def unescape(line):
    """The characters a line's \\uXXXX, \\u{X…} and \\UXXXXXXXX escapes stand for (a JS or Python string's emoji)."""
    out = ""
    for m in ESCAPE.finditer(line):
        try:
            out += chr(int(next(g for g in m.groups() if g), 16))
        except (ValueError, OverflowError):
            pass
    return out


def findings(rel, text):
    """[(line number, what, the text found)] for one file's text."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        line = allowed_cut(rel, line)
        for m in EMOJI.finditer(line + unescape(line)):
            out.append((n, "emoji", "U+%04X" % ord(m.group())))
        for m in MARKETING.finditer(line):
            out.append((n, "marketing word", m.group()))
        for m in CREDIT.finditer(line):
            out.append((n, "credit line", m.group()))
        if rel.endswith(".css"):
            for m in CSS.finditer(line):
                out.append((n, "decoration", m.group()))
    return out


class CopyTest(unittest.TestCase):
    def test_the_scan_covers_kuras_own_files_only(self):
        found = files()
        for want in ("app/kura.py", "app/pages.py", "app/shell.py", "app/static/kura.js", "app/static/kura.css"):
            self.assertIn(want, found)
        self.assertFalse([p for p in found if p.startswith("app/vaultkit/") or p in VENDORED], found)

    def test_the_checks_catch_what_they_should(self):
        cases = [("app/x.py", 'title = "Notes \U0001F680"', "emoji"),
                 ("app/x.py", 'ok = "\\u2705 done"', "emoji"),
                 ("app/static/x.js", 'label = "\\u{1F525} Hot"', "emoji"),
                 ("app/x.py", "Unlock your notes", "marketing word"),
                 ("app/x.py", "a seamless sync", "marketing word"),
                 ("app/x.py", "Elevate your reading", "marketing word"),
                 ("app/x.py", "<footer>Powered by Python</footer>", "credit line"),
                 ("app/x.py", "Built with care", "credit line"),
                 ("app/static/x.css", ".eyebrow { text-transform: uppercase; }", "decoration"),
                 ("app/static/x.css", "@keyframes pulse { }", "decoration"),
                 ("app/static/x.css", "background: linear-gradient(90deg, red, blue);", "decoration")]
        for rel, line, what in cases:
            self.assertEqual([f[1] for f in findings(rel, line)], [what], line)
        for rel, line in (("app/x.py", "Search → Preview · Loose Notes…"), ("app/x.py", "lock.release()"),
                          ("app/static/x.js", 'back.textContent = "\\u2039";'), ("app/x.py", "蔵"),
                          ("app/static/x.css", ".x { transform: rotate(90deg); }"),
                          ("app/static/kura.js", 'close.textContent = "✕";')):
            self.assertEqual(findings(rel, line), [], line)

    def test_no_emoji_marketing_or_decoration(self):
        bad = []
        for rel in files():
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                bad += ["%s:%d: %s %r" % (rel, n, what, text) for n, what, text in findings(rel, f.read())]
        self.assertEqual(bad, [], "plain copy and styles (tests/test_copy.py says how to fix):\n" + "\n".join(bad))

    def test_every_allowance_is_used_and_explained(self):
        for pattern, text, why in ALLOWED:
            self.assertTrue(why.strip(), text)
            used = False
            for rel in files():
                if fnmatch.fnmatch(rel, pattern):
                    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                        used = used or text in f.read()
            self.assertTrue(used, "ALLOWED entry no longer needed: %r in %s" % (text, pattern))


if __name__ == "__main__":
    unittest.main()
