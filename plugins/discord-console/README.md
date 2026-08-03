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

The first invocation is read-only. It prints a four-item checklist and a
single-use token bound to the invoking user, exact action, guild, and mapping.
Any confirmation attempt consumes the token, including a mismatched attempt.
Re-run the printed command with `confirm=<token>` to mutate Discord. Each target
is independently created and pinned; successful state entries are atomically
merged, while failed entries retain their old state. A repeated install edits
owned, tracked messages and never duplicates them. If any requested mapping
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
messages are never pinned. Wrong-author messages always fail closed.

State is stored atomically at
`$HERMES_HOME/gateway/discord_console_state.json` (normally
`~/.hermes/gateway/discord_console_state.json`). At Gateway startup, each
tracked message is fetched and ownership-checked independently. Owned messages
are rendered with the complete fingerprint and edited only when stale; only
successful/unchanged owned messages get persistent-view registrations. Startup
never pins because no explicit confirmation was given; an owned unpinned
message is registered but reported as `pin-pending`, rather than fully healthy.
Missing, foreign-authored, fetch-failed, edit-failed, or registration-failed
entries are isolated and never created at startup.

The service receives a narrow Discord capability (`fetch`, `edit`, `create`,
`pin`, persistent-view register/unregister, and bot identity). It cannot access
the Discord client.
