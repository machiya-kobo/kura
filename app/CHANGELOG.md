# Changelog

Kura follows [Semantic Versioning](https://semver.org). Before 1.0, a new feature, a changed default or setting, or a
changed API field bumps the minor number; a fix or a wording change bumps the patch. `/api/status` and Settings → About
show the running version.

## 0.21.3

Reading with the preview open. Nothing to set.

- **Back goes through the notes you opened in the preview.** Each note is a step now, from the list or from a link in another note, and Back and Forward bring it back where you had scrolled to, with its row marked and its name on the tab. Before, Back left the list altogether. On a phone and a tablet nothing changes: a note opens as its own page there.
- **A date in a table stays on one line.** In a narrow column, "2026-11-27" broke after a hyphen. The text around it still wraps, and a table that needs more room scrolls sideways as before.
- **Escape in a menu keeps your place on the keyboard.** It goes back to the button that opened the menu (Rooms, the vaults, on every page). Before, the next Tab started at the top of the page. Back closes the vault menu, too.
- vaultkit 0.44.3 → 0.44.4. After the update, an open page shows "New Version · Reload" once.
- The base image is pinned to its current digest.

## 0.21.2

Small fixes on a phone. Nothing to set.

- **A phone on its side shows your notes beside the folders.** The install hint took the folders' column, left a tall gap and pushed the first search result off the screen. It is one line over both columns now. So is the "Offline" line, which did the same on a computer.
- **Tags have room for a finger.** On a touch screen they are a little higher and further apart, and a tap just beside one counts.
- **Settings no longer zooms the page.** Its pickers and text fields are 16px on a touch screen: iOS zooms in on anything smaller.
- **The Rooms menu has room for a finger.** Its rows are 44px high, Sign Out stands apart from Settings, and the menu scrolls when the screen is too low for it, as on a phone on its side.
- vaultkit 0.44.2 → 0.44.3. After the update, an open page shows "New Version · Reload" once.

## 0.21.1

Pages you read offline. Nothing to set.

- **A slow connection no longer shows "Offline".** A page you hadn't opened before showed the offline page when it took longer than 2.5 seconds, as when a phone's VPN is waking up. Kura waits for it now, and says "Offline" only when the connection fails.
- **A deleted or renamed note doesn't stay readable offline.** Once its address has answered "Not Found", the copy on that device goes.
- **Try Again** on the offline page opens the page you asked for. It went to the home page.
- vaultkit 0.44.1 → 0.44.2. After the update, an open page shows "New Version · Reload" once.

## 0.21.0

- **A note whose front matter can't be read is shown without it.** It goes by its file name, without tags, and it isn't published. Before, it was left out. A note that can't be read at all is still left out: one over 2 MB, or with a name that isn't UTF-8. `skipped` in `/api/vaults` and the full `/api/status` lists the paths of both, and the log says which it is and why.
- **Obsidian's `%% comments %%` are hidden**, on a page, in the search and in what goes to Nogon. The Nogon push sends every note once more for that. The API's `markdown` field is still the note as it is written.
- **Security: while sign-in is down, the Tailscale fallback is for a browser only.** A request that carries a token or an app's sign-in gets a 503.
- Code shows as it is written: a `[[link]]`, an embed or an image in a code block or a code span stays text, and isn't a link or a backlink.
- An odd note no longer slows Kura down: indexing takes time in proportion to a note's length, and a page that would take too much work says "This note is too large to render."
- One note or delete that Nogon keeps failing, with a 5xx or by not answering in time, no longer holds up the others. It is tried again at every sync, and `push.complete` is false until it works. The push stops at the second timeout in a row, or when its first five adds and deletes all fail, and still when Nogon can't be reached, asks for a pause (429) or refuses every call.
- `push.error` is the first failure of the last run. Before, a later success cleared it.
- A repository address that redirects no longer works with a token: set the address it redirects to. The log names the failure.
- vaultkit 0.43.1 → 0.44.1.

## 0.20.1

- **Security: search results are ranked by the vaults the caller may read, and no others.** Before, the notes of every vault counted in the order. The owner's results keep their order.
- **Security: the open `/api/status` is about the default and the shared vaults only.** `vault_count`, `ready` and `error` no longer cover a private vault. The full answer still does. A monitor that reads the open one no longer sees a private vault fail: watch Kura's log for `failed:` instead.
- One delete that Nogon keeps failing, with a 5xx for example, no longer holds up the notes and the deletes after it. It is tried again at every sync, and `push.complete` is false until it works. The push still stops when Nogon can't be reached, asks for a pause (429) or refuses every call.
- A vault without a commit yet has a line in the log at every sync.

## 0.20.0

- **One unreadable note never stops a vault.** A note whose front matter can't be read is left out, and the rest is served, at start-up too. The log names it, and so does the new `skipped` list in `/api/vaults` and the full `/api/status`.
- A failed index is tried again at every sync, and `/api/status` shows its error until it works. The last good index is served meanwhile. Before, the error was gone at the next sync and the old notes stayed.
- A malformed link in a note, or in a request, never breaks an answer.
- The Nogon push remembers a delete that Nogon refused and tries again at every sync, so a moved or deleted note's old document doesn't stay behind. `push.complete` in `/api/status` is false until it's gone.
- The log never holds a malformed request's query, and a request's control characters are escaped in it.
- `/v/<vault>` redirects to `/v/<vault>/`.
- The docs say that the order of search results can reflect the words of all vaults, never a private vault's content or counts.

## 0.19.2

- **Security: with `KURA_AUTH=nogon`, a token reads the default vault and the shared ones only.** A private vault now answers a token exactly like one that doesn't exist, in the reader, the API and `/api/status`. Before, a token could read every vault. Browser sign-ins, Shiori's apps and the Tailscale fallback still read them all. The full `/api/status` is still there for a token, without the private vaults.
- The log says which vaults an API request asked for (` vault=work`, `all`, or `other` for a name Kura doesn't have). The query and the search terms are still never logged.
- A vault that can't be indexed shows the error as its own in `/api/status`, and the vaults after it are still read.
- The Python base image is re-pinned to its current digest.

## 0.19.1

- The example address in `KURA_TRUSTED_PROXIES` errors and in the settings docs is a documentation address (`192.0.2.10/32`).
- vaultkit 0.43.0 → 0.43.1: the same in its own address errors.

## 0.19.0

- **Plainer pages.** A note that isn't published has no chip; a published one still says so ("View in Niwa", or "Published").
- Before a vault's first sync, its pages say "Kura is starting. Try again in a minute." and the footer says "starting". The JSON API's errors don't change.
- The empty search page lists the search operators alone: `"a phrase"` `-word` `word*` `title:` `tag:` `folder:` `vault:`.
- The offline banner says it's a saved copy and how old, without "Check your network or VPN."
- "Loose notes" is "Loose Notes", like the other headings, and its count is the notes it lists, not the whole vault.
- A test keeps Kura's words and styles plain: no emoji, no marketing words, no "Powered by" line, no uppercase labels, animations or gradients in `kura.css`.
- vaultkit 0.41.0 → 0.43.0: the footer's status dot shows only when the vault is stale or down; "Part of Machiya" links to the project's site when there's no house room; the person button opens Settings at its top, and the sheet's Cancel and Save clear iOS 26's blur.

## 0.18.0

- **Wide diagrams are readable.** A Mermaid diagram wider than the reading column now takes the window's width on a computer, centred, instead of shrinking to the column. On a phone it stays in the column and scrolls sideways; no diagram is drawn below 60% of its size. Narrow diagrams don't change.
- Click or tap a diagram, or press Enter on it, to open it full size over the page. Scroll or drag to move around; Esc, ✕ or a click outside closes it.
- The sample vault has a wide flowchart (Lantern festival kit) and a narrow one (Workshop bench layout).
- The Python base image is re-pinned to its current digest (security fixes).

## 0.17.0

- **Hister is now Nogon, the last step** (owner, 2026-11-19; the rename's stage 3). Kura reads only the Nogon names: `KURA_NOGON_URL`, `KURA_NOGON_TOKEN_FILE`, `KURA_NOGON_USERS` and `KURA_AUTH=nogon`. An old `KURA_HISTER_*` name set on its own, or `KURA_AUTH=hister`, stops Kura at start with a message naming the new one; an old name beside its new one is ignored and said once.
- The push sends `Origin: nogon://` (Nogon v0.22 and later). A push failure now reads "nogon unreachable"; rows stored as "hister unreachable" are still sent again. The `hister_docs` table keeps its name.
- Settings and the docs say Nogon; a browser signed in with its Nogon cookie still shows its account and Sign Out in Settings.
- Takes vaultkit 0.41.0 (from 0.40.0): `nogonauth`, the room id `nogon` (a saved `hister` still reads as `nogon`).

## 0.16.1

- vaultkit 0.38.0 → 0.40.0: an extra room in the Rooms menu can say what it is (`MACHIYA_EXTRA_ROOMS`' sixth field, e.g. "agents", owner 2026-11-20).

## 0.16.0

- **Hister is now Nogon** (owner, 2026-11-19; the rename's stage 1). Kura reads `KURA_NOGON_URL`, `KURA_NOGON_TOKEN_FILE` and `KURA_NOGON_USERS` first, and the old `KURA_HISTER_*` names still work until the rename's last stage, each logged once. A `KURA_NOGON_*` setting that is set wins, even when empty. `KURA_AUTH=nogon` is the same as `hister`, and so is `nogon=` in `MACHIYA_ROOMS`. The Rooms menu and the messages say Nogon. Nothing Kura stores changes.
- Takes vaultkit 0.38.0 (from 0.35.3), and the Python base is re-pinned to today's digest.

## 0.15.2

- On a phone in the Day theme, Kura's icon in the tab bar keeps its rounded corners instead of showing as a square tile. Takes vaultkit 0.35.3.

## 0.15.1

- On a phone the tab bar is frosted like the header, and Kura's icon in it is the same size as the other apps' icons. Takes vaultkit 0.35.2.

## 0.15.0

- On a phone the tab bar is Kura, Recent, Tags, Vault and Rooms: the first tab is the app itself, and Vault, a sheet listing your vaults with the current one ticked, replaces the vault chip in the header (wide screens keep the chip). The search field is 44 px tall and says which vault it searches: "Search Personal", "Search Work". Takes vaultkit 0.35.1.

## 0.14.5

- Fix: on an iPhone the installed app's Back button on a note or any other inner page was hidden by the new header; it is back, at the left of the search box. Takes vaultkit 0.34.1.

## 0.14.4

- On an iPhone the installed app's header drops its name row when it has a search box: the box starts below the system's blur, and the vault switch sits beside it. Rooms, the account and Settings are in the tab bar, as before. Takes vaultkit 0.34.0.

## 0.14.3

- In the installed iOS app the header's contents start 12 px lower under the status bar, not 24 px. Takes vaultkit 0.33.1.

## 0.14.2

- The installed app on iOS is see-through under the status bar again (black-translucent; the Day theme keeps the default style). The app's header is plain frost up to the top edge, with no fade, and its contents start 24 px lower on iOS so the system's edge blur misses the names. Takes vaultkit 0.33.0.

## 0.14.1

- In the installed app the header's top fades out of the page's own background color, so there is no darker band or hard edge under the status bar. The browser's bar color (the manifest's and the page's theme color) is the page background too. Takes vaultkit 0.32.3.

## 0.14.0

- Settings opens as a sheet over the page: ✕ Cancel, the title, ✓ Save. The gear, the Rooms menu's Settings row and the account button all open it; changes show at once and are kept only on Save, and Cancel, Esc or a tap outside puts everything back. A setting only the server draws (Preview Pane, your Obsidian vault name) reloads the page after Save. On a phone the sheet fills the screen and the header and tab bar step aside. /settings opened directly is still the page and saves each change at once. The installed app's header is frosted again, fading out of the status bar's color. Takes vaultkit 0.32.2.

## 0.13.6

- On a phone only one tab in the bottom bar is lit at a time: while the Rooms sheet is open, Rooms is lit and the page's own tab goes plain, and closing the sheet lights the page's tab again. Takes vaultkit 0.31.5.

## 0.13.5

- The search field in the header is 38 px tall at every width, and from 1100 px its text is 15 px (phones keep 16 px). The header is shorter by the difference (51 px in one row), and the three-column reader still fills the window exactly, with the footer under it. Takes vaultkit 0.31.4.

## 0.13.4

- The search field in the header, from 1100 px wide, uses the tabs' type size and weight; on phones and narrower windows it keeps 16 px, so iOS doesn't zoom in. The field is as tall as Shiori Search's, and focused it shows a single ring on its edge. On a page shorter than the window, the footer now sits at the bottom of the window; on a longer page it stays right after the content. Takes vaultkit 0.31.3.

## 0.13.3

- The search pill in the header, from 1100 px wide, is three quarters as wide (285 px at 1100, 420 px from 1280); Rooms and Settings stay where they were. Takes vaultkit 0.31.2.

## 0.13.2

- Refreshing a page, plain or hard, now installs a waiting new version, as the "New Version · Reload" button does; before, the toast came back after a refresh. The toast stays for the person who doesn't refresh. Takes vaultkit 0.31.1.

## 0.13.1

- The header from 1100 px wide now runs: the tabs, the vault chip, the search pill, then Rooms, the account and Settings. The pill's width follows the window alone, so it, Rooms and Settings sit in the same place in every room. Narrower windows and phones are as before. Takes vaultkit 0.31.0.

## 0.13.0

- **Changed:** the header is one row from 1100 px wide: the search pill sits between the tabs and the icons (the vault chip, Rooms, the account and Settings) instead of on a second row, as in Shiori. Narrower windows and phones keep the pill on its own row. The reader's columns now take their height from the header's, so the page no longer scrolls a few pixels at 1100 px and wider, and the folder tree on tablets sticks right under the header.
- Takes vaultkit 0.30.1 for the header layout.

## 0.12.2

- Base image re-pinned to the current digest (security fixes in the base layers).

## 0.12.1

- Every response header, cookies included, is checked before anything is written: a carriage return, line feed or NUL in a name or value gives a plain 500 instead of ending the header and starting another. Nothing sent such a value (every redirect target already goes through `websafe.location`); this is a backstop. The sign-in banner is put after the page's first `<main>` tag without a regular expression, with the same output.

## 0.12.0

- **Changed:** on a page, an image from another site waits for a click. Opening a note no longer tells that site, so a note that points at a tracking pixel or a remote picture shows its address, its alt text and a "Load image" button instead. Images from the vault load as before, and so do the JSON API's `html` and the Hister push (Shiori renders that HTML without Kura's script). A note's `class` attribute now survives only when every class is one of vaultkit's (task lists, wikilinks, diagrams, code languages); the sample vault renders the same.
- Takes vaultkit 0.29.0, the sign-in hardening: the Hister sign-in check is told the peer's address, so it believes the Tailscale login header only from `KURA_TRUSTED_PROXIES` itself, on top of Kura's own header stripping (which stays). Machiya's room tokens stay permanent, and an identity file's device tokens expire after 90 days.

## 0.11.3

- Public container images: each signed release tag builds `ghcr.io/machiya-kobo/kura:<version>` (amd64 and arm64) and `:latest` on GitHub and signs it with cosign (keyless); the install page shows how to run and verify it. The Dockerfile's base image is pinned by digest, so a rebuild gets exactly the image that was tested.
- Takes vaultkit 0.28.0: the vault is read through LibYAML, the index is built aside and swapped in, only changed notes are read again, and the history is walked once and then only for new commits (Kura's own second walk is gone unless one vault sits inside another). On a 3,000-note vault with 1,500 commits a cold start went from 3.8 s to 1.7 s and a re-index after one commit from 3.4 s to 1.1 s; what is served is the same.

## 0.11.2

- Takes vaultkit 0.27.4: an unselected pill (the search scope, a tag's nested tags) fills with a quarter of its colour under the pointer, and its text and outline take a hover shade that stays at 4.5:1 on that fill in every theme.

## 0.11.1

- Takes vaultkit 0.27.3: an unselected pill (the search scope, a tag's nested tags) lifts onto a raised shade with a small shadow under the pointer, in a colour that stays readable; the folder tree and the dense note lists are `.rows`, which fill lightly with Kura's orange under the pointer (never on the open folder or the note in the preview); the sidebar's "Folders" heading is teal, as in every Machiya app.

## 0.11.0

- Faster. Text answers of 1 KB or more are gzipped for a browser that accepts it (a tag page of 3,000 notes went from 607 KB to 86 KB, Machiya's stylesheet from 68 KB to 16 KB, Mermaid from 5.5 MB to 1.6 MB), and a note's rendered HTML is kept in memory (up to 24 MB) while the vault is unchanged, so a large note opens in about 2 ms instead of 65 to 110 ms, and a `/api/note` call no longer renders it twice. A sync that changes the vault drops what it kept for the notes that changed. Nothing is cached on disk.
- Shiori's look, round 2 (vaultkit 0.27.1): search results and the Recent page are Shiori's result cards (a step above the page, the title in Kura orange, the vault as a chip, the note in the preview pane outlined); Home, folders and tags stay dense rows. The header's current page is a raised pill with no underline, and section headings (Folders, Recently Changed, Titles, Full Text, Linked From) are written in Title Case and drawn as written.

## 0.10.2

- The container no longer runs as root: the image sets `USER 1000:1000` and owns `/data`, so outside the reference compose it is the same uid the install page already asked for. A new volume takes `/data`'s owner from the image; a volume Kura wrote as root earlier needs `chown -R 1000:1000` once.
- Takes vaultkit 0.26.3: hovering a pill or a link chip thickens its outline instead of filling it, which keeps every text at 4.5:1.
- `tests/test_private_names.py` (from Machiya): fails if a name from the maintainers' private list appears in a tracked file; it skips without the list.

## 0.10.1

- Shiori's look, as the Machiya style guide draws it (vaultkit 0.26.2): the vault switch and the search scope ("Personal" · "All Vaults") are filter pills, the current one filled; a tag page's nested tags are pills too, "All" first (a long list stays an index of tags in a fold). "View in Niwa", "View Card in Konbini", "Save Links in Shiori" and "Edit in Obsidian" are outlined link chips in their room's colour; state chips (vault, Published) are outlined, with no fill.
- The browser tab shows Kura's small icon (two shelves of bold spines), which still reads at 16 px, and `/favicon.ico` serves the 16, 32 and 48 px icon made from it. The home-screen and manifest icons are unchanged.

## 0.10.0

- New `KURA_TRUSTED_PROXIES` (peer addresses, like `192.0.2.10/32`): identity headers (`Tailscale-User-Login` and the other `Tailscale-*` headers, `Remote-User`, `KURA_AUTH_HEADER`) count only from those peers; any other peer is anonymous. Unset, every peer's headers count, as before.
- **Changed:** `KURA_AUTH=tailscale` (with or without an identity file) and `KURA_AUTH=hister` with `KURA_AUTH_FALLBACK=tailscale` now refuse to start on a non-loopback `KURA_BIND` without `KURA_TRUSTED_PROXIES`. `KURA_BIND_BEHIND_PROXY=1` alone no longer opens a public bind for them, because it can't tell the proxy from another container on the same network. Listening on 127.0.0.1 behind `tailscale serve` needs nothing new.

## 0.9.8

- `KURA_AUTH_FALLBACK=tailscale` now works with `KURA_AUTH=hister`, like Niwa and Konbini: only while the sign-in helper or Hister can't answer, a Tailscale login listed in `KURA_USERS` gets in, with a banner. The default is still `none`.
- Code in notes and the search field are easier to read in the light themes (vaultkit 0.25.2).

## 0.9.7

- Links and accent text on raised panels (Settings, the Rooms and vault menus, the open folder) are readable in every theme (vaultkit 0.25.0).

## 0.9.6

- Better contrast in the footer status, the phone tab bar's labels and Settings' group text, in every theme (vaultkit 0.24.0). In Settings, "This device" now sits under Obsidian Vault instead of running into it.

## 0.9.5

- Offline Copies moved into Reading, beside Preview Pane and Obsidian Vault; Settings has no This Device section any more, like Niwa and Konbini.

## 0.9.4

- Settings flow in Machiya's shared order: Appearance, Reading, Rooms, This Device, Account, About. Reading now holds Preview Pane and Obsidian Vault (still kept on this device); This Device keeps Offline Copies. vaultkit 0.23.0.

## 0.9.3

- Shorter Settings text: Reading, This Device and Account each say what they do in a sentence, and a diagram Mermaid can't draw has a four-word tooltip (the error goes to the browser console).

## 0.9.2

- `push.missing` in `/api/status` now means the notes that are still gone from Hister after the reconcile's re-push, so it drops to 0 as soon as they are back (it used to keep the number found until the next daily check). New `push.restored` is how many the last reconcile found gone and sent again. A note that has left the vault since is neither.

## 0.9.1

- Takes vaultkit 0.22.1: in an installed app, pull to refresh now moves the page's content with the finger.
- After Kura deletes a note's document from Hister (a note deleted, renamed or withdrawn), the next run checks again that every other note is still there and sends any that went missing. Hister's delete takes a query, and a query for one note's address may match more than that one document.

## 0.9.0

- The Hister push heals itself. Kura sent each note once and never again unless it changed, so a document Hister lost (a cleanup, a reset) stayed lost. Now, at start and then every day, a full run asks Hister whether each note it sent is still there (`HEAD /api/document?url=…`, or GET where HEAD isn't allowed), forgets the ones that are gone, and sends them again in the same run. The log says `kura push: reconcile: N missing, re-pushed (M checked)`, and `push.missing` in `/api/status` shows the last count, so a later loss is visible. When Hister can't answer (not signed in, throttled, down) the check stops and forgets nothing; the next sync tries again.

## 0.8.1

- The Hister push no longer gives up on a note for good when Hister answers 401, 403, 408, 425, 429 or 5xx (not signed in yet, no token, throttled, struggling): the run stops, and the next sync tries again. Only a refusal about the note itself (for example Hister's sensitive-content check) is kept until the note changes. Notes an older Kura marked `refused: HTTP 401…` are sent again on the next run.
- A vault mirror runs git with a fixed author and committer, so a host whose own name doesn't resolve no longer stalls every sync for over a minute. A failed update now says "the vault could not be updated" and what git said, not that the remote could not be reached.
- README: the BSD install blocks leave the packaged `markdown` out (all older than 3.11) and install it with pip in a virtual environment.

## 0.8.0

Takes vaultkit 0.22 (the sweep's shared fixes and the room sessions).

- Needs `markdown` 3.11 or later: vaultkit refuses to start with an older one, which can run out of memory on one note under Python 3.13. The image has it; on a BSD whose package is older, install it with pip in a virtual environment (README).
- Symlinks in a vault are skipped (a committed link can no longer read a file outside the vault), and the vault is cloned with `core.symlinks=false`.
- A vault that couldn't be fetched says so and keeps serving its last good copy, instead of reporting "synced".
- Every answer that isn't a page carries `nosniff`, `X-Frame-Options` and `Referrer-Policy`; vault images are served sandboxed by vaultkit's rules; redirects built from a request are percent-encoded local paths.
- Hister sign-in (`KURA_AUTH=hister`): Kura keeps a cookie of its own (host-only, from a one-time code the helper hands over; the shared `machiya_sso` is being retired), takes room tokens (`Authorization: Bearer mht_…`) in place of Hister's own token, and `KURA_AUTH_ACCEPT_ORIGINS` lists other origins whose room sessions it also accepts (Shiori's hosted pages). Inert until the helper switches.
- Menus close when you come back to a page, and an installed app can pull down to refresh.

## 0.7.2

- Kura accepts at most 64 connections at once and closes any connection still open after two minutes, so one client holding connections open (a byte at a time) can't use up every thread.

## 0.7.1

Fixes from the October security sweep.

- A vault's SVG no longer runs script in Kura's address: `/a/` serves it with a sandboxing `Content-Security-Policy` (and every vault image with `nosniff`), so opening one directly can't read the API. In a page, an `<img>` never ran it.
- Every `/api/*` answer is `no-store` (a private vault's or an Archive note's text is not kept by a browser or a client's cache), except `/api/status`, `/api/changelog` and `/api/offline`.
- With the old Tailscale gate (no identity file), Kura now refuses to start on a non-loopback `KURA_BIND` unless `KURA_BIND_BEHIND_PROXY=1`, as the identity modes always did: anyone who can reach the port could forge the login header. Listen on `127.0.0.1` behind `tailscale serve`, or set `KURA_BIND_BEHIND_PROXY=1` when a proxy is the only way in. `KURA_AUTH=open` and Hister sign-in are unchanged.
- Notes with non-ASCII file names (`町家.md`, `café notes.md`) keep their change dates, so they sort right in Recent, the API and the feed.
- A garbage or oversized request line gets a 400 answer instead of a dropped connection and a traceback in the log; the access log no longer records query strings (a private vault's search terms).
- An empty vault grant shows no vault names (identity file); the external-links cache is safe under concurrent requests; the image pins `markdown` to the version the tests run on.

## 0.7.0

- Settings follow the signed-in person (vaultkit 0.21.0): Theme, Appearance, Text Size and the Apps switches are saved to the Hister account and come with you to every Machiya app and device. Kura's Preview Pane follows you too. With `KURA_AUTH=hister`, `/api/prefs` forwards to the sign-in helper and a browser with no cookies yet is drawn in the account's theme from its first page. Without it, Kura keeps its own store, as before.
- Settings has the order every Machiya app uses: Shared, Reading, This Device (Use This Device's Size, Offline Copies, Obsidian Vault), Account, About. Obsidian Vault and Offline Copies moved to This Device.
- `/api/prefs` answers `{"v", "rev", "prefs", "updated"}` and accepts only the keys of Machiya's preferences schema (a wrong key or value is a 400).

## 0.6.14

- `MACHIYA_SSO_COOKIE` names the Hister sign-in cookie (default `machiya_sso`, unchanged), so a second stack on the same domain (the dev stack) can use its own (vaultkit 0.20.0).

## 0.6.13

- The open `/api/status` no longer names any vault: it gives `vault_count` and the default vault's counts; the names and per-vault detail are for the signed-in owner only.
- With Hister's sign-in, a request that carries a wrong `X-Access-Token` or `Authorization` gets 401, on pages too, instead of a redirect to sign in.

## 0.6.12

- The Rooms menu's Machiya row reads "Machiya · home": the stack's front door; its status page moved to /status (vaultkit 0.19.1).

## 0.6.11

- `KURA_AUTH=hister`: Hister's sign-in (through the hister-login helper) as Kura's gate, with no Tailscale fallback: signed out goes to sign-in, sign-in unavailable is a 503 (vaultkit 0.19.0). Off by default; `tailscale` is unchanged.

## 0.6.10

- `KURA_HISTER_TOKEN_FILE`: the owner's Hister token, sent as `X-Access-Token` on every call to Hister (and to the `hister` command's environment, never its arguments), for the coming Hister sign-in. Unset sends nothing, as before.

## 0.6.9

- A "Machiya · status" row in the Rooms menu and a link from the footer's "Part of Machiya" to the stack's status page, and `GET /api/changelog` serves this changelog for its recent deploys (vaultkit 0.18.0).

## 0.6.8

- A search pill under the header on every page, at every width, as Shiori's: results appear as you type, Escape or the X puts the page back, and on a phone a magnifier submits (vaultkit 0.17.2). The Search tab and nav link are gone; the tab bar has its old tabs again.

## 0.6.7

- In the installed app on an iPhone the header's logo and title sit lower, clear of the band under the status bar that iOS draws soft; the phone header is pinned again (vaultkit 0.16.8).

## 0.6.6

- On a phone the header scrolls with the page instead of staying pinned (vaultkit 0.16.7): the installed app on iOS drew a pinned header soft. The Rooms menu's text meets AA contrast in every theme.

## 0.6.5

- No search field in the header at any width (vaultkit 0.16.4): Search is the third tab on a phone and the third link on a wide screen, and "/" opens the search page. 0.6.4 was tagged but never deployed.

## 0.6.4

- The header is solid on a phone (vaultkit 0.16.3), the same in every room; 0.6.3 was tagged but never deployed.

## 0.6.3

- On a phone, search lives in the tab bar (Search, the third tab, as in every room); the header's search field is hidden at phone width (vaultkit 0.16.2).

## 0.6.2

- The phone tab bar is more see-through, frosted glass like Shiori's (vaultkit 0.16.1). 0.6.1 was tagged but never deployed.

## 0.6.1

- On a phone the tab bar is a floating pill like Shiori's (vaultkit 0.16.0): it fits five tabs on any phone, the current tab sits on a raised pill, and it follows the light or dark variant as Shiori does.

## 0.6.0

- **Identity** (Machiya's identity plan, phase 3; vaultkit v0.10.0): with `MACHIYA_IDENTITY_FILE`, Kura asks the
  identity file who is calling (a token, a Tailscale login or tagged node, a trusted proxy header, a session) instead
  of `KURA_USERS`. A principal needs the `kura` `read` grant and reads only the vaults it grants: an agent gets the
  default and shared vaults, never a private one unless its grant names it, whatever it asks; a vault it may not read
  answers exactly like one that doesn't exist. `/api/status`'s full view is the owner's. New settings:
  `KURA_AUTH=header` with `KURA_AUTH_HEADER`, `KURA_BIND_BEHIND_PROXY`, `KURA_ACCEPT_APP_CAPS`. Without the file
  nothing changes.
- `default` and `shared` can't be vault names any more (they are words in an identity grant).
- **Sign-in, pairing and preferences** (the identity plan's phase 6; vaultkit v0.11.0): with an identity file,
  `KURA_SIGNIN=1` turns on the built-in sign-in (`/signin`, `/signout`; a page refused with 401 links to it, and
  Settings has Sign Out for a signed-in browser). `POST /api/pair` trades a Shiori pairing code for a device token,
  and `GET`/`PUT /api/prefs` keeps each principal's preferences in `prefs.sqlite3` next to `KURA_DB`. Sign-in, sign-out
  and a prefs `PUT` made with a cookie must come from `KURA_PUBLIC_URL`'s origin (or, without it, Kura's own https
  page); over plain http, set `KURA_PUBLIC_URL`. Any other `POST` or `PUT` answers 405. Without an identity file the
  new routes are 404 and nothing else changes.
- **vaultkit v0.13 to v0.15** (the PWA pass): a note's HTML is sanitized before it is shown (a script in a note of a
  shared vault used to run on Kura's own origin), and every page sends a Content-Security-Policy, `nosniff` and a
  Referrer-Policy; signing out clears the offline copies; the 401, 404 and offline pages share one design; the web
  manifest's colours follow the device, so the splash screen is light on a light phone; ten themes, each dark and
  light, under Settings → Display (Theme and Appearance); preferences are kept and shared across rooms even without an
  identity file; a signed-in person is shown in the header.

## 0.5.0

- A vault can be marked shared in `KURA_VAULTS`: `name+shared[:Title]=source#subdir`. A shared vault is treated like the
  default one at its `/v/<name>/` addresses: kept for offline reading (`offline: true` counts, `/api/offline` lists it),
  `external_links` and `/api/links`, its own `/v/<name>/feed.xml`, pushed to Hister, shown in full in `/api/status`,
  and `private: false` in `/api/vaults`. A vault without the flag stays private, as before. `+shared` on the default
  vault, or an unknown flag, refuses to start. No other vault gets Niwa, Konbini or "Save links in Shiori" links.
- The Hister push withdraws the documents of a vault that is no longer shared.
- `KURA_PUBLIC_URL` must be an origin (`https://kura.example`, maybe with a port) and Kura refuses to start otherwise.
  Under a path (`https://host/kura`), a work vault's note had an address clients couldn't tell from any other page
  (they look for `/v/` at the start of the path), so it could reach Hister or AI; Kura's own pages already needed the
  root.
- Redirects stay on Kura's host: `/v/<default>//other.host/…` and `/theme` with a Referer path such as `//other.host`
  answered with a redirect to another site; they now fall back to `/`.
- With `KURA_AUTH=open`, Kura answers only when `Host` is an IP address, `localhost`, `KURA_PUBLIC_URL`'s name or a
  name in the new `KURA_ALLOWED_HOSTS`; anything else gets 403. Before, a web page could point its own name at a
  localhost Kura (DNS rebinding) and read every note, private vaults included.
- A client that stops sending is dropped after 30 seconds instead of holding a thread for good.

## 0.4.3

- An Obsidian alias in a table cell, `[[Note\|alias]]` (the pipe is escaped there), links to the note and counts as a
  backlink of it.
- A callout without a title keeps its next line as its body.
- `/api/status` and About show the vendored vaultkit as `v0.9.6`.
- The README has a Quickstart (standalone, on Debian, OpenBSD, FreeBSD and NetBSD, or in a container, and as part of the
  Machiya stack), a sample vault (`sample-vault/`) and screenshots, and `tools/quickstart-test` runs the Quickstart's
  commands from a fresh clone (or over ssh on another machine).

## 0.4.2

- `/api/status` answers without identity, for monitoring, and that view carries no configuration: there is no `repo` or
  `subdir`, and error texts read `sync failed` and `push failed` (the full texts can name hosts and paths). A request
  that passes the owner gate gets the full answer, and so does every request in `KURA_AUTH=open`. A probe that matches
  `"ready": true` and `"error": "` works as before.

## 0.4.1

- The offline page and the offline banner say "Check your network or VPN.", whatever the network is.
- The README's Docker example runs as written: it mounts the token file and sets `KURA_AUTH=open` for localhost.

## 0.4.0

### External links

- `GET /api/note` returns `external_links`: the links in the note's body as `[{"url", "text"}]`, for apps that save a
  note's links. They are `http`, `https`, `gemini` and `gopher` links, written as Markdown links, raw HTML `<a>`,
  `<scheme://…>` autolinks or bare URLs in prose, lists and tables; trailing punctuation and an unbalanced closing
  bracket are trimmed from a bare URL. Links inside inline code and code blocks are ignored, duplicates appear once in
  order, and Kura's own host, the other rooms' hosts (`MACHIYA_ROOMS`) and `mailto:` links are left out. The sanitized
  `html` field carries no new schemes.
- `GET /api/links?folder=<folder>&limit=&offset=` lists every note under a folder (subfolders included) that has
  external links: `{"total", "notes": [{"path", "title", "url", "external_links"}]}`. `folder` is required; `limit`
  defaults to 20 (maximum 100). Only the default vault is served; any other `vault` is a 400.
- A note that has external links shows "Save links in Shiori", a link to `shiori://save-links?path=<vault path>`, when
  `KURA_SHIORI_LINKS=1`. Without the setting nothing is shown.
- Work vaults (every vault but the default) have no external links: their notes return `external_links: []`.

### Vaults and defaults

- `vault=` with only empty names means the default vault, like an absent parameter.
- Without `KURA_VAULTS`, the `KURA_REPO_*` settings describe one vault called `notes` (title `Notes`), and
  `KURA_REPO_SUBDIR` defaults to empty: the vault is the repository root. An install that keeps its vault in a folder
  sets `KURA_REPO_SUBDIR=<folder>`, and `KURA_VAULTS=<name>=<source>#<folder>` names the vault. An install that sets
  `KURA_VAULTS` needs no change. Note URLs (`/n/<path>`) are the same either way.
- The Obsidian Vault setting's placeholder is `my-vault`.
- `/api/status` and About show the vendored vaultkit as its tag (`v0.9.4`).
- `MACHIYA_SOURCE_URL` adds a source-code link to the footer and About (AGPL section 13); unset, nothing is shown.

### Project

- A test suite guards the rule that a client that never sends `vault` sees the default vault only: queries, filters, URL
  shapes and the owner gate.
- AGPL-3.0-or-later license files and third-party notices, `CONTRIBUTING.md`, `SECURITY.md`, issue templates, and an
  install section in the README.

## 0.3.0

- `KURA_VAULTS` serves several vaults: the first is the default (`/n/…`), the others are private work vaults at
  `/v/<name>/…` with their own chip and a vault switch in the header. Work vaults have no Niwa or Konbini links, are
  never pushed to Hister, answer `Cache-Control: no-store`, are network-only in the service worker, and stay out of
  the API and the feed unless a client asks with `vault=`. `GET /api/vaults` lists them.
- `KURA_AUTH` is `tailscale` (the default: the `Tailscale-User-Login` allow-list) or `open` (no check, for localhost).
  `KURA_BIND` sets the listening address, and `KURA_ENV_FILE` (or `--env-file`) reads the settings from a file, for
  service managers such as rc.d. Together they allow native installs without Docker.
- `/api/status` shows a work vault's error only, and the monitoring probe fails when any vault's last sync failed.
- `markdown` 3.7 or later is enough (the BSD packages ship 3.7–3.10).

## 0.1.0 – 0.2.0

- The reader: every note with working `[[wikilinks]]`, backlinks, folder and tag browsing, recently changed, and three
  columns (one column and a tab bar on phones), in Machiya's shared shell with Tokyo Night and Tokyo Day.
- Full-text search (SQLite FTS5) with phrases, `-exclusions`, `prefix*`, `title:`, `tag:` and `folder:`, ranked by
  bm25 with titles first.
- A JSON API (`/api/search`, `/api/notes`, `/api/note`, `/api/recent`, `/api/tags`, `/api/folders`, `/api/status`) and
  an RSS feed, owner-only through `KURA_USERS` and the `Tailscale-User-Login` header; `/api/note` HTML is sanitized.
- An optional push of every note into Hister (`KURA_HISTER_URL`) with `vault_*` metadata.
- A PWA with offline reading: the notes read last stay on the device, and notes with `offline: true` stay for good;
  `Archive/` notes are never kept. "Edit in Obsidian" links per device.
