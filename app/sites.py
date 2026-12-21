"""Kura's vaults ("sites"): the default vault, shared vaults and private vaults (docs/contracts/kura-api.md, "Vaults").

KURA_VAULTS="personal=/vault#personal, team+shared:Team=/vault#team, work:Work=/vault#work, notes=https://host/owner/notes.git#"
  name[+flag][:Title]=source#subdir, comma-separated. The first is the default vault; name is [a-z0-9-]+ and not "v"
  (the URL prefix). The one flag is +shared, on any vault but the default (FLAGS); it goes on the name, not the title,
  because a title is free text. source is a local directory (a mounted checkout, read-only) or a git URL (Kura
  clones it under KURA_REPO_DIR, once per distinct URL). Unset: KURA_REPO_* describe one vault, called
  notes (DEFAULT_NAME), whose folder is KURA_REPO_SUBDIR (default: the repo root).
Options per vault: KURA_VAULT_<NAME>_OBSIDIAN (the vault's name in Obsidian; default: its folder, else its name).

The default vault lives at /n/… as before; every other vault at /v/<name>/…. A vault without +shared is private (fail
closed: that is every vault of a KURA_VAULTS written before the flag): never pushed to Nogon, never stored on a device
(Cache-Control: no-store), no external links, no feed, API-visible only when asked for. A shared vault is treated like
the default vault in all of that, at its /v/<name>/ addresses. Niwa and Konbini read one vault each (the default), so
no other vault gets their links, shared or not.
"""
import hashlib
import os
import re

from vaultkit import Git, Mirror, Vault, read_secret
from vaultkit.front import PHONE_CONFLICT, _str, note_front
from vaultkit.notes import SKIP_DIRS, Note, read_file, read_notes

NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*$")
FLAGS = ("shared",)
# "v" is the URL prefix; "default" and "shared" are words in an identity grant's vaults (vaultkit.identity), so a
# vault with either name would be granted to every principal that may read the default or the shared vaults.
RESERVED = ("v", "default", "shared")


def check_note(rel, fm, text):
    """Raise for a note that would break the index or an answer: every field Kura lists has to be readable and sendable
    (front matter can hold a number too long to print, or half a character)."""
    n = Note(rel, fm, text)
    "\n".join([n.rel, n.title, n.planted, n.description, _str(fm.get("project"))] + n.tags).encode("utf-8")


DEFAULT_NAME, DEFAULT_TITLE = "notes", "Notes"      # the one vault of an install without KURA_VAULTS


class Site(Vault):
    """A vaultkit.Vault plus what Kura knows about it. `prefix` goes before /n/, /f/, /t/, /a/ in every link."""

    def __init__(self, source, subdir, name, title, default, obsidian="", shared=False):
        super().__init__(source.dir, subdir, git=source.git.run)
        self.checkout, self.name, self.title, self.default = source, name, title, default
        self.shared = bool(shared) and not default
        self.private = not default and not self.shared
        self.prefix = "" if default else "/v/" + name
        self.obsidian = obsidian or os.path.basename(subdir) or name
        self.head, self.synced_at, self.error, self.ready = "", None, None, False
        self.indexed = ""               # the commit whose index finished (State.sync): any other is still to be read
        self.skipped = []               # the notes that could not be read, by path: left out, the rest is served
        self.notes, self.by_name, self.assets, self.backlinks, self.tended, self.tended_at = {}, {}, {}, {}, {}, {}

    def load(self, head):
        """Build the index at commit `head`. The one place that does: the sync thread's."""
        self.revision = head
        super().index()

    def index(self):
        """Called by vaultkit and the pages before they read. The index is what load() last finished: a request never
        builds it, so one that failed can't fail the request too."""

    def source(self):
        """read_notes, minus the notes that can't be read (`skipped`): one bad note never stops the vault."""
        self.skipped = []
        try:
            found = read_notes(self.root)
        except Exception:               # it doesn't say which note: read them one at a time
            found = self.read_each()
        out = []
        for rel, fm, text in found:
            try:
                check_note(rel, fm, text)
            except Exception as err:
                self.skip(rel, err)
            else:
                out.append((rel, fm, text))
        return out

    def read_each(self):
        """What read_notes gives, in its order (the first note seen wins a wikilink name), without what fails."""
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
            for name in filenames:
                if name.endswith(".md") and PHONE_CONFLICT not in name:
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, self.root)
                    try:
                        text = read_file(full)          # None: a symlink or not a file, as in read_notes
                        if text is not None:
                            out.append((rel, note_front(text) or {}, text))
                    except Exception as err:
                        self.skip(rel, err)
        return out

    def skip(self, rel, err):
        """Note a skipped note: its path, and the kind of error only (the message can quote the note)."""
        rel = rel.encode("utf-8", "replace").decode("utf-8")
        self.skipped.append(rel)
        print("kura: skipped a note of %s that can't be read: %r (%s)" % (self.name, rel, type(err).__name__), flush=True)


# A mirror's `git reset --hard` writes a reflog, which needs a committer identity; without one git looks up the host's
# fully qualified name, and on a host whose name doesn't resolve that stalls every sync (76 s on a test NetBSD).
IDENT = {"GIT_AUTHOR_NAME": "kura", "GIT_AUTHOR_EMAIL": "kura@localhost",
         "GIT_COMMITTER_NAME": "kura", "GIT_COMMITTER_EMAIL": "kura@localhost"}


def mirror_of(url, dir, branch, token, user):
    m = Mirror(url, dir, branch, token, user)
    m.env = dict(m.env or {}, **IDENT)
    return m


class Source:
    """One git checkout, shared by the vaults inside it (an update fetches it once)."""

    def __init__(self, git, dir, mirror):
        self.git, self.dir, self.mirror = git, dir, mirror
        self.head, self.error = "", None

    def update(self):
        self.head = self.git.update()[0] if self.mirror else self.git.head()
        if self.mirror and self.git.failed:     # the clone, fetch or reset didn't finish: not "synced" (MACH-F-4)
            raise RuntimeError("the vault could not be updated: %s" % self.git.failed)
        return self.head


def parse(raw):
    """KURA_VAULTS -> [(name, title, source, subdir, shared)]. Refuses to start on anything it can't read, and on
    a flag it doesn't know or +shared on the default vault (which is never private, so the flag would say nothing)."""
    out = []
    for part in (raw or "").split(","):
        if not part.strip():
            continue
        head, sep, rest = part.partition("=")
        if not sep or not rest.strip():
            raise SystemExit("kura: KURA_VAULTS entry %r is not name[+shared][:Title]=source#subdir" % part.strip())
        name, _, title = head.strip().partition(":")
        name, *flags = name.strip().split("+")
        name, title, flags = name.strip(), title.strip(), [f.strip() for f in flags]
        for flag in flags:
            if flag not in FLAGS:
                raise SystemExit("kura: KURA_VAULTS: %r: unknown flag +%s (there is only +shared)" % (name, flag))
        if any(title.endswith("+" + f) for f in FLAGS):         # name:Title+shared would quietly be a private "Title+shared"
            raise SystemExit("kura: KURA_VAULTS: %r: a flag goes on the name: %s+shared:Title" % (name, name))
        if flags and not out:
            raise SystemExit("kura: KURA_VAULTS: %r is the default vault, which is never private: no +shared" % name)
        if not NAME_RE.match(name) or name in RESERVED:
            raise SystemExit("kura: KURA_VAULTS: %r is not a vault name (lowercase letters, digits, -; not v, default "
                             "or shared)" % name)
        if any(name == o[0] for o in out):
            raise SystemExit("kura: KURA_VAULTS: %r twice" % name)
        source, _, subdir = rest.strip().partition("#")
        out.append((name, title or name.replace("-", " ").title(), source.strip(), subdir.strip().strip("/"),
                    "shared" in flags))
    return out


def build(env, repo_url, repo_dir, subdir, branch, token_file, user):
    """-> ([Site], [Source]) from the environment; the first site is the default vault."""
    entries = parse(env.get("KURA_VAULTS"))
    token = read_secret(token_file)
    sources = {}

    def source_of(spec):
        if spec not in sources:
            if re.match(r"^[a-z][a-z0-9+.-]*://|^git@", spec):        # a git URL: clone it under repo_dir
                dir = os.path.join(repo_dir, hashlib.sha1(spec.encode()).hexdigest()[:10])
                sources[spec] = Source(mirror_of(spec, dir, branch, token, user), dir, True)
            else:                                                       # a directory, used as it is
                sources[spec] = Source(Git(spec), spec, False)
        return sources[spec]

    if not entries:                                                    # KURA_REPO_* describe one vault
        if repo_url:
            src = Source(mirror_of(repo_url, repo_dir, branch, token, user), repo_dir, True)
        else:
            src = Source(Git(repo_dir), repo_dir, False)
        sources[repo_url or repo_dir] = src
        entries = [(DEFAULT_NAME, DEFAULT_TITLE, None, subdir, False)]
        made = [(e, src) for e in entries]
    else:
        made = [(e, source_of(e[2])) for e in entries]
    sites = []
    for i, ((name, title, _, sub, shared), src) in enumerate(made):
        key = "KURA_VAULT_%s_OBSIDIAN" % name.upper().replace("-", "_")
        sites.append(Site(src, sub, name, title, i == 0, env.get(key, "").strip(), shared))
    return sites, list(sources.values())
