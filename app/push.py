"""The vault push: every note Kura serves goes into Nogon as label `vault`, so Nogon's own UI and its extension
find notes next to the pages they cite. Notes stay in Nogon once pushed; Shiori reads notes from Kura's API instead.

- every note -> its Kura page, https://kura…/n/<slug> (project notes included; the card slug is kept in
  metadata.vault_card); a shared vault's notes -> https://kura…/v/<name>/n/<slug>, same label and metadata
- metadata follows Nogon's convention (source + <source>_* keys, as its importers do): source "vault", tags,
  vault_path, vault_published, vault_card and ignore_skip_rules. Plain `published` clashed with Nogon's own
  metadata.published (an RFC3339 date its extractor writes).
- the hister_docs table (in KURA_DB; it keeps its name from before Hister became Nogon: stored names stay) remembers
  what was pushed (URL + content hash), so a run pushes only new or changed notes and deletes the Nogon documents of
  notes that were deleted, renamed or moved to another URL. The hash covers DOC_V, the URL, the published flag and the
  text: bump DOC_V when the document's shape changes, and every note is re-sent once. A row's key is the note's path in
  the default vault, /v/<name>/<path> in a shared one (a path never starts with /).
- A delete Nogon refused is remembered and tried again at every sync until it works: a deleted note's row stays, and
  the old address of a note that moved gets a row of its own (LEFT + the URL, status "delete failed"). One delete that
  keeps failing, with a 5xx or a timeout too, never holds up the notes and the deletes after it (Nogon.down says when
  to stop).
- The same goes for a note whose add keeps failing for a reason that isn't about the note: nothing is recorded, it is
  sent again at every sync, and the ones after it go out.
- Private vaults are never pushed (run_once refuses them), and run() withdraws the documents of a vault that is no
  longer shared (made private, renamed or removed from KURA_VAULTS): fail closed.
- Nogon's skip rules are expected to refuse the rooms' own hosts (the extension must never capture Kura/Konbini/Niwa
  pages); vault documents carry metadata.ignore_skip_rules, the per-document override.
- Reconcile: Nogon can lose documents Kura believes it holds (a cleanup, a reset), and an unchanged note is never
  sent again. So a full run checks each `ok` row against Nogon (`HEAD /api/document?url=`; GET if HEAD isn't
  allowed) at start and then daily, forgets the rows whose document is gone, and the same run sends them again
  (`push.missing` in /api/status is the last count). A caller-or-moment failure stops the check, as it stops a push.
- Every Nogon call sends `Origin: nogon://` (Nogon v0.22 and later; 0.17.0, was hister://). The default vault and the
  shared vaults are pushed, nothing else.
- With KURA_NOGON_TOKEN_FILE every call also sends the owner's Nogon token as `X-Access-Token`. The file is read on
  every call through vaultkit's nogonauth.nogon_headers (a regenerated token needs no restart); a file that is set
  but empty or unreadable stops the call (fail closed: nothing goes out without the token Nogon will want). The
  token is never logged, put in a URL or argv or an error text, and a redirect is never followed, so it can't go to
  another host.
"""
import datetime
import hashlib
import http.client
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import api
import search
from vaultkit import nogonauth
from vaultkit.regions import visible

RECONCILE_EVERY = 24 * 3600        # seconds between checks that Nogon still holds what Kura sent
RECONCILE_LIMIT = 300              # seconds a check may take before it stops (the next run starts over)
FAILING = 5                        # so many adds and deletes of a run, and every one failed: leave Nogon alone
RETRY_HTTP = (401, 403, 408, 425, 429)     # about the caller or the moment, not the note: never "refused"
# a stored refusal that was about the caller or the moment, sent again. Rows written before 0.17.0 say "hister
# unreachable" (stored text stays as it is), newer ones "nogon unreachable": both match.
RETRY_ROW = re.compile(r"^refused: ((hister|nogon) unreachable|HTTP (401|403|408|425|429|5[0-9]{2})\b)")
LABEL = "vault"
LEFT = "/left/"                     # the key of an old address still to delete, after the vault's own prefix
LEFT_STATUS = "delete failed"
DOC_V = 3                           # the document's shape; 2 = the vault_* metadata keys; 3 = no %% comments %%
SCHEMA = """CREATE TABLE IF NOT EXISTS hister_docs (
    rel TEXT PRIMARY KEY, url TEXT, sha TEXT, pushed TEXT, status TEXT)"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                 # a 3xx is an error answer: the token never follows to another address


OPENER = urllib.request.build_opener(NoRedirect)


class Nogon:
    """The calls the push makes to Nogon, over KURA_NOGON_URL (for example http://nogon:4433 on a shared Docker network).
    `token_file`: KURA_NOGON_TOKEN_FILE, the owner's Nogon token ('' = send none)."""

    def __init__(self, url, token_file=""):
        self.api = url.rstrip("/")
        self.token_file = token_file
        self.said = ""              # why the last call failed ("" when it didn't)
        self.retry = False          # the last call failed for a reason that isn't about the document (try again later)
        self.head_ok = True         # HEAD /api/document works (else GET)
        self.begin()

    def begin(self):
        """A new run."""
        self.error = ""             # the run's first failure, kept to its end and until the next run: /api/status shows it
        self.slow = 0               # how many calls in a row, up to the last one, got no answer in time
        self.writes = self.failing = 0      # the run's adds and deletes, and those that got a 5xx or no answer in time
        self.start()

    def start(self):
        """A new part of a run (the withdrawals, one vault's notes): nothing asked yet, nothing refused."""
        self.status = self.calls = self.denied = 0

    def down(self):
        """After a failed add or delete: is it Nogon as a whole, not just this document? Then the run stops. So it is when
        Nogon can't be reached (or there is no usable token), when it asks for a pause, when it refuses Kura's credential
        on every call so far, more than one, and at the second timeout in a row: one can be about the document. Also when
        every add and delete of the run so far, at least FAILING, got a 5xx or timed out: with many notes waiting, a Nogon
        that is struggling would get them all at every sync. One other answer to an add or a delete turns that off for the
        run; one to a check (exists) doesn't, since it says nothing about writing."""
        if self.writes == self.failing >= FAILING:
            return True
        if self.status == 0:
            return self.slow != 1
        return self.status == 429 or (self.status in (401, 403) and self.calls == self.denied > 1)

    def call(self, method, path, body=None, timeout=30):
        self.retry, self.status = False, 0
        self.calls += 1
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        headers.update(nogonauth.nogon_headers(self.token_file))     # Origin, and X-Access-Token (re-read when it changes)
        if self.token_file and "X-Access-Token" not in headers:         # set but empty or unreadable: fail closed
            self.said = "nogon unreachable: no usable token in KURA_NOGON_TOKEN_FILE"      # "unreachable": retried
            self.retry, self.slow = True, 0
            return 0, None
        req = urllib.request.Request(self.api + path, data=data, method=method, headers=headers)
        try:
            try:
                r = OPENER.open(req, timeout=timeout)
            except urllib.error.HTTPError as e:                         # an answer too, with a body to read
                r = e
            with r:
                raw, status = r.read(), r.status
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            self.said = "nogon unreachable: %s" % e
            late = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
            self.retry, self.slow = True, self.slow + 1 if late else 0
            return 0, None
        self.status, self.slow = status, 0
        self.denied += status in (401, 403)
        self.said = "" if status < 300 else "HTTP %d: %s" % (status, raw[:200].decode("utf-8", "replace"))
        self.retry = status in RETRY_HTTP or status >= 500      # not signed in (yet), throttled, or Nogon is struggling
        return status, raw

    def done(self, ok):
        """The outcome of what was asked, which may be a failure to show."""
        if not ok:
            self.error = self.error or self.said
        return ok

    def write(self, path, body):
        status, _ = self.call("POST", path, body)
        self.writes += 1
        self.failing += status >= 500 or self.slow > 0          # slow: this call timed out
        return self.done(200 <= status < 300)

    def add(self, doc):
        return self.write("/api/add", doc)

    def exists(self, url):
        """Is this exact URL a document in Nogon? True or False; None when Nogon can't say now (self.retry, or an
        answer that is neither 200 nor 404): the caller stops."""
        path = "/api/document?url=" + urllib.parse.quote(url, safe="")
        status, _ = self.call("HEAD" if self.head_ok else "GET", path)
        if self.head_ok and status in (405, 501):               # no HEAD here: ask with GET from now on
            self.head_ok = False
            status, _ = self.call("GET", path)
        if status == 200:
            return True
        if status == 404:                                       # an answer, not a failure to show
            return False
        self.done(False)
        return None

    def delete(self, url):
        return self.write("/api/delete", {"query": 'url:"%s"' % url.replace('"', "%22")})


def scope(vault):
    """The key prefix of a vault's rows: "" for the default vault (its rows predate shared vaults), else /v/<name>/."""
    prefix = getattr(vault, "prefix", "")
    return prefix + "/" if prefix else ""


def in_scope(key, prefix):
    return key.startswith(prefix) if prefix else not key.startswith("/v/")


class Push:
    def __init__(self, nogon_url, db_path, subdir, base_url, token_file=""):     # subdir: the default vault's folder
        self.h = Nogon(nogon_url, token_file)
        self.subdir, self.base = subdir, base_url.rstrip("/")
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(SCHEMA)
        self.db.commit()
        self.lock = threading.Lock()
        self.last = {}
        self.pending = True             # run on the first sync, and again after an unreachable Nogon
        self.reconciled = None          # when the last complete reconcile ended (time.time()); None: not yet
        self.missing = None             # how many documents are STILL gone after the last reconcile's re-push (None: not yet checked)
        self.restored = None            # how many the last reconcile found gone and sent again
        self.lost = set()               # row keys the reconcile found gone and hasn't seen restored yet
        self.reconcile_every = RECONCILE_EVERY

    def rows(self):
        with self.lock:
            return {r[0]: {"url": r[1], "sha": r[2], "status": r[4]}
                    for r in self.db.execute("SELECT rel, url, sha, pushed, status FROM hister_docs")}

    def save_row(self, rel, url, sha, status):
        with self.lock, self.db:
            if url is None:
                self.db.execute("DELETE FROM hister_docs WHERE rel = ?", (rel,))
            else:
                self.db.execute("INSERT OR REPLACE INTO hister_docs VALUES (?, ?, ?, ?, ?)",
                                (rel, url, sha, datetime.datetime.now().isoformat(timespec="seconds"), status))

    def doc(self, vault, note, url):
        body = visible(search.FRONT_RE.sub("", note.text, count=1)).strip()
        subdir = getattr(vault, "subdir", self.subdir) if getattr(vault, "prefix", "") else self.subdir
        meta = {"source": "vault", "tags": note.tags,
                "vault_path": "%s/%s" % (subdir, note.rel) if subdir else note.rel,
                "vault_published": note.published, "vault_card": api.card_slug(note), "ignore_skip_rules": True}
        doc = {"url": url, "title": note.title, "text": body, "label": LABEL, "metadata": meta}
        try:
            doc["html"] = api.sanitize(vault.render(note, "", False, mode="all", prefix=getattr(vault, "prefix", "")),
                                       self.base)
        except Exception:
            pass
        added = search.unix(note.planted)
        if added:
            doc["added"] = added
        return doc

    def run_once(self, vault, notes, head=""):
        """Push `notes` (the notes Kura shows) of the default vault or a shared one, delete what's gone, as a run of its
        own. Returns the summary."""
        self.h.begin()
        return self.push_vault(vault, notes, head)

    def push_vault(self, vault, notes, head=""):
        """run_once, as one part of the run that run() began."""
        if getattr(vault, "private", False):      # private vaults never reach Nogon (docs/contracts/kura-api.md, rule 2)
            raise ValueError("refusing to push the private vault %r to Nogon" % getattr(vault, "name", ""))
        self.h.start()
        key = scope(vault)
        known = {k[len(key):]: v for k, v in self.rows().items() if in_scope(k, key)}
        current = {n.rel: n for n in notes}
        urls = {rel: api.note_url(self.base, n, getattr(vault, "prefix", "")) for rel, n in current.items()}
        pushed = deleted = failed = 0
        complete = True                 # False: Nogon didn't answer, stop here
        left = False                    # a delete or an add failed: carry on, and run again at the next sync
        for rel, note in current.items():
            url = urls[rel]
            sha = hashlib.sha1(("%s\n%s\n%s\n%s" % (DOC_V, url, note.published, note.text)).encode()).hexdigest()
            old = known.get(rel)
            if old and old["sha"] == sha and not RETRY_ROW.match(old["status"] or ""):
                continue                # sent, or refused for the note's own sake (until it changes); a refusal that was
                                        # about the caller (HTTP 401 before the token was set) is sent again
            stuck = ""                  # the old address, when its delete failed
            if old and old["url"] != url:
                if self.h.delete(old["url"]):
                    deleted += 1
                elif self.h.down():
                    complete = False
                    break               # the row still has the old address; the next sync tries again
                else:
                    stuck = old["url"]
            ok = self.h.add(self.doc(vault, note, url))
            if not ok and self.h.retry:     # nothing recorded for the note; the next sync tries again
                if old and old["url"] != url and not stuck:     # but its old address is gone from Nogon
                    self.save_row(key + rel, None, None, None)
                if self.h.down():
                    complete = False
                    break
                left = True
                continue
            if stuck:                   # before the note's own row, which has the new address from here on
                self.save_row(key + LEFT + stuck, stuck, "", LEFT_STATUS)
                left = True
            # a refused note (e.g. Nogon's sensitive-content check) is retried when it changes
            self.save_row(key + rel, url, sha, "ok" if ok else "refused: " + self.h.said[:120])
            pushed += ok
            failed += not ok
        if complete:
            live = set(urls.values())
            for rel in set(known) - set(current):
                if known[rel]["url"] in live:           # an old address a note is at again: nothing to delete
                    self.save_row(key + rel, None, None, None)
                elif self.h.delete(known[rel]["url"]):
                    self.save_row(key + rel, None, None, None)
                    deleted += 1
                else:
                    left = True                         # the row stays: tried again
                    if self.h.down():
                        break
        complete = complete and not left
        if deleted:
            self.reconciled = None      # a delete-by-query may take more than its one document (Nogon's url:"…" is a
                                        # query): the next run checks that everything else is still there
        self.pending = not complete
        self.last = {"at": int(datetime.datetime.now().timestamp()), "pushed": pushed, "deleted": deleted,
                     "failed": failed, "head": head, "complete": complete}
        if pushed or deleted or failed or not complete:
            print("kura push: %d pushed, %d deleted, %d refused%s" % (
                pushed, deleted, failed, "" if complete else " (Nogon didn't take everything; will retry)"), flush=True)
        return self.last

    def withdraw(self, shared):
        """Delete from Nogon what was pushed for a vault that isn't shared any more (not in `shared`, the names of the
        shared vaults now configured). A row stays until Nogon confirms the delete. -> (deleted, complete)."""
        deleted, complete = 0, True
        self.h.start()
        for k, row in self.rows().items():
            if k.startswith("/v/") and k[3:].split("/", 1)[0] not in shared:
                if not self.h.delete(row["url"]):
                    complete = False                    # kept; the next run tries again
                    if self.h.down():
                        break
                    continue
                self.save_row(k, None, None, None)
                deleted += 1
        if deleted:
            self.reconciled = None      # as after a note's delete: check the rest next run
            print("kura push: withdrew %d notes of vaults that are no longer shared" % deleted, flush=True)
        return deleted, complete

    def due(self):
        """Is a run needed: something to send again, or the reconcile is due (at start, then daily)."""
        return self.pending or self.reconciled is None or time.time() - self.reconciled >= self.reconcile_every

    def reconcile(self):
        """Check every `ok` row against Nogon and forget the rows whose document is gone, so the run that follows sends
        them again. -> (checked, missing, complete). Stops at once when Nogon can't answer (a failure about the caller
        or the moment, or anything but 200 and 404): complete is False and the next run starts over."""
        checked = missing = 0
        started = time.monotonic()
        self._forgotten = set()
        for k, row in sorted(self.rows().items()):
            if (row["status"] or "") != "ok" or not row["url"]:
                continue
            if time.monotonic() - started > RECONCILE_LIMIT:
                return checked, missing, False
            here = self.h.exists(row["url"])
            if here is None:
                return checked, missing, False
            checked += 1
            if not here:
                self.save_row(k, None, None, None)
                self._forgotten.add(k)
                missing += 1
        return checked, missing, True

    def settle(self, jobs):
        """After a run: of the documents a reconcile found gone, which are back (`restored`, counted up over the
        episode) and which are still gone (`missing`, what a warning should watch). A note that has left the vault
        since has nothing to restore and counts as neither."""
        rows = self.rows()
        current = {scope(v) + n.rel for v, notes, _ in jobs for n in notes}
        back = {k for k in self.lost if (rows.get(k) or {}).get("status") == "ok"}
        self.restored = (self.restored or 0) + len(back)
        self.lost -= back | {k for k in self.lost if k not in current}
        self.missing = len(self.lost)

    def run(self, jobs, shared):
        """jobs: [(vault, notes, head)], the default vault first, then the shared vaults that are ready; `shared`: the
        names of every shared vault configured (one still being read keeps its documents). Withdraws first, then
        pushes each vault. Returns the summary of the whole run."""
        self.h.begin()
        deleted, complete = self.withdraw(set(shared))
        total = {"pushed": 0, "deleted": deleted, "failed": 0}
        checking = complete and (self.reconciled is None or time.time() - self.reconciled >= self.reconcile_every)
        report = None
        if checking:
            checked, gone, done = self.reconcile()
            forgotten = self._forgotten
            if done:
                self.reconciled = time.time()
                if not self.lost:                       # a new episode: nothing from an earlier check is still unsent
                    self.restored = 0
                self.lost |= forgotten
                self.missing = len(self.lost)           # until this run's re-push has been seen (settle, below)
                report = (gone, checked)
            else:
                complete = False                        # Nogon couldn't say: the next sync checks again
        for vault, notes, head in jobs:
            r = self.push_vault(vault, notes, head)
            for k in total:
                total[k] += r[k]
            complete = complete and r["complete"]
        self.pending = not complete
        self.last = dict(total, at=int(datetime.datetime.now().timestamp()), head=jobs[0][2] if jobs else "",
                         complete=complete)
        if self.missing is not None:
            self.settle(jobs)
        if report:
            print("kura push: reconcile: %d missing%s (%d checked)" % (report[0], ", re-pushed" if report[0] else "", report[1]),
                  flush=True)
        return self.last

    def status(self):
        rows = [r for r in self.rows().values() if r["status"] != LEFT_STATUS]     # an old address isn't a note
        return dict(self.last, docs=len(rows), refused=sum(1 for r in rows if (r["status"] or "") != "ok"),
                    missing=self.missing, restored=self.restored, error=self.h.error or None)
