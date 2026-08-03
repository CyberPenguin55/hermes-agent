# Discord Console plugin

Bundled Gateway plugin providing `/console install|update|status|repair` for the
four persistent Discord consoles defined in `layouts.py`.

## Install semantics

Channel IDs are never hard-coded and are not read from `config.yaml`. Run the
command from **one of the four target channels** and provide the complete,
explicit mapping:

```text
/console install home=111 hermes_ops=222 mihoyo_wiki=333 mac_ops=444
```

The first invocation is read-only. It prints a four-item checklist and an exact
confirmation command such as `/console install confirm=<token>`. Run that
printed command directly; the four mappings do not need to be repeated because
the service restores them from the single-use token. The token is bound to the
invoking user, exact action, guild, and mapping, and every confirmation is
accepted only from one of those four mapped target channels. Confirmation
attempts atomically consume the token before persisted state is read; missing,
expired, or identity-mismatched tokens return the same generic error without a
Discord fetch. For `update` and `repair`, the saved mapping is also a state
snapshot: if persisted guild/channel identity changes after planning, execution
fails closed without revealing the changed entry.
Tokens expire after 15 minutes and the bounded token cache evicts its oldest
entry when full. Any confirmation attempt consumes the token, including an
expired or mismatched attempt. Confirmed management transactions are
serialized within a service instance; `status` remains readable while one is
running. Each target
is independently created and pinned; successful state entries are atomically
merged, while failed entries retain their old state. A repeated install edits
owned, tracked messages and never duplicates them. If any persisted entry is
for another guild, every mutation fails closed globally without Discord or
state side effects. If any requested mapping
changes a tracked guild/channel identity, the whole install fails closed with
`channel-mismatch`: it performs no edits and does not change state. `repair`
never migrates channels; a future dedicated migration command would be needed.
Missing tracked messages are rebuilt only by a confirmed `repair`.

`update` and `repair` likewise produce a plan before mutation. `status` is
read-only and reports tracked identity, fetch/ownership, layout freshness, and
live Discord pin state (`pin=pinned|pending`). A failed pin leaves the created
message tracked, returns a non-healthy result, and is retried against that same
owned message by the next confirmed `install` (after its edit) or `repair`;
these retries never duplicate the message. Wrong-author and fetch-failed
messages are never pinned. Wrong-author messages always fail closed. If any
tracked entry belongs to a guild other than the guild requesting `status`, the
entire status request instead returns only a generic `guild-mismatch`: it
performs no Discord fetches and discloses no persisted channel or message IDs.
Normal per-console status behavior is unchanged when all tracked entries belong
to the requesting guild.

State is stored atomically at
`$HERMES_HOME/gateway/discord_console_state.json` (normally
`~/.hermes/gateway/discord_console_state.json`). At Gateway startup, each
tracked message is fetched and ownership-checked independently. Owned messages
are rendered with the complete fingerprint and edited only when stale; only
successful/unchanged owned messages get persistent-view registrations. Startup
never pins because no explicit confirmation was given; an owned unpinned
message is registered but reported as `pin-pending`, rather than fully healthy.
Missing, foreign-authored, fetch-failed, edit-failed, or registration-failed
entries are isolated and never created at startup. The four consoles are one
guild-scoped set: incomplete state fails startup globally with
`incomplete-state`, and a complete set containing mixed guild IDs fails
globally with `guild-mismatch`. Both cases perform no fetch, edit, or
persistent-view registration.

The service receives a narrow Discord capability (`fetch`, `find`, `edit`,
`create`, `pin`, persistent-view register/unregister, and bot identity). Before
creating an untracked or missing console, install/repair use `find` with that
console's stable custom-ID prefix. An owned match is edited, pinned, and
persisted instead, so a retry after a state-write failure is durable across
service restarts. A failed lookup fails closed and never creates. State-write
failures are reported as `failed/state-write`, never as success. The service
cannot access the Discord client.
