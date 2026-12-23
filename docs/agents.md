# Agents

How sessions run, what is particular to Claude Code and to codex, and the two tools agents use directly: the guard and handoffs.

## How a session runs

Every agent session lives under **dtach**, not tmux:

```
ttyd  (browser ⇄ pty)  →  dtach  (persistence)  →  claude | codex
```

dtach rather than tmux precisely because it does *no* terminal emulation and
no redraw — it only detaches the process from its terminal, so a full-screen
TUI behaves as it would natively while surviving every disconnect. Close the
tab and the work continues; reopen the card to reattach, or attach from a
terminal with `dtach -a ~/.dtach/<name>`.

tmux appears in exactly one place: the dashboard server itself runs in a
long-lived pane called `roost-web`. No session depends on it.

| kind | defined in | started by | has |
|---|---|---|---|
| **Claude Code** | `config.json` → `folders` | **Start** on its card | terminal, transcript, `/rc` remote-control link |
| **codex** | `~/.dtach/<name>.cmd`, written by `scripts/term.sh` | **Start** on its card | terminal, transcript |

Running the dashboard itself is in [`setup.md`](setup.md).

## Claude Code specifics

### The `/rc` dialog is dismissed for you

`/rc` answers with a Remote Control panel ("Continue" / "Enter to select")
that **blocks the session until someone presses Enter**. Until then it accepts
nothing from the web and looks dead — while the card still shows the bridge is
up. Two sessions were wedged this way, so the button meant to restore remote
control was itself taking sessions off the air.

After sending `/rc`, roost waits for that panel and presses Enter. It matches
on the dialog's own text rather than sending Enter blind, so a stray keystroke
never lands in a half-typed message. If no panel appears the press reports
`(no dialog seen)` and nothing is sent.

### Fallback model

The `||` leg — a folder with no conversation to resume — uses `fallback_model`
from `config.json` (default `opus`). Deliberately not the priciest tier: a
brand-new session in an empty folder is the last place to pay a premium. Set
it to `sonnet` to spend less still. Resumed sessions are unaffected; they keep
the model they were already on.

### Keeping resumed sessions whole

Sessions launch with `--autocompact 1m`. Left at the default, resuming a long
conversation compacts it — the wrong trade for sessions whose value *is* the
accumulated history. 1M is the maximum the flag takes (below 100k is rejected,
and there is no "off"), matching the 1M-context models they run on. A session
already running keeps whatever it started with; use `/autocompact 1m` inside
it to change that.

### Updating Claude Code

`claude update` replaces the binary, but a running session keeps the old code
in memory until it restarts. That surfaces later as:

> API Error: 400 Claude Code 2.1.248 does not support this model; version
> 2.1.251 or newer is required.

The binary is fine there — the *session* is stale.

```sh
scripts/update-claude.sh            # update, then restart idle stale sessions
scripts/update-claude.sh --check    # report only, change nothing
scripts/update-claude.sh --force    # also restart busy ones (loses in-flight work)
scripts/update-claude.sh --only NAME
```

It restarts with `--resume <sessionId>`, never `--continue`, so each session
comes back as the *same* conversation with the same bridge and your pinned
links keep working. Busy sessions are skipped by default, and so is the
session it is running in — restart that one yourself.

## codex specifics

codex sessions are not in `config.json`. Each is a definition file under
`~/.dtach/`, written by the **+** button in the top bar, or by `scripts/term.sh`:

```sh
scripts/term.sh data 'cd ~/src/data-analysis && codex'              # define; card appears
scripts/term.sh t42  'cd ~/src/docs/t42 && codex resume <id>'       # resume one
scripts/term.sh shell bash                                          # just a shell
scripts/term.sh --list                                              # what is defined
scripts/term.sh --forget <name>                                     # forget one
scripts/term.sh --stop                                              # stop serving them
```

**Start** launches it. A folder codex has not seen before opens on its trust
prompt — answer that once, in the terminal.

codex writes every session to `~/.codex/sessions/<Y>/<M>/<D>/rollout-*.jsonl`:
structured, complete, independent of any terminal. That is what the history
tab reads, and what `/codex` renders as a standalone page listing recent
sessions by folder and time.

## Refusing what would have been refused

An agent proposes `cd x && git status`, or a four-stage pipeline, or a
heredoc. If this workspace's rules say no to that shape — write a script and
run it, use `git -C`, use the file tools — the session stops and waits for
somebody to say so. On a machine nobody is watching, that wait is hours, and
it ends with the answer everyone knew in advance.

`src/roost-guard` is a **PreToolUse hook** for that: both Claude Code and codex
run one before a tool call and let it block the call outright, handing the
reason back to the model rather than to a person. The refusal is instant and
the session keeps going.

```sh
echo 'cd /tmp && ls' | src/roost-guard --explain    # what it would decide
src/roost-guard --test                              # the rules, against their cases
src/roost-guard --install                           # what to add, and where
```

Every shell command goes through a script under `tmp/ro`, `tmp/ra` or
`tmp/rw` (or `tmp/danger`); `git` and `gh` are the only plain commands. Any
other one-off -- however plain, `ls` or `prlimit … lean x.lean` -- is
refused with the note. Within that, it refuses commands joined by `&&`, `||` or `;`, pipelines longer than one
filter, command substitution, heredocs, redirection, `python3 -c`, and
`cat`/`grep`/`find` used where the file tools do the job — each with the
sanctioned alternative in the reason, because an agent told only "no" tries
another spelling. Destructive commands (`rm`, `git reset --hard`,
`git push --force`) are sent to **you** rather than refused: that is the
prompt that should reach a person. A bad-form command is refused every time,
never turned into a question: each refusal carries the note "put this
command in a script under tmp/ro … are the instructions not clear?", and a
repeat says how many times it has been refused. (It used to escalate to a
prompt after three, which put the person back in the loop the guard exists
to keep them out of; `"escalate_after": 3` in `~/.roost/guard.json` brings
that back for a machine that wants it.)

**Read-only, enforced.** A script under `tmp/ro` is the one kind that is
approved once and run from then on unseen, and "read-only" was only its
folder's name: the guard passed it by its path, whatever it held.
`src/roost-ro tmp/ro/<name>.sh` runs it under bubblewrap with every
filesystem mounted read-only -- the repository, `$HOME`, `/tmp` -- and a
private, empty `TMPDIR` for scratch, so a write fails in the kernel however
the script was edited after it was approved. With `"ro_sandbox": true` in the
policy (this repository's `.roost-guard.json` has it) the guard refuses a
`tmp/ro` script run any other way and says the command to use; the allow
rule to give an agent is then `Bash(src/roost-ro tmp/ro/*)`, not
`bash tmp/ro/*.sh`. A script that has to write -- a screenshot, a log --
belongs in `tmp/ra` or `tmp/rw`. It needs `bwrap` and refuses to run
without it. What it does not stop is anything that is not a write to a file:
the script can still POST to a socket, push, or signal a process.
`src/roost-ro --test` checks the mount holds here. One thing a script
loses inside it: bubblewrap runs it in a user namespace of its own, where
another process's `/proc/<pid>/cwd` and `environ` cannot be read, so a check
that asks where a process runs or what it was started with sees nothing --
`pgrep` and `pstree` still work. Such a check goes in `tmp/ra`.

How long sessions spent waiting on you -- any question, permission or
approval -- is measured by the server and shown in the dashboard header
("waited on you, 24h: …", by session on a tap); every wait is a line in
`~/.roost/waited.jsonl` with what it waited on, and `/api/waited?hours=N`
sums them.

Operators inside quotes are text, not operators: it walks the command rather
than matching a regex over it, so `grep 'a && b'` is allowed. Rules are
turned off per machine in `~/.roost/guard.json` or per project in
`.roost-guard.json`, and every refusal is one line in `~/.roost/guard.jsonl`.

The hook is one of two ways roost can refuse, and the better one. With
`auto_decline` set and no hook installed, roost instead watches for a session
stopped on a question it can judge and presses **Escape** itself — nothing to
add to the agent's configuration, and it works on a session that was already
running. It is the weaker path, and its limits are worth knowing before you
rely on it:

- **Escape cancels the whole batch, not one call.** An agent that sends a
  banned command alongside three sound ones loses all four, and the log names
  only the command that was judged. The hook blocks exactly the call it
  refused.
- **The reason is best-effort.** The agent's harness tells it that the call
  was denied; the *why* is typed at the session's prompt afterwards, which
  only works while the session is still sitting there. A denied call hands
  control straight back to the model, so a session is often working again
  before the text lands. Roost checks whether the line submitted and takes it
  back when it did not, rather than leaving it in the composer looking like
  something you typed.
- **It answers only questions it can see** — from the sensor's record, not
  from the screen.

## Handoffs that can be ordered

Two agents working one problem hand it back and forth, and after enough
rounds nobody can tell which handoff is the last one or whose turn it is.

The usual arrangement causes that rather than suffering from it: one
`HANDOFF.md`, rewritten each time. A file edited in place has no version —
the number in its title is a separate act from changing the content, and
that act is the one people skip. Real examples, all found in one afternoon:
a file titled `v15` containing v16, one titled `Handoff v1` mentioning v8,
and one rewritten fourteen times whose round number survives only in commit
messages nobody reads while working.

`src/roost-handoff` writes them append-only instead. Each is a new file, never
edited, and its name carries everything needed to order it and route it:

```
handoffs/0007-20260920T1146Z-codex-to-claude.md
         ^^^^ ^^^^^^^^^^^^^^ ^^^^^    ^^^^^^
         seq  when (UTC)     from     to
```

```sh
ROOST_NAME=codex src/roost-handoff new --to claude   # writes it, prints the path
src/roost-handoff latest                             # the newest, and whose turn
src/roost-handoff list                               # all of them, newest first
src/roost-handoff --test                             # the rules, against their cases
```

Which is the last one is the highest number; whose turn it is, is that one's
`to`. Neither question needs a file opened. The number is allocated with
`O_EXCL`, so two sessions handing off in the same second cannot take the
same one — the loser takes the next. A file in the directory that is not
named this way is reported rather than ignored, since a handoff nobody can
order is the problem this replaces.

The directory is found by walking up from wherever the session is, so one
deep in a worktree writes to the same sequence as one at the repository
root; the search stops at the repository, so it cannot wander into another
project's handoffs.

## Why this, and not the agent's own remote control

Claude Code mints a `claude.ai/code` link with `/rc`, and codex has its app.
Both drive **one session from anywhere**, through the vendor's bridge, with
nothing for you to run — and on a train, with no tailnet, that is the right
tool. Use them; roost shows their links on the cards and does not interfere.

roost answers the other question: **what are all of these sessions doing on
my machine, and what have they touched?**

| | roost | the agents' own remote controls |
|---|---|---|
| **what you see** | the real terminal: the agent's full-screen interface, its colours, its permission prompts — because a pty is relayed, not re-rendered | the conversation, rendered by the vendor |
| **how many at once** | every session on the machine as cards, Claude Code and codex side by side, with what each is doing right now | the session whose link you opened |
| **paths in the output** | clickable, in the terminal *and* in the transcript: they open the file itself | text |
| **the rest of the machine** | a file tree beside the document, with the session and the git state of each file — and a bare name off a terminal line resolved to the file it means | not what they are for |
| **the transcript** | read from the agent's own log on disk, so nothing is lost to scrollback or to a dropped connection | the vendor's copy of the conversation |
| **between agents** | one can hand its answer to another, and you can watch it arrive | — |
| **where the bytes go** | your tailnet, between your own devices; nothing is exposed to the internet | the vendor's bridge |
| **what it costs to run** | one Python file, one socket, `tailscale serve` | nothing |

Where theirs win, plainly: they work from any network without a VPN, there is
nothing to install, patch or secure, and they can notify you when a session
wants something. roost is a writable terminal that you are responsible for —
read [`SECURITY.md`](../SECURITY.md) before you put it anywhere.
