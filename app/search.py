"""Kura's full-text index: SQLite FTS5 in memory, rebuilt from the vault index whenever the synced commit changes
(a few hundred notes take well under a second, so there is nothing to persist or migrate).

Query syntax (docs/contracts/kura-api.md in machiya-kobo/machiya):
  words            all of them (AND)            -word      none of it
  "a phrase"       the phrase                   word*      a prefix
  title:word       in the title (title:shio* for suggestions)
  tag:x folder:x   filters, like the tag= / folder= parameters (a tag includes its nested tags)
  vault:x          only that vault. It narrows within the vaults the caller may search and never widens them
                   (the API's vault parameter, default: the default vault), so a query can't reach a work vault
Ranking: bm25 with the title weighted most, then tags, then the body. bm25 counts the words of a whole table, so every
set of vaults a caller may read has its own (Index.table): the notes of a vault it may not read never move its results.
Snippets mark hits with \\x02 ... \\x03, which
api.py turns into escaped HTML with <mark>.
"""
import datetime
import re
import sqlite3
import threading
import time

from vaultkit import FRONT_RE
from vaultkit.notes import LINK_RE
from vaultkit.regions import sub_outside_code, visible
from vaultkit.vault import EMBED_RE

HIT_OPEN, HIT_CLOSE = "\x02", "\x03"
WEIGHTS = (0.0, 0.0, 10.0, 4.0, 1.0)     # vault, rel (unindexed), title, tags, body
SCHEMA = """
CREATE TABLE notes (vault TEXT, rel TEXT, title TEXT, folder TEXT, tags TEXT, created INTEGER, changed INTEGER,
    PRIMARY KEY (vault, rel));
"""
FTS = """CREATE VIRTUAL TABLE %s USING fts5(vault UNINDEXED, rel UNINDEXED, title, tags, body,
    tokenize = "unicode61 remove_diacritics 2", prefix = '2 3')"""
MAX_TABLES = 8                          # of the sets of vaults narrower than all: the one unused longest goes first
TOKEN_RE = re.compile(r'(-?)(?:(title|tag|folder|vault):)?("[^"]*"?|\S+)')


def unix(day):
    """'2026-01-15' -> unix seconds at UTC midnight (None when it isn't a date)."""
    try:
        d = datetime.date.fromisoformat(str(day or "")[:10])
    except ValueError:
        return None
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp())


# Each reads a note once, whatever is in it: a repeat gives nothing back (++, *+) and stops where the next match could
# start. A slow one would hold the whole server, not only the sync.
IMAGE_RE = re.compile(r"!\[([^\[\]]*+)\]\((?:[^)\]]++|\](?!\())*+\)")
MDLINK_RE = re.compile(r"\[([^\[\]]*+)\]\((?:[^)\]]++|\](?!\())*+\)")
HTML_RE = re.compile(r"<[^<>]++>")
MARK_RE = re.compile(r"^[ \t]*+(?:#{1,6}|>|[-*+](?:[ \t]++\[[ xX]\])?+|\d++\.)[ \t]*+", re.M)


def no_html_comments(text):
    out, at = [], 0
    while (start := text.find("<!--", at)) >= 0 and (end := text.find("-->", start + 4)) >= 0:
        out += (text[at:start], " ")
        at = end + 3
    return "".join(out) + text[at:]


def plain(text):
    """A note's searchable text: no frontmatter, comments (Obsidian's or HTML's), markup; wikilinks and links become their
    labels."""
    body = no_html_comments(visible(FRONT_RE.sub("", text, count=1)))
    body = sub_outside_code(EMBED_RE, lambda m: " ", body)
    body = sub_outside_code(LINK_RE, lambda m: m.group(3) or m.group(1).split("/")[-1], body)      # [[target|label]]
    body = MDLINK_RE.sub(r"\1", IMAGE_RE.sub(r"\1", body))                          # images -> alt, links -> text
    body = MARK_RE.sub("", HTML_RE.sub(" ", body))                                  # raw HTML tags; #, >, -, 1.
    body = re.sub(r"[*_`~|]+", " ", body)
    return re.sub(r"[ \t]+", " ", body).strip()


def tag_words(tags):
    """'topic/hobby' is findable as the whole tag and as its parts."""
    out = []
    for t in tags:
        out.append(t)
        out.extend(p for p in t.split("/") if p)
    return " ".join(out)


def fts_term(word):
    """One word or phrase as an FTS5 string; a trailing * (outside quotes) keeps prefix matching."""
    prefix = word.endswith("*") and not word.startswith('"')
    w = word.rstrip("*") if prefix else word
    if w.startswith('"'):
        w = w.strip('"')
    w = w.replace('"', '""').strip()
    if not w:
        return None
    return '"%s"%s' % (w, "*" if prefix else "")


def parse(q):
    """-> (positive FTS terms, negative FTS terms, tags, folders, vaults)"""
    pos, neg, tags, folders, vaults = [], [], [], [], []
    for m in TOKEN_RE.finditer(q or ""):
        negate, field, word = m.group(1) == "-", m.group(2), m.group(3)
        if field == "tag":
            tags.append(word.strip('"').lstrip("#").strip("/"))
            continue
        if field == "folder":
            folders.append(word.strip('"').strip("/"))
            continue
        if field == "vault":
            vaults.append(word.strip('"').strip("/").lower())
            continue
        term = fts_term(word)
        if not term:
            continue
        if field == "title":
            term = "title : " + term
        (neg if negate else pos).append(term)
    return pos, neg, [t for t in tags if t], [f for f in folders if f], [v for v in vaults if v]


def like_escape(s):
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Index:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.execute(FTS % "fts")    # every vault: the table of a caller who may read them all, and the others' source
        self.tables, self.made = {}, 0  # {frozenset of vault names: its FTS table}
        self.lock = threading.Lock()
        self.revision = None
        self.counts = {}                # {vault name: notes indexed}

    @property
    def count(self):
        return sum(self.counts.values())

    def rebuild(self, name, vault, visible):
        """Index `visible` (the notes to show) of the vault called `name` (a vaultkit.Vault, already indexed),
        replacing that vault's rows only."""
        rows, fts = [], []
        for n in visible:
            folder = n.rel.rsplit("/", 1)[0] if "/" in n.rel else ""
            changed = getattr(vault, "changed_at", {}).get(n.rel) or unix(vault.tended.get(n.rel))
            rows.append((name, n.rel, n.title, folder, "\n".join(n.tags), unix(n.planted), changed))
            fts.append((name, n.rel, n.title, tag_words(n.tags), plain(n.text)))
        with self.lock, self.db:
            self.db.execute("DELETE FROM notes WHERE vault = ?", (name,))
            self.db.executemany("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            for table in ["fts"] + [t for names, t in self.tables.items() if name in names]:
                self.db.execute("DELETE FROM %s WHERE vault = ?" % table, (name,))
                self.db.executemany("INSERT INTO %s VALUES (?, ?, ?, ?, ?)" % table, fts)
            self.counts[name] = len(rows)

    def table(self, readable):
        """The FTS table with the notes of the `readable` vaults and no others, made at the first search that needs it.
        Call it with the lock held."""
        names = frozenset(readable)
        if names.issuperset(self.counts):
            return "fts"
        table = self.tables.pop(names, None)
        if table is None:
            while len(self.tables) >= MAX_TABLES:
                self.db.execute("DROP TABLE " + self.tables.pop(next(iter(self.tables))))
            self.made += 1
            table = "fts_%d" % self.made
            with self.db:
                self.db.execute(FTS % table)
                self.db.execute("INSERT INTO %s SELECT vault, rel, title, tags, body FROM fts WHERE vault IN (%s) ORDER BY rowid"
                                % (table, ",".join("?" * len(names))), list(names))
        self.tables[names] = table      # last: used just now
        return table

    def search(self, q, sort="relevance", limit=20, offset=0, tag="", folder="", vaults=(), readable=None):
        """-> (total, [(vault, rel, snippet or None)], took_ms). `vaults`: the names to search (none = no results); a
        `vault:` term in q narrows within them. `readable`: every name the caller may read, whose notes the ranking
        counts words in (default: `vaults`). Raises ValueError for a query FTS5 can't parse."""
        started = time.monotonic()
        pos, neg, tags, folders, asked = parse(q)
        readable = vaults if readable is None else readable
        allowed = [v for v in vaults if v in readable and (not asked or v in asked)]
        if not allowed:
            return 0, [], 0
        if tag:
            tags.append(tag.strip().lstrip("#").strip("/"))
        if folder:
            folders.append(folder.strip().strip("/"))
        where, args = ["n.vault IN (%s)" % ",".join("?" * len(allowed))], list(allowed)
        for t in tags:
            where.append("(('\n' || n.tags || '\n') LIKE ? ESCAPE '\\' OR ('\n' || n.tags) LIKE ? ESCAPE '\\')")
            args += ["%\n" + like_escape(t) + "\n%", "%\n" + like_escape(t) + "/%"]
        for f in folders:
            where.append("(n.folder = ? OR n.folder LIKE ? ESCAPE '\\')")
            args += [f, like_escape(f) + "/%"]
        if neg:
            where.append("(n.vault, n.rel) NOT IN (SELECT vault, rel FROM {fts} WHERE {fts} MATCH ?)")
            args.append(" OR ".join(neg))
        if not pos and len(where) == 1:               # only the vault filter: nothing was asked for
            return 0, [], 0
        order = "n.changed DESC, n.title COLLATE NOCASE" if sort == "changed" else None
        try:
            with self.lock:
                fts = self.table(readable) if pos or neg else ""
                where = [w.replace("{fts}", fts) for w in where]
                if pos:
                    match = " AND ".join(pos)
                    cond = " AND ".join([fts + " MATCH ?"] + where)
                    base = "FROM %s JOIN notes n ON n.rel = %s.rel AND n.vault = %s.vault WHERE %s" % (fts, fts, fts, cond)
                    total = self.db.execute("SELECT count(*) " + base, [match] + args).fetchone()[0]
                    rows = self.db.execute(
                        "SELECT n.vault, n.rel, snippet(%s, -1, ?, ?, '…', 24) %s ORDER BY %s LIMIT ? OFFSET ?"
                        % (fts, base, order or "bm25(%s, %s), n.changed DESC, n.vault, n.rel" % (fts, ", ".join(map(str, WEIGHTS)))),
                        [HIT_OPEN, HIT_CLOSE] + [match] + args + [limit, offset]).fetchall()
                else:
                    base = "FROM notes n WHERE " + " AND ".join(where)
                    total = self.db.execute("SELECT count(*) " + base, args).fetchone()[0]
                    rows = self.db.execute("SELECT n.vault, n.rel, NULL %s ORDER BY %s LIMIT ? OFFSET ?"
                                           % (base, order or "n.changed DESC, n.title COLLATE NOCASE"),
                                           args + [limit, offset]).fetchall()
        except sqlite3.OperationalError as err:
            raise ValueError("can't search for that: %s" % err)
        return total, rows, int((time.monotonic() - started) * 1000)

    def recent(self, limit=20, offset=0, vaults=()):
        """-> (total, [(vault, rel)]) newest change first, in the given vaults."""
        if not vaults:
            return 0, []
        marks = ",".join("?" * len(vaults))
        with self.lock:
            total = self.db.execute("SELECT count(*) FROM notes WHERE vault IN (%s)" % marks, list(vaults)).fetchone()[0]
            rows = self.db.execute("SELECT vault, rel FROM notes WHERE vault IN (%s) "
                                   "ORDER BY changed DESC, title COLLATE NOCASE LIMIT ? OFFSET ?" % marks,
                                   list(vaults) + [limit, offset]).fetchall()
        return total, [(r[0], r[1]) for r in rows]
