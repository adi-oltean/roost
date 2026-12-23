# Setup and configuration

Running the server, coming back after a reboot, the tailnet, who may use it, and `config.json`.
Standing roost up on a new machine, step by step, is in [`onboarding.md`](onboarding.md).

## Running the dashboard

```sh
tmux new-session -d -s roost-web -c ~/src/roost
tmux send-keys -t roost-web scripts/run.sh Enter    # restarts the server if it exits
scripts/term.sh                                     # the terminal service (ttyd)
```

`src/server.py` is stdlib-only Python and listens on a **Unix socket**
(`~/.roost/roost.sock`) — no TCP port at all. `bash scripts/deploy.sh`
restarts it onto the current code and checks it answers over the tailnet.

## After a reboot

A reboot takes everything with it. `scripts/restart.sh` brings the stack back and is
idempotent, so re-running it is safe:

```sh
scripts/restart.sh              # dashboard + the sessions that were running
scripts/restart.sh --dash-only  # just the dashboard
```

It starts the dashboard, re-adds the tailnet `serve` mapping only if it
actually went missing, starts the terminal service, then brings back the
Claude cards and codex terminals that were running before -- the server
keeps that list in `~/.roost/running.json` -- and nothing that was stopped.
With no list (a first run) it presses every Claude card. It reports what
came up and names any running Claude session still without remote control,
by its page and its dtach socket.

**It will not answer a trust prompt for you.** A folder Claude Code has not
seen stops on "do you trust this folder", and the option order is not stable —
one session showed `No, exit` first, so a canned "1" would exit rather than
trust. The script names any session still lacking remote control and tells you
which one to attach to; read the prompt before answering.

## Tailscale — tailnet only, HTTPS only

```sh
sudo tailscale serve --bg --https=8444 unix:$HOME/.roost/roost.sock
tailscale serve status      # prints the URL for this host
```

Open `https://<machine>.<tailnet>.ts.net:8444/` from any tailnet device.
`serve` (as opposed to `funnel`) is reachable only inside the tailnet.

**One mapping, and no others.** There is deliberately no plain-HTTP port: it
was a second door onto the same dashboard and not a secure context, so the
browser withholds the clipboard API there. And there is no mapping for `/term`
or straight to ttyd — either would hand a writable shell to anyone the tailnet
ACL admits, since roost would never see the request and never check
`allow_logins`. `/term` is relayed through the server instead.

The first HTTPS request triggers Let's Encrypt issuance via DNS-01, which can
fail for a while and then succeed. Failures are self-perpetuating: each
attempt burns one of the 5 failed-authorizations-per-hour the rate limit
allows, so a bad hour looks permanent. Wait out the window and re-test before
concluding anything — check the cert with
`openssl s_client -connect <host>:8444 | openssl x509 -noout -dates`.

## Who may use it

`allow_logins` in `config.json` is the gate:

```json
"allow_logins": ["you@example.com"]
```

`tailscaled`'s serve proxy stamps `Tailscale-User-Login` on every request it
forwards and **overwrites any copy the client sent**, so the header is safe to
authenticate on — but only because nothing else can reach roost: it listens
on a private Unix socket, not a port. The check runs at
the top of every GET and POST, `/term` included, and every mutating route
additionally requires a same-origin fetch.

**An empty list stops the server from starting**; serving every tailnet peer
is `"allow_anyone": true`, spelled out, and the terminal is a writable shell.
See
[`SECURITY.md`](../SECURITY.md) for the whole model, the deny list that keeps
credentials out of the file viewer, and the checklist before standing this up
somewhere new. `/api/whoami` shows what serve is asserting about you.

## Config

`scripts/onboarding.sh` writes the first one: it asks for the folder your
repositories live in and the tailnet login allowed in, guesses both, and
leaves the session list empty — the **+** button in the top bar fills it by
browsing that root.

`config.json` is **not tracked by this repository** — the dashboard writes
`card_order`, `favorites` and new sessions into it, and one machine's folder
list is not another's. It belongs in a repository of its own: put a
`roost-config/` directory at the repo's top and the server, `scripts/restart.sh`,
`scripts/term.sh`, `scripts/fork-session.sh` and `ccmsg` all read `roost-config/config.json`
instead, with `ROOST_CONFIG_DIR` overriding both. That directory can then be
a private repository, so the config is versioned and backed up without this
one ever carrying it. A fresh clone has none, and everything falls back to
the file at the repo's top.

It is a directory rather than a symlinked file on purpose: the config is
replaced by rename on every write, which would destroy a symlink the first
time you reordered a card and silently leave the versioned copy stale.
Run it **before** starting the server: with no config of its own the server
copies `config.example.json`, whose placeholder login refuses everybody, and
`scripts/onboarding.sh` then finds a config already there — `--force` rewrites it.
Keys beginning with `_` in the template are notes; the server strips them.

```json
{ "display_suffix": "2", "src_dir": "~/src",
  "allow_logins": ["you@example.com"],
  "folders": ["blog", "work", "tools", "backend", "roost"] }
```

| key | what |
|---|---|
| `socket` | the Unix socket the server listens on (default `~/.roost/roost.sock`) |
| `ttyd_socket` | the terminal service's Unix socket (default `~/.dtach/ttyd.sock`) |
| `src_dir` | where `folders` are resolved from (default `~/src`), and what the **+** picker searches |
| `allow_anyone` | `true` lets the server start with an empty `allow_logins`, serving every tailnet peer. A shell for anyone the ACL admits: say it deliberately or not at all |
| `folders` | the Claude sessions, one card each |
| `allow_logins` | tailnet logins allowed to use the dashboard at all; the server refuses to start with it empty |
| `hosts` | extra `Host` names to accept besides loopback and `*.ts.net` (e.g. a custom domain in front of serve) |
| `display_suffix` | per-machine postfix on card labels and `/rc` names |
| `fallback_model` | model for a session with nothing to resume |
| `claude_md_template` | the repository a new one may start from (default `~/src/claude-md-template`) |
| `clone_base`, `clone_urls` | where a missing folder is cloned from |
| `repo_sources` | GitHub orgs and users the **+** picker offers to clone from, e.g. `[{"org": "your-org"}, {"user": "your-login"}]`; listed through `gh`, which must be logged in. Public repositories are marked |
| `file_roots` | override the viewer's roots |
| `card_order`, `favorites` | written by the page; do not hand-edit while it runs |

A `folders` entry may be a bare name (resolved to `src_dir/<name>`), a path
relative to `src_dir`, or `{"path": …, "name": …}` when the card should not be
called after the directory:

```json
"folders": ["work", {"path": "work/platform/firmware", "name": "fw"}]
```

Use the explicit form for a nested repo: a bare `"sim"` resolves to
`src_dir/sim`, and since that does not exist the card would *clone a
second copy* there instead of opening the one you have. A `clone_urls` entry
is keyed by the **name**, so an overridden one needs it.

If a folder is missing on this machine, Start clones it first — visibly, in
the session's own terminal — then launches claude. The URL is
`clone_urls[name]` if present, else `clone_base/<name>.git`:

```json
"clone_base": "https://github.com/your-org",
"clone_urls": { "myrepo": "https://github.com/another-org/myrepo.git" }
```
