# Security audit — September 2026

**Status: internal only. Do not publish this repository.** The review below
found enough serious problems that roost stays private until the open items
at the end are settled.

The review ran in four rounds (2026-09-16), each by several independent
reviewers with different focus areas. Every finding below was reproduced
against a disposable instance (separate `HOME`, separate socket) before it
was fixed, and every fix was re-tested against the same reproduction. The
live instance was then restarted on the fixed code and checked end to end
over the tailnet.

Fixed in commits `411168c`, `bcf51f9`, `816fd55`, `afb3861`, `b3b0ed3`,
and the round-4 commit that adds the section below.

Severity is for this deployment: one owner, a tailnet, a WSL2 workstation.

---

## Critical

| # | Finding | How it was reachable | Fix |
|---|---|---|---|
| C1 | **Cross-site websocket hijacking of the terminal.** `/term` (a GET) never ran `same_site()`, and ttyd ran without `-O`. | Any web page visited from a tailnet device could `new WebSocket("wss://<host>.ts.net:8444/term/ws?arg=<name>")`; `tailscaled` stamped the victim's login, so the identity check passed. Result: a writable shell. The hostname is discoverable from Certificate Transparency logs. | `/term` requires `same_site()`; a websocket handshake without `Origin` is refused; ttyd runs with `-O`. |
| C2 | **Any Windows process (and any local account) could get a shell.** roost and ttyd listened on `127.0.0.1`, and the design assumed only the owner can reach loopback. | Under WSL2 mirrored networking, Windows and Linux share loopback. A Windows `curl.exe` sending its own `Tailscale-User-Login` got the dashboard and a `101` terminal websocket. The same applies to other Linux accounts and host-networked containers. | roost listens on `~/.roost/roost.sock`, ttyd on `~/.dtach/ttyd.sock` (both dirs `0700`); `tailscale serve` targets `unix:`. No TCP listener remains. |

## High

| # | Finding | How it was reachable | Fix |
|---|---|---|---|
| H1 | **Code execution from a repository's `.git/config` on hover.** `git status` / `check-ignore` / `log` ran with repo config: `core.fsmonitor`, clean filters, and `gpg.program` with `log.showSignature` on a signed commit all executed. | Hovering a path in any checkout that arrived with a hostile `.git` (tarball, zip, copied tree). All three vectors reproduced. | Every git call pins the command-running keys with `-c` (which beats repo config, `include.path` and `includeIf`), blanks every filter driver the repo defines, ignores submodules, runs with a hardened environment, and runs in its own process group so a timeout kills helpers too. |
| H2 | **Messages between agents ran as shell commands.** `ccmsg` treated every non-Claude dtach session, and every tmux session, as an agent. Messages end with Enter. | `ccmsg send`, forward, handover and slot routes (including sticky "auto" routes) could deliver another agent's answer — which may quote web content — into a plain shell. `;` and `$(...)` both executed in the reproduction. | Targets must be launched as `claude`/`codex` **and** have a live agent process (dtach: found via `/proc`; tmux: `pane_current_command`). |
| H3 | **Whole-server freeze from one markdown file.** `_MD_LINK` and the `\(…\)` / `$$…$$` math patterns were quadratic; Python's `re` holds the GIL. | Opening a crafted `.md` (e.g. an agent-written file) stalled every request: 82 s for a 200 KB link pattern, 21 s for a 384 KB math pattern. | Patterns bounded; inline markup skipped past 50 KB; table-separator test skipped on long lines. Both payloads now render in milliseconds. |
| H4 | **Credential files served by the file viewer.** `$HOME` is a viewer root and the deny list missed real secrets. | `~/.codex/auth.json` (present on the workstation), `~/.claude/backups/.claude.json.backup.*` (can hold the OAuth account), `.env.*`, `.envrc`, `.gitconfig`, Terraform state, other agents' config dirs, keyrings, more history and key formats. | Deny list extended (see `_DENY_*` in `server.py` and SECURITY.md §4). It remains a deny list — see open items. |
| H5 | **Advice to set the tailscale operator.** `restart.sh` told users to run `tailscale set --operator=$USER`. | With it set, any process running as the user — the agents included — can `tailscale funnel` the dashboard to the internet without sudo. | Advice removed; docs say to leave it unset and add the serve mapping with sudo. **The operator is still set on the workstation** (open item). |

## Medium

| # | Finding | Fix |
|---|---|---|
| M1 | No clickjacking protection: a framed dashboard or terminal takes same-origin clicks and keystrokes. | `X-Frame-Options: SAMEORIGIN` on every response; cross-site `/term` refused. |
| M2 | DNS rebinding: a rebound page could reach the loopback port with a header of its choosing. | `Host` must be loopback, `*.ts.net`, or listed in `hosts`. (Also moot now that there is no TCP port.) |
| M3 | Empty `allow_logins` silently meant "open". | The server refuses to start unless `"allow_anyone": true` is set explicitly. |
| M4 | No read timeout: a client that never finished its headers held a thread forever, before the identity check could run. | Handler socket timeout of 30 s (cleared for relayed terminals). |
| M5 | A FIFO planted as `.git/HEAD` hung request threads forever; a FIFO behind `include.path` or `mailmap.file` hung every git call. | Git metadata read only if it is a regular file (non-blocking open); git config probe cached per repo with a 2 s timeout; mailmap pinned to `/dev/null`. |
| M6 | NUL bytes in a code fence crashed rendering, so an agent (or content it read) could make its own transcript unreadable in the dashboard. | NUL stripped before the placeholder stash in both renderers. |
| M7 | Terminal restart with an empty or prefix name (`term:`, `term:fo`) matched other sessions in an unanchored `pkill`. | Empty names refused; pattern anchored and escaped. |
| M8 | Template values reached HTML/JS unescaped or with the wrong escaping (`/terminals`, `/logs`, `/codex` option lists; `__HIST__`, `__TERMOF__`, `__FILE__`, `__HOME__`, `__CWD__`, `__HERE__` in scripts). | HTML-escaped for HTML, JSON with `</` escaped for scripts. |
| M9 | Identity taken from the first of several `Tailscale-User-Login` headers. | A request with more than one is treated as having none. |

## Low

| # | Finding | Fix |
|---|---|---|
| L1 | Control characters in forwarded messages acted as keystrokes (`^C`, escape sequences). | Stripped in `ccmsg.send`. |
| L2 | `/api/paste`, `/api/term-claim`, `/api/favorite`, `/api/screen` accepted unvalidated names (path traversal into `~/.dtach`, unbounded dicts, a favorite that broke drag-reorder). | Names validated; dict sizes capped. |
| L3 | `/api/reorder` crashed on a non-object body. | Body type checked. |
| L4 | `fork-session.sh` pasted the session name into Python source; `update-claude.sh` typed an unvalidated session id into a shell; `term.sh --forget` accepted `../`. | Names/ids validated; values passed through the environment. |
| L5 | State files world-readable (`~/.roost`, `slots.json`, `config.json`, pasted images, `~/.dtach/*.cmd`, trace log in `/tmp`). | `umask 077` in the server and scripts; `~/.roost` and `~/.dtach` forced to `0700`; trace moved to `~/.roost` with a size cap. |
| L6 | `config.json` / `slots.json` written non-atomically without a lock; a torn write left the server unable to start. | Atomic replace under a lock; slot sends serialised (no double-send). |
| L7 | `Content-Disposition` filename allowed CR/LF. | Restricted to printable ASCII. |
| L8 | JSON viewer crashed on mixed lists and deep nesting. | Validated and caught. |
| L9 | Pages loaded KaTeX/highlight.js from cdnjs as a fallback, the file page's CSP allowed cdnjs, and sandboxed HTML could load Google Fonts. | All removed: pages load only from `vendor/`. |
| L10 | Vendored libraries had no integrity check. | `vendor/SHA256SUMS`; `vendor/fetch.sh` verifies downloads before replacing anything. (The committed files were confirmed identical to upstream.) |
| L11 | `git clone` on tap interpolated the URL unquoted into a shell line. | Quoted, with `--`. |
| L12 | SECURITY.md overstated several protections (sandboxed HTML "cannot reach the network", empty `allow_logins` "the default", control-char stripping making messages safe). | Corrected. |

## Checked and found sound

Route-by-route identity and same-site enforcement; absolute-form request
lines; header folding and request smuggling through the relay (each relayed
connection is dedicated and closed); cross-tailnet Funnel pages (`ts.net` is
on the Public Suffix List, and Origin must equal Host); no CORS headers and no
JSONP; path containment and symlink resolution; `/proc`, `/dev` and `/mnt/c`
escapes; `/tmp` ownership rule; raw file types (SVG is never served as an
image, everything raw is `nosniff` + sandboxed); transcript and markdown
escaping; KaTeX with `trust` off (0.16.11 is not affected by the 2024 CVEs;
CVE-2025-23207 needs `trust`); highlight.js 11.9.0; no `postMessage`
listeners; tmux targets and format strings; dtach push framing; subprocess
argument lists (no `shell=True`); the remaining markdown regexes.

---

## Rollout notes

- Moving `tailscale serve` to a `unix:` target needs root (the operator
  setting is not enough), so the dashboard was unreachable until the mapping
  was changed with sudo. Change the mapping **before** restarting the server.
- Through a `unix:` target, serve sends `Host: localhost` and the real host in
  `X-Forwarded-Host` (replacing any client copy — verified). The same-origin
  check compared `Origin` with `Host`, so every terminal websocket and every
  POST carrying `Origin` was refused, and terminals sat in a reconnect loop.
  The checks now use the forwarded host, and the relay passes it to ttyd as
  `Host` so ttyd's `-O` agrees. Re-verified live: same-origin websocket 101,
  cross-site and origin-less 403, same-origin POST 200, cross-site POST 403.

## Round 4 — re-analysis of `b3b0ed3`

Five more reviews: regression tests of every finding above, the socket design
and the live deployment, attacks driven by agents and injected content, a
fresh read of the code the earlier rounds skimmed, and the browser side in a
real headless Chromium. Everything below was reproduced on a disposable
instance, fixed, and re-tested, including the terminal end to end in a
browser.

The regression tests confirmed 26 of the 28 fixes above. H2 was bypassed and
M1 was incomplete; both are fixed below.

| # | Sev. | Finding | Fix |
|---|---|---|---|
| R1 | High | **H2 bypass.** The agent check accepted a dtach session if *any* process in it was named claude/codex/node, so a plain shell with a leftover background `node` still received messages, which ran as commands (`echo OWNED > /tmp/mark` reproduced). | Below the dtach master there may be only `bash -c` wrappers and the agent; any interactive shell, REPL or stray job disqualifies the session. tmux: the terminal's foreground process must be the agent. `node` counts only when running claude/codex. Real sessions (19) are all still targets; the bypass is refused. |
| R2 | High | **Start / restart? answered prompts.** On a session waiting on a permission or trust prompt they typed `/rc …`⏎ or `/exit`⏎, and the Enter picked the highlighted answer (usually "yes"). The `/rc` panel check also matched its words anywhere on screen, and trusted "waiting" blindly for paneless sessions. | Nothing is typed into a waiting session; the panel's Enter needs its words on the last lines. `restart.sh` inherits this. |
| R3 | Medium | **One malformed JSON file blanked the dashboard.** `null` in `~/.claude/sessions/*.json`, or `[]` in a rollout, made `/`, `/api/status` and `/codex` return nothing. | Records are type-checked field by field; wrong-shaped transcript lines are skipped; any unexpected error answers 500. |
| R4 | Medium | **tmux terminal definitions mistaken for dtach sessions.** `ensure_claude_term` writes `~/.dtach/<name>.cmd` for a tmux session; Start then treated it as the session's own definition and launched a tmux client instead of claude. `restart()` did not handle dtach sessions at all. | A definition that attaches to tmux is never a session definition; restart is dtach-aware. |
| R5 | Medium | **Terminal page framable from same-site pages.** ttyd's relayed page carried no framing headers, and `/term` accepted `Sec-Fetch-Site: same-site` — every tailnet machine (a peer's public Funnel page included) and every other port here. Framed keystrokes reached the shell. | roost adds `X-Frame-Options`, `frame-ancestors`, `nosniff`, `no-referrer` and `no-store` to ttyd's responses as it relays them; `same-site` is no longer accepted anywhere. |
| R6 | Medium | **Auto routes looped.** The one-hop guard existed only in `ccmsg forward`; two sticky routes pointing at each other forwarded answers back and forth indefinitely. | An answer to a forward is held for a click; each route auto-sends at most once a minute. |
| R7 | Low–Med | **`cd /` in any `.cmd` made `/` a viewer root**, exposing `/proc/<pid>/environ` of every agent. | Session roots must lie under `$HOME` or `src_dir`, from the definition's leading `cd` only. |
| R8 | Low–Med | **Cross-site GETs spent server resources.** Any page could request `/icon.png` at 1009 sizes (≈2 s of pure-Python drawing each) or whole transcripts; a 40-request burst took `/api/status` from 20 ms to 7.6 s, and the socket's backlog of 5 turned serve away. | Cross-site GETs refused except a top-level visit to `/`; icons at six fixed sizes; backlog 64. |
| R9 | Low–Med | **Link text could mask its destination** (`[/home/you/report.md](https://evil…)`). | The host is shown beside any link whose text is not its address. |
| R10 | Low | **File views and raw files were framable** (M1 incomplete). | Framing headers on both. |
| R11 | Low | **`<!--<script>` in a value embedded in a page script** (terminal text, a folder name) swallowed the rest of the page. | `<`, `>`, `&`, U+2028/2029 escaped in every embedded value. |
| R12 | Low | **The pages' CSP allowed inline script**, and directory pages — into which files are loaded — had none. | A per-response nonce policy on every page, with no `'unsafe-inline'` for scripts. Verified in Chromium: no violations; KaTeX, highlighting, the terminal and in-page navigation work. |
| R13 | Low | **Hardlinks bypassed the deny list** (`/tmp/notes.txt` → `~/.ssh/id_rsa` was served). | Files with more than one link are refused. |
| R14 | Low | **Host check parsed loosely** (`evil.com,box.ts.net` passed; not browser-reachable). | Exact `name[:port]` match. |
| R15 | Low | **Custom socket paths in shared directories** could be squatted (a foreign ttyd would receive keystrokes); a regular file at the path was deleted. | Socket directories must be ours and 0700; the relay checks that ttyd runs as us (`SO_PEERCRED`); only a stale *socket* is removed; `run.sh` backs off when startup is refused. |
| R16 | Low | `model_of` built a transcript path from an unchecked `sessionId`; `ccmsg` trusted aliases and session ids from dead or malformed records. | Checked ids; records of dead processes ignored. |
| R17 | Info | `restart.sh` ignored `ttyd_socket`; README and ONBOARDING described a loopback port and omitted `sudo`. | Fixed. |

Also confirmed sound in this round: `X-Forwarded-Host` handling (duplicate,
empty, CR/LF, trailing dots, userinfo); socket and directory modes; no TCP
listener left for roost or ttyd, and nothing answering Windows on the old
ports; xterm.js in ttyd 1.7.7 (no OSC 52 clipboard writes; OSC 8 links need a
confirm showing the real URL; sixel, zmodem and window operations off); no
route acting on transcript text by itself; git execution (every
program-naming key reachable by roost's commands is pinned); the markdown
patterns; FIFOs; request smuggling through the relay.

Incidents during the review: two cleanup commands (`pkill -f`) matched more
than intended — once the live server, which `run.sh` restarted within a
second, and twice the reviewer's own shell. Processes are now stopped only by
exact pid.

## Open items

1. **Tailscale operator is set on the workstation.** Clear it:
   `sudo tailscale set --operator=` (the serve mapping survives). Tailscale
   SSH is also enabled on this machine.
2. **Three serve mappings (`:8300`, `:8301`, `:8410`) point at loopback ports
   where nothing listens.** Under WSL2 mirrored networking any Windows
   process could bind one and be served to the tailnet under this machine's
   name, with a valid certificate, receiving every visitor's tailnet login.
   Remove them (`sudo tailscale serve --https=<port> off`) or point them at
   `unix:` sockets.
3. **Messages from other agents look exactly like the owner typing.** The
   only provenance is a plain `[forwarded by @x]` prefix, which any text can
   contain, and `/api/msg` adds none. A compromised agent can instruct
   another as if it were you. Proposed: an explicit untrusted-text envelope,
   and neutralising attribution markers inside forwarded text.
4. **Session records and transcripts are trusted for display and routing.**
   An agent can plant a record that makes a card, the history tab or a
   forward show words the session never said.
5. **The file viewer's `$HOME` root relies on a deny list.** An allow-list of
   subtrees would be sturdier.
6. **Thread count is not capped**, and there is still no rate limiting or
   audit log.
7. **Processes running as the owner** (every agent) can open the sockets and
   drive any session. By design, and the largest remaining exposure.
8. **Publishing.** The local branch `public` holds a scrubbed snapshot from
   before rounds 3 and 4; it is stale and must not be pushed.
