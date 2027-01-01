# roost

Remote control for the agent sessions running on a workstation — **Claude Code
and codex alike** — from any device on your tailnet, in an ordinary browser.
Nothing to install on the device, nothing on the internet. Grok Build, Gemini
CLI, Pi, Copilot CLI and OpenCode can be switched on too (beta; see
[`docs/using.md`](docs/using.md)).

One page lists every session as a card. A card opens that session: its
conversation, read from the agent's own log and rendered as markdown, with a
box to send it a message; and its real terminal. Paths in either open in a
file viewer with a tree and the git state of each file.

![The dashboard: a card for each session, coloured by what it is doing — working, waiting on a question, waiting on a job, stopped](docs/img/dashboard.png)

```
browser → tailscale serve → src/server.py → ttyd → dtach → claude | codex
```

One Python file, standard library only: no dependencies, no build step, no
database. It listens on a Unix socket, never a TCP port, and `tailscale serve`
is the only way in.

## Quick start

Needs Python 3, [Tailscale](https://tailscale.com), `dtach`, `ttyd` and tmux;
[`docs/onboarding.md`](docs/onboarding.md) has every step.

```sh
git clone <this repo> ~/src/roost && cd ~/src/roost
scripts/onboarding.sh                    # writes config.json: your repos' folder, your login
tmux new-session -d -s roost-web -c ~/src/roost
tmux send-keys -t roost-web scripts/run.sh Enter
scripts/term.sh                          # the terminal service
sudo tailscale serve --bg --https=8444 unix:$HOME/.roost/roost.sock
```

Then open `https://<machine>.<tailnet>.ts.net:8444/` and press **+** to add a
session. After a reboot, `scripts/restart.sh` brings everything back.

## What it looks like

A session's page: its conversation, read from the agent's own log, with the
goal it is working to and a box to send it a message.

![A session's web view: the conversation with a code block and a linked file path, the goal line, and the message box](docs/img/session-web.png)

On a phone, which is where it is mostly used:

<p>
<img src="docs/img/dashboard-phone.png" width="300" alt="The dashboard on a phone: one card per session, with the other session of a folder as a pill beside it">
<img src="docs/img/session-phone.png" width="300" alt="A session's web view on a phone">
</p>

A sweep across a session brings in the next one under the finger; a
conversation scrolls as any page does:

<p>
<img src="docs/img/swipe-phone.gif" width="300" alt="Animation: a finger sweeps a session's conversation aside and the next session's comes in beside it, then opens">
<img src="docs/img/scroll-phone.gif" width="300" alt="Animation: on a phone, a card is tapped for its actions, the session is opened and its conversation scrolled">
</p>

A path in an answer is a link. It opens the file in the viewer, with the
tree of its folder beside it:

![Animation: a file path in an agent's answer is clicked; the file opens in the viewer with the tree of its folder, and another file is picked from the tree](docs/img/files-desktop.gif)

Select a passage of a conversation and say what you want done with it —
ask about it, have it explained, expanded or fixed. Notes pile up and go
to the agent together, as one message:

![Animation: a passage of a conversation is selected and Expand chosen, another is selected and a question typed, and both notes are sent as one message](docs/img/notes-conversation.gif)

The same on a file, sent to the session that works in its folder:

![Animation: in the file viewer a passage is selected and a note asks to explain it, another is marked to fix, and both are sent to a session](docs/img/notes-file.gif)

In a desktop browser, and the settings behind the cog — installed
versions, and the other agent programs that can be switched on:

![Animation: in a desktop browser, a card is opened, the conversation scrolled, and the cog opened](docs/img/scroll-desktop.gif)

![The cog: the server's health, installed versions of Claude Code and codex, and the harnesses that can be switched on, each marked beta](docs/img/settings.png)

Everything in these pictures is made up: they are taken from a throwaway
instance with stand-in sessions ([`docs/screenshots.md`](docs/screenshots.md)).

## Layout

| folder | what |
|---|---|
| `src/` | `server.py`, and the tools agents run: `ccmsg` (messages between sessions), `roost-guard` and `roost-watch` (hooks), `roost-handoff` |
| `scripts/` | bring-up and maintenance: `onboarding`, `run`, `term`, `attach`, `restart`, `deploy`, `fork-session`, `update-claude` |
| `tests/` | the harnesses; `bash tests/all.sh` runs them all |
| `docs/` | everything below |
| `vendor/` | KaTeX and highlight.js, pinned by `vendor/SHA256SUMS` |

## Documentation

- [`docs/onboarding.md`](docs/onboarding.md) — the moving parts, standing it up, a map of the code
- [`docs/using.md`](docs/using.md) — the dashboard, a session's page, the file viewer
- [`docs/agents.md`](docs/agents.md) — how sessions run, Claude Code and codex specifics, the guard, handoffs
- [`docs/setup.md`](docs/setup.md) — running it, reboots, Tailscale, who may use it, `config.json`
- [`SECURITY.md`](SECURITY.md) — the threat model; read it before exposing this anywhere

## License

MIT — see [`LICENSE`](LICENSE). The vendored libraries under `vendor/` keep
their own licenses (KaTeX: MIT; highlight.js: BSD-3-Clause; Inter and the
KaTeX fonts: SIL OFL 1.1).
