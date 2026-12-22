# Who can use Kura

The person whose vault it is is the **owner**. Who else gets in is up to you. Pick one of these; the settings they name
are all in [settings](settings.md).

## You, on localhost

`KURA_AUTH=open` with `KURA_BIND=127.0.0.1`, as in the [Quickstart](../README.md#quickstart). There's no sign-in, so
Kura answers only to an IP address, `localhost`, `KURA_PUBLIC_URL`'s name and `KURA_ALLOWED_HOSTS`.

## People on your tailnet

Listen on `127.0.0.1`, put `tailscale serve` in front, and list their Tailscale logins in `KURA_USERS`
(`KURA_AUTH=tailscale`, the default; `*` = anyone, unset = nobody). Kura trusts the `Tailscale-User-Login` header that
Serve sets, so nothing may reach Kura around Serve. On a non-loopback address, which a container needs, name the
proxy's address in `KURA_TRUSTED_PROXIES` (like `192.0.2.10/32`): the header then counts only from there, and Kura
refuses to start without it.

## People, agents, sign-in and Shiori devices

Turn on Machiya's identity file:

```sh
cd app && python3 -m vaultkit.identity setup
```

From the Quickstart's venv, that's `cd app && ../.venv/bin/python -m vaultkit.identity setup` ([vaultkit](https://github.com/machiya-kobo/machiya/blob/main/docs/vaultkit.md) lives in
`app/`). It prints the settings for each app. It's off unless you set it; see
[Machiya's identity guide](https://github.com/machiya-kobo/machiya/blob/main/docs/identity.md).

Kura's identity settings: `MACHIYA_IDENTITY_FILE`, `KURA_SIGNIN`, `KURA_AUTH_HEADER`, `KURA_BIND_BEHIND_PROXY`,
`KURA_ACCEPT_APP_CAPS`, `KURA_TRUSTED_PROXIES` and `KURA_PUBLIC_URL`.

## Nogon's users as the sign-in

`KURA_AUTH=nogon` makes a Nogon account the sign-in. It's off unless you set it, and it doesn't combine with the
identity file.

- Kura asks Machiya's sign-in helper ([nogon-login](https://github.com/machiya-kobo/machiya/blob/main/docs/services/nogon-login.md)) whether you're signed in to Nogon. One sign-in covers Nogon and
  every app, and signing out anywhere ends it.
- Signed out, a page goes to the helper's sign-in and an API call gets `401 {"error": "sign in", "signin": …}`.
- A Nogon account that isn't in `KURA_NOGON_USERS` gets 403.
- With the helper or Nogon unreachable, every page and call is a 503 (`KURA_AUTH_FALLBACK=none`, the default). With
  `KURA_AUTH_FALLBACK=tailscale`, a Tailscale login listed in `KURA_USERS` gets in instead, with a banner saying sign-in is
  unavailable. That works only while nobody answers: a signed-out visitor still goes to the sign-in, and a login that
  isn't listed gets 403. It's for a browser: a request that carries a token or an app's sign-in gets the 503.
- Each app keeps a host-only cookie of its own, from a one-time code the helper hands over. (The shared cookie is on
  its way out.)
- A caller that isn't a browser sends a room token (`Authorization: Bearer mht_…`, minted on the helper, good only for
  the apps it names) in place of Nogon's own token.
- A token reads the default vault and the shared ones, never a private vault: to a token, a private vault answers like
  one that doesn't exist. Your browser, Shiori's apps and the Tailscale fallback read every vault. Search
  results are ranked by the words of the vaults the caller may read, and no others.

See [Machiya's identity guide](https://github.com/machiya-kobo/machiya/blob/main/docs/identity.md#nogon-sign-in-authnogon).

## The log

One line per request: who asked, the path and the status. An API line also names the vaults it asked for (` vault=work`;
`other` for a name Kura doesn't have). The query and the search terms are never logged.

## Always open

`/api/status` answers everyone, for monitoring, and so does `/api/changelog` (the first 64 KiB of
[`app/CHANGELOG.md`](../app/CHANGELOG.md), for the Machiya landing page's recent deploys). Anyone but the owner gets
`/api/status` without the repository URL, the folder or error details, and without the private vaults: `ready`, `error`
and `vault_count` are about the default vault and the shared ones. A token gets the full answer, also without the private
vaults.

So a monitor that sends no credential doesn't see a private vault fail. The owner does: in the footer of that vault's
pages, in the full `/api/status`, and in Kura's log, which has a line at every failed sync
(`kura: sync of … failed: …` or `kura: indexing … failed: …`).
