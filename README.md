# roost

**One place to run all your coding agents — from your phone or your desk.**

roost is an open-source uber-harness. Claude Code, codex, Grok Build, Gemini
CLI, Pi, Copilot CLI and OpenCode run side by side on your workstation, and
roost puts them behind one page in any browser. Remote access is built in and
the page is designed for a phone first, so the work keeps moving whether you
are at your PC or away from it.

**[Try the demo →](https://adi-oltean.github.io/roost/)** In your browser,
nothing to install: made-up sessions to open, read, swipe and type into.
Nothing runs behind it.

![Animation: the dashboard with a card per session; one is opened to its conversation, then switched to its terminal tab, a line is typed there and answered, and it is switched back](docs/img/modes-desktop.gif)

## Why

Agents work for an hour and then stop on one question. If you are not at the
terminal when that happens, everything waits. With several of them, in
several terminals, you spend the day checking which one needs you.

- **You see who needs you.** Every session is a card, coloured by what it is
  doing: **green** is working, **purple** is waiting on your answer to a
  question, **blue** is idle and ready for the next thing, dark green is
  waiting on a job it started, grey is stopped.
- **You can answer from anywhere.** Read what the agent said and reply from
  your phone — on the sofa, in a queue, between meetings. Swipe from one
  session to the next.
- **Web and terminal, one tab apart.** The web view shows the conversation as
  a readable page with a message box. The terminal tab is the agent's real
  terminal, for anything the web view does not cover. Same session, same page.
- **Any agent, one way of working.** Use the harness that suits the job, or
  two on the same repository, without learning a different remote for each.
- **Yours, and private.** It runs on your machine and is reached over your own
  Tailscale network: nothing to install on the phone, nothing on the internet.
  One Python file, no dependencies.

Claude Code and codex are on from the start; the other harnesses are beta and
are switched on in the settings.

## On a phone

A sweep across a session brings in the next one under the finger. A tap on a
card shows its actions; a conversation scrolls as any page does.

<p>
<img src="docs/img/swipe-phone.gif" width="300" alt="Animation: a finger sweeps a session's conversation aside and the next session's comes in beside it, then opens">
<img src="docs/img/scroll-phone.gif" width="300" alt="Animation: on a phone, a card is tapped for its actions, the session is opened and its conversation scrolled">
</p>

## Files and notes

A path in an answer is a link. It opens the file in the viewer, with the
tree of its folder beside it:

![Animation: a file path in an agent's answer is clicked; the file opens in the viewer with the tree of its folder, and another file is picked from the tree](docs/img/files-desktop.gif)

Select a passage — of a conversation or of a file — and say what you want
done with it: ask about it, have it explained, expanded or fixed. Notes pile
up and go to the agent together, as one message.

![Animation: a passage of a conversation is selected and Expand chosen, another is selected and a question typed, and both notes are sent as one message](docs/img/notes-conversation.gif)

![Animation: in the file viewer a passage is selected and a note asks to explain it, another is marked to fix, and both are sent to a session](docs/img/notes-file.gif)

## Harnesses

![The settings: the agent programs roost can run, each with a switch, the ones besides Claude Code and codex marked beta](docs/img/harnesses.png)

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

## How it works

```
browser → tailscale serve → src/server.py → ttyd → dtach → the agent program
```

One Python file, standard library only: no dependencies, no build step, no
database. It listens on a Unix socket, never a TCP port, and `tailscale serve`
is the only way in. The web view is read from each agent's own log.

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

Everything in the pictures above is made up: they are taken from a throwaway
instance with stand-in sessions ([`docs/screenshots.md`](docs/screenshots.md)).
