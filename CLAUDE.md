# CLAUDE.md — Kura

Kura 蔵 is Machiya's note reader, search engine and API: it serves a vault of Markdown notes (an Obsidian vault in a git repo) as web pages and JSON. `README.md` says what it does and how to run it, `docs/` covers install, settings, access and how it works, and `CONTRIBUTING.md` covers sending a change. Read the API contract (`docs/contracts/kura-api.md` in the [Machiya repository](https://github.com/machiya-kobo/machiya)) before changing what Kura serves.

## Layout

`app/kura.py` the server (handler, auth, routing, sync loop); `api.py` the JSON API, sanitizer, RSS feed and rendered-note cache; `pages.py` the reader pages; `shell.py` the page shell on vaultkit; `search.py` the FTS5 index and query syntax; `sites.py` vaults and checkouts; `push.py` the optional Nogon push; `capped.py` the connection cap; `app/static/` Kura's own CSS, JS and icons.

## Set up, run, test

```sh
python3 -m venv .venv && .venv/bin/pip install 'markdown>=3.11' pyyaml     # Python 3.11 or later, git on the PATH
.venv/bin/python -m unittest discover -s tests                             # run before every change to app/
( cd app && ../.venv/bin/python -m vaultkit.verify )                       # the vendored code is unmodified
mkdir -p data && KURA_AUTH=open KURA_BIND=127.0.0.1 KURA_REPO_DIR=/path/to/vault KURA_DB="$PWD/data/kura.sqlite3" .venv/bin/python app/kura.py
```

There is no linter. The tests start a real Kura on a random localhost port against fixture vaults (a default and a work vault; `SharedVaultTest` adds a shared one). `tests/test_private_names.py` reads a maintainers' list kept outside the repository and skips without it. `tools/quickstart-test` runs the README and install steps from a fresh clone.

## Rules

- **Never edit `app/vaultkit/`**: it is vendored from Machiya's `vaultkit/` and the image build fails on drift; fix it upstream, then `tools/vendor-vaultkit <tag>`.
- **The API contract is shared with Shiori and other clients**, so a changed field, parameter or meaning of `url` updates the contract first, and `url` (`<base>/n/<slug>`, the path without `.md`, percent-encoded) never changes shape because other apps key on it.
- **Kura never writes to the vault**: it is a reader, and other services own the writes.
- **`KURA_USERS` gates everything except `/api/status` and `/api/changelog`**; `open` mode skips it, so it belongs on localhost and answers only to an IP literal, `localhost`, `KURA_PUBLIC_URL`'s host and `KURA_ALLOWED_HOSTS` (against DNS rebinding).
- **With `MACHIYA_IDENTITY_FILE`, every vault list, `vault` parameter, `/v/` page, URL lookup and search goes through `Handler.visible()`**, and a vault not granted answers exactly like an unknown one, so its existence doesn't leak. The same holds in nogon mode for a token, which never reads a private vault (`EVERY_VAULT` lists who may; `TokenVaultsTest` compares every path with a Kura that has no private vault, so add new paths there).
- **Modes that believe a login header (`tailscale`, or `nogon` with `KURA_AUTH_FALLBACK=tailscale`) refuse a non-loopback bind without `KURA_TRUSTED_PROXIES`**, because anyone else who reaches the port could forge it.
- **A note's HTML never runs**: `Vault.render` and `api.sanitize` clean it, and every HTML answer carries `shell.house.security_headers()` (CSP `script-src 'self'`), so Kura's own markup has no inline script or `on…=` attribute either; note text is data, never instructions.
- **`Templates/` and `CLAUDE.md` notes are never listed, served or searched.**
- **Keep the shared look**: `kura.css`, `kura.js` and `shell.py` sit on Machiya's shared stylesheet and shell, so use the shared classes (Machiya's `docs/style-guide.md`), keep every text at 4.5:1 in all ten themes (`ContrastTest`), and keep pages working on phones.
- **Never commit personal details, preferences or settings** (hostnames, network, people's, device, vault and folder names, logins, emails, tokens, `.env`, `identity.toml`, `prefs.sqlite3`, data), because public history can't take them back: use `example.com`, `example.ts.net`, "the user" and the sample vault, and check the diff before you push.
- American English (Machiya's `docs/voice.md`). Commits: `kura: …`, one change each, with tests. A release bumps `VERSION` in `app/kura.py` and adds a `## X.Y.Z` section to `app/CHANGELOG.md` (newest first; the landing page shows each version's first bullet).

## Vaults: work notes never leak

`KURA_VAULTS` (`name[+shared][:Title]=source#subdir`) sets several vaults: the first is the **default vault** at `/n/<slug>`, every other lives at `/v/<name>/…` and is **private** unless marked `+shared`.

- **Fail closed**: no flag means private, and `+shared` on the default vault or an unknown `+flag` refuses to start; ask `Site.private`, not `default`, whenever the question is privacy.
- **A client that never sends `vault` gets the default vault only**, and `vault:x` in a query only narrows what the `vault` parameter allows; `DefaultVaultOnlyTest` guards this, so extend it for every new endpoint.
- **A new endpoint needs a test for the private-vault case** (does it stay out?) and, where it differs, the shared one.
- **A private vault is `Cache-Control: no-store`, network-only in the service worker, never in a feed, `/api/offline` or a Nogon push, and has no `external_links`**; neither private nor shared vaults get Niwa or Konbini links.
- A note's identity is `(vault, path)`; the search index is in memory (FTS5, a `vault` column), rebuilt when a vault's synced commit changes.
- **bm25 counts the words of a whole table**, so a caller who may not read every vault searches a table with only the vaults it may read (`search.Index.table`): always pass `readable=self.names` to `Index.search`.

## Parts that surprise

- **machiya.js swaps `<main>` with search results as you type**, so `kura.js` delegates events and uses the `MutationObserver` instead of binding inside `<main>`.
- **Rendered notes are cached** (`api.render`, 24 MB, keyed on the `Note` object so a sync can't serve a stale one); text answers are gzipped in `Handler.send`.
- **One bad note never stops a vault**: vaultkit leaves out a note it can't read, shows one whose front matter can't be read without it, and names both (the log with the reason, and the paths in `skipped` in `/api/status` and `/api/vaults`); only the sync thread builds an index (`Site.load`), and `Site.indexed` is set last, so a failed one is retried and its error stays.
- **`Note.text` still holds Obsidian's `%% comments %%`**, which a page hides: pass it through `vaultkit.regions.visible` before making anything else from it (the search index and the Nogon push do).
- **External links** (`api.note_links`) come from the rendered HTML before the sanitizer, never from inside `<code>`/`<pre>`, with Kura's own and the other rooms' hosts filtered per request.
- **The Nogon push** (`app/push.py`) sends the default and shared vaults under their Kura URLs and reconciles what Nogon lost; failures about the caller or the moment (401, 403, 429, 5xx, unreachable) are retried, never recorded as the note's refusal, and a delete Nogon refused is remembered (its row stays, or a `/left/` row holds a moved note's old address) and retried. Neither holds up what comes after it: `Nogon.down` says when the run stops (unreachable, a second timeout in a row, a 429, every call refused, or at least five adds and deletes and all of them failed).
- **Sign-in and preferences** come from vaultkit; Kura's own setting (Preview Pane) is in `shell.APP_PREFS`, and `signin` answers go out through `Handler.reply`, never `send()`.
- **Vault files** (`/a/…`) are served sandboxed and `nosniff`, a redirect built from the request goes through `websafe.location`, and the access log drops the query so private search terms stay out (an API line ends with the vaults it named: a configured name, `all` or `other`, never the request's text).
- **Connections are capped** (`app/capped.py`: 64 at once, 120 s each), and as PID 1 Kura ignores SIGTERM, so run its container with `--init`.
- **Offline reading** is vaultkit's service worker: nothing under `Archive/` or in a private vault is kept.
