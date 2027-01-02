# Using roost

The dashboard, a session's page, and the file viewer.

## Where you open it

It is a web page. Any current browser will do — there is no app, no extension
and no client to install; the device only has to be on the tailnet.

| device | how |
|---|---|
| **phone** | Tailscale app connected, then `https://<machine>.<tailnet>.ts.net:8444/`. Use **Add to Home Screen** (iOS Safari: Share → Add to Home Screen; Android Chrome: ⋮ → Add to Home screen) — roost ships a web app manifest and icons, so it installs as a standalone app with no browser chrome, which is what makes it usable one-handed. |
| **tablet / another laptop** | the same URL, same tailnet |
| **the workstation itself** | the same URL again — roost has no local port to open. It listens on a private Unix socket that only `tailscale serve` (and your own account) can reach. |
| **anything off the tailnet** | nothing. `serve` is tailnet-only, and there is no `funnel`. |

Three controls sit in the top bar, and nothing else: the **roost mark**,
which brings the list back up to date without leaving the page; **+**, which
opens a tree of the repositories under your root and starts a session in the
one you pick, as Claude Code or as codex — or creates a new repository in any
folder of it, optionally starting from a CLAUDE.md template
(`claude_md_template` in the config). With `repo_sources` set, a second
tab, **clone from GitHub**, lists those repositories not yet on this
machine; choosing one clones it into the root first. Public repositories
are marked `public` in both tabs, so you know before you work in one that
it is out in the world. And the **files** icon, which opens
the file viewer in a tab of its own.

The interface is built for a thumb first: cards are tap targets, a card is
held rather than grabbed to reorder it, the terminal scrolls with inertia and
a rubber-band at the ends, and the transcript reflows to a reading column. It
is the same page on a 27-inch monitor.

## It is not the only way in

roost does not own a session. It attaches to one, the same way you would, so
everything else you already use keeps working at the same time.

| alongside | how it coexists |
|---|---|
| **a terminal on the machine** | `dtach -a ~/.dtach/<name>` attaches to the very session the browser tab is showing. Both clients stay attached; output appears in both, and input from either reaches the same pty. |
| **Claude Code's own remote control** | `/rc` mints a `claude.ai/code` link and the card shows it. Drive the session from the Claude app or the web while watching it here. |
| **codex's app / remote control** | a codex session driven from its own remote control is still a dtach session writing a rollout file, so its terminal and its transcript are both here. |
| **ssh, a second roost, a colleague** | any number of readers. The history tab reads the agent's log file; it never types, so having it open cannot disturb a run whoever is driving. |

The one thing to expect is the obvious one: **two inputs into one pty
interleave.** Typing in the browser while typing in an attached terminal
produces exactly what you would get from two hands on one keyboard. Reading
is free; driving is best done from one place at a time.

## The dashboard

Each row is a card, a **Start** button and a **Stop** button. Stop asks
once ("stop?") and then ends the session; it is greyed out while the
session is down.

| session state | Start does |
|---|---|
| not running | starts it from its definition |
| running, remote control off (Claude) | types `/rc <name><suffix>` |
| running | nudges it; the card's snippet says whether anything moved |

Press it again when nothing has moved and it arms: the button turns red and
reads **restart?**, and a second press within a few seconds acts. For a Claude
session that means exiting claude and bringing it back with
`--resume <sessionId>`, so the conversation and its remote-control bridge
survive and your pinned claude.ai link keeps working — the one-tap fix for a
session left stale by `claude update`, or one wedged on a prompt. The
confirmation step is there because a mistap would lose work in flight.

A card's colour is the one thing the caption cannot say at a glance across
fifteen cards:

| colour | the session is |
|---|---|
| green | working |
| blue | idle — finished, waiting for the next instruction |
| purple | stopped **on a question**: a prompt, a permission, a trust dialog |
| grey | down |

For Claude all three come from its own status record (`busy`, `idle`,
`waiting`), which roost already reads — the colours cost nothing beyond a
field that was in the payload anyway.

Codex keeps no such record, and records no event when it asks something: a
session that has stopped to ask looks exactly like one that has finished,
because the transcript stops growing either way. Green and blue come from
that silence (40 seconds, or no transcript at all). **Purple comes from the
screen** — but only while a tab is open on that session. The page watches
its own terminal, and when the screen settles on something that reads as a
question it tells the dashboard, which colours the card and puts the
question on it. Nothing polls: xterm reports when the screen changed, that
is debounced, and only the last dozen rows of the viewport are read.

This deliberately does not read codex's own files. It has them — a state
database, a log with every internal event — and they would answer the
question directly, but they are private, undocumented and version-specific.
The screen is the interface codex actually promises. The server's terminal
relay carries the same bytes and could be tapped instead, with exactly the
same coverage, since both need a tab open; it is read from the page because
a bug in a reader must not be able to break the terminal it is reading.

Status is read-only. For Claude it comes from Claude Code's own
`~/.claude/sessions/<pid>.json` — the same data `/status` shows: idle/busy,
model, and whether a remote-control bridge exists. The snippet under each card
is the session's last answer, read from its transcript. Nothing is ever typed
into a session except by your explicit tap, so watching costs no tokens.

### Updates and restarts: the cog

An update of Claude Code or codex replaces the program on disk; a session
already running keeps the version it started with until it is restarted.
The **cog** at the right of the header shows, for each agent, the version
installed, how many sessions are running and which are on something older,
with **restart the N on an older version** and **restart all**. Both ask
first (a second tap confirms), run one session after another, and list for
every session what was done or why it was left:

- only an **idle** session is restarted — one that is working, or waiting on
  a question, is skipped;
- a Claude card comes back on the conversation it was in: one defined as
  `claude --continue` is pinned to its conversation first, since
  `--continue` takes whichever is newest for the folder;
- a card found sitting in *another* card's conversation is left for you;
- a codex terminal is pinned to the thread it is on (`codex resume <id>`),
  since a bare `codex` begins a new conversation. A codex session's version
  is not recorded per process, so "older" there means started before the
  installed program was last changed.

**check again** re-reads the installed versions. The cog does not install
updates; run `claude update` (or codex's own updater) first.

### Other agent programs: harnesses

Claude Code and codex are always offered. The cog's **Harnesses** section
switches on others, each marked **beta**: Grok Build, Gemini CLI, Pi,
Copilot CLI, OpenCode and OpenCode 2. One that is switched on *and*
installed appears in the **+** picker and in a card's **fork**; a session
of it is a card like any other, with its terminal and the message box.

How much of roost works for each differs, and the section says so beside
it:

| harness | its conversation in the web view | working / idle on its card |
|---|---|---|
| Grok Build, OpenCode, Pi | yes | yes |
| Gemini CLI | yes | once its hooks are added: `bash scripts/gemini-hooks.sh` shows what would change, `install` adds them, `remove` takes them out |
| Copilot CLI, OpenCode 2 | not yet — use the terminal tab | not yet: the card is grey-blue, "running, state not known" |

roost starts each program as you have set it up and never holds a key or
a login. A program with nothing set up may pick an API key from the
environment, which is billed per token; the note beside each harness says
what is known.

A harness started with options of its own — `codex --oss`, say — can be a
separate choice. Add it to `harnesses` in `config.json`:

```json
"harnesses": ["grok", {"name": "codex-oss", "harness": "codex", "args": "--oss", "label": "codex (local)"}]
```

It is then offered beside its harness under its label. Options come only
from that file, never from a page.

The header shows which build of roost is running — "build #412" — before the
buttons; it is a link to that commit on GitHub.

### Names

Every session has an `@name` — the one on its card, beside a chip saying
which agent it runs, **Claude Code** or **codex**. `display_suffix` makes the
name per-machine (`roost2`, `work2` on a machine with suffix `2`), so two
machines' pages are distinguishable and `/rc` names do not collide. Folder
names are never suffixed; the card label and the dtach socket both carry it
(the folder `roost` gets `~/.dtach/roost2`).

**Renaming.** Tap a card, then **rename**: type the new name and confirm. The
card keeps its folder, its conversation and its place. A running session has
to be stopped for it — it was started under the old name — so the page says
"it is running" beside the box and the button becomes **stop & rename**: a
second tap stops it, renames it and, for a Claude card, starts it again on
the same conversation. A codex terminal is left stopped, since starting one
with no conversation pinned begins a new one. Type the name without the
machine's suffix: `zeta-cc` shows as `zeta-cc2` on a machine with suffix `2`.

### Reordering

A **⠿ grip** for the mouse; with a finger, **hold a card for a third of a
second** and it lifts (a short buzz says so). Move before that and it was a
scroll, release before that and it was a tap. On release the order is written
to `config.json` as `card_order`, so it survives a reload, a restart and a
reboot, and is the same on every device.

`card_order` covers **both** kinds of card. Pinning (the ★) moves a card to
the front of the saved order and keeps the pinned ones together; within each
group dragging decides, and unpinning leaves a card where it now sits. Pointer events are used rather than
HTML5 drag-and-drop, which is unusable on touch. If the page's list has gone
stale — a fork added from another machine — the server refuses the reorder
rather than dropping or duplicating a card, and the page resyncs.

## A session page

`/t?name=<session>` — two tabs over the same session, **web** (the default)
and **terminal** (`?tab=term` opens on it).

### Web

The real transcript, read from the agent's own log — `~/.claude/projects/…`
for Claude, `~/.codex/sessions/…` for codex. There is no scrollback limit to
run past and nothing is scraped. The first screenful comes first and the rest
after, so it opens quickly over a slow link; pull past the top and hold to
reload.

- **The conversation, in one column.** Answers and tables are centred in it,
  your messages at its right edge. The three widths of the file viewer —
  reader, wider, full — are at the right of the bar (not on a phone, where
  they are all the same), and the choice is shared with the viewer.
- **One conversation, however codex files it.** codex starts a new thread,
  in a new file, for a `/btw` side chat and whenever a safety check stops a
  turn and it is retried reworded. The page shows the conversation through
  those forks, as the terminal does, with a line where codex changed thread;
  a side chat is not followed. (With **tool calls** ticked a forked thread
  still shows only its own records.)
- **A codex split screen is two pages.** With a side chat open, the session's
  page is the main thread and `…-side` beside its name opens the side chat's
  (`-side2` for a second), each with a link to the other. Both are the one
  terminal, so a message goes only to the thread whose panel has the
  keyboard: the line above the box says when it is on the other panel, and
  **ctrl-/** in the terminal moves it. The side's page needs the terminal
  tab to have been open once, to have seen which panel that is.
- **Swipe to the next session**, on a phone: a quick sweep from right to
  left across the conversation opens the next row of the dashboard, from
  left to right the row before,
  on whichever of that row's sessions was last used. A wide table or code
  block still scrolls sideways under a finger; the sweep is everywhere else.
  The conversation moves with the finger and the next one comes in beside
  it; let go early and it slides back. The five sessions you last looked
  at, each for an hour, are kept ready behind the one on screen, so a swipe
  to one of them shows its conversation at once; any other comes in as an
  empty page that fills in. The dashboard's cog has the switch (**keep
  recent sessions ready for a swipe**, per browser) if a phone is short of
  memory or on a metered link.
- **Tool calls and their output start shut**, showing their first line and
  size. The cog holds **detailed** (headers and borders), **tool calls** (show
  the noise) and **render as .md**; with detailed on, `expand all`,
  `essential` and `collapse all` cover the rest.
- **A message box** at the bottom, on a phone and a desktop alike. Pictures
  can be attached or pasted. What you send shows at once on the right,
  marked *sending*, then *queued* until the agent's own log records it; one
  the agent never took says so and can be tapped away. On a desktop Enter
  sends and Shift+Enter is a new line; on a phone Enter is a new line.
- **Keep going.** With the box empty its button says so, and sends "Keep
  going" — one tap for the commonest reply to an agent that has stopped.
  Enter in an empty box sends nothing. While the session is working, or
  waiting on a question, the button is a plain **Send**, greyed until
  something is typed.
- **What the session is doing** sits above the box: working, idle, or waiting.
  When codex is waiting to run a command, the command and its three answers
  (yes, always, no) are there to tap — the same keys the terminal would send.

Markdown is rendered server-side: headings, lists, tables, code with syntax
colouring, and maths through KaTeX — both libraries served from `vendor/`, not
a CDN, so it works on a tailnet with no route out. Paths and URLs are links
here too, and a GitHub link is offered beside a path that is in a pushed repo.
A picture the text embeds — `![alt](plot.png)`, or an `<img>` tag as a README
uses — is shown in place, an animated GIF playing, when it is an image file on
this machine; in a markdown file opened in the viewer too. A picture from
another site is never fetched: it stays a link.

### Terminal

The live pty, through ttyd. It connects only when this tab is opened. It
scrolls with a finger (inertial, with a rubber-band at the ends), with a
wheel, and with a thumb in a program that owns the screen.

- **Paths are links.** Absolute, `~`-relative, relative to the session's own
  folder, and bare filenames — resolved against that folder, then the folders
  below it. They open in the file viewer, in a window of their own. Only
  paths under roots the viewer will actually serve are underlined.
- **Copying** goes through **ctrl-shift-C**, because xterm paints the screen
  with WebGL rather than emitting markup: there is no DOM text for the
  browser's own Copy to take. In a Claude session, select with
  **shift**-drag — Claude Code turns on mouse reporting, so a plain drag
  belongs to the program.
- **Pasting a picture** uploads it and types its path into the session,
  without pressing Enter, so you can say what to do with it. Images land in
  `~/.roost/pasted`, which the viewer can open.
- **Reconnecting is automatic.** The terminal's websocket is relayed through
  roost, so restarting the server drops it; ttyd's own retry gives up and waits
  for a keypress, so the page watches the server and reloads the frame when it
  returns. dtach still holds the session, and the server's replay buffer
  redraws the same screen.
- **One reader at a time.** Opening the terminal on a second device pauses it
  on the first, which says so and can take it back.

## Files

The viewer renders markdown, JSON, CSV, source, images, PDFs and HTML (in a
sandboxed frame, so a generated report renders as itself and can do nothing
else).

- A **file tree** on the left, resizable, with a location picker listing every
  session's folder plus `src_dir`, `/tmp`, `~/.roost/pasted` and `$HOME`. The
  innermost root wins, so a file inside a session's folder is read against
  that session.
- **Sort by time or by name.** A folder's timestamp is the newest thing
  anywhere inside it, which is what makes "newest first" useful.
- **Three widths** — a reading column, a wider one, the whole window — and a
  reading typeface rather than the interface's.
- **Hover a row** for its path, age, size, session, git root, branch, worktree
  and whether it is untracked, ignored, committed or pushed.
- **⇄ find** puts the tree back around the document you are reading.
- **Notes for a session.** Select a passage and choose **Ask**, **Explain**,
  **Expand**, **Fix** or **Mark** (incorrect, needs fixing), as in a
  session's web tab; add a line if you want. The notes collect beside the
  document — on a phone, in a sheet over its foot — and stay with the file on
  that device until sent. **Send** delivers them as one message, naming the
  file and quoting each passage, to the session in the "send to" list:
  offered first is the session that last wrote the file, or else one working
  in its folder, and any other running session can be picked. It arrives
  exactly as if typed in that session's message box, and shows there as your
  message. A session with no agent running, or stopped on a question, refuses
  it and the notes are kept.

What may be served is decided in one place, and that is the security-relevant
part: see [`SECURITY.md`](../SECURITY.md).

## Colouring a table cell

Markdown has no syntax for it, and letting a document write raw
`<td style=…>` would undo the reason file content is safe to render at all.
So a cell may open with a colour in braces, which is stripped from the text:

```
| Check  | Status            | Note        |
|--------|-------------------|-------------|
| parser | {green} pass      | 6387 tests  |
| linker | {red} fail        | two cases   |
| docs   | {amber} partial   | in review   |
| perf   | {#1f6feb} 12ms    | measured    |
```

Named colours — `red`, `green`, `amber`/`yellow`, `orange`, `blue`,
`purple`, `grey`, `none` — are translucent tints, so they sit on the theme
and leave the text legible. A plain `#rgb` or `#rrggbb` is taken as given.

Anything else in braces is left exactly as written: `{notacolour}` and `{x}`
are text, not markup. Only a name from that list or a valid hex triple ever
reaches the style attribute, so a document cannot smuggle CSS through it.

## Sessions talking to each other

`ccmsg` and the **Forward / Auto-fw / Reply** controls move a session's last
answer into another session through a named slot. The point of the slot is
that neither agent needs to know the other exists: you dump an answer into
"for @app2" and it arrives there with a note saying where it came from. A reply
routes back to whoever asked, once — unless you make the route sticky, and
then the chip turns purple to say so.

## Forking a session

When one folder's work outgrows a single session — a paper campaign inside a
project that also has its own evolution to track — give the subtree its own
card, session and remote-control name:

```sh
scripts/fork-session.sh <path-under-src_dir> [name]
scripts/fork-session.sh work/platform/docs notes   # -> card "notes2"
```

It adds the config entry, reloads the dashboard, starts the session and prints
its `/rc` name and URL. The path must already exist — forking splits work that
is on disk; clone-on-Start handles the other case. **Nothing else to update:**
`scripts/restart.sh` reads the same `config.json`, so the fork is covered by reboot
recovery immediately.

Two things it leaves to you: it will not answer a trust prompt (the option
order is not stable), and a brand-new session has no transcript, so it shows
no model until it has answered something once.

## Watching a tmux pane: `/logs`

A leftover from when sessions ran under tmux, and still useful for the one
pane that does: the dashboard's own. `/logs` lists tmux sessions, polls
`capture-pane` every 2s, translates ANSI colour to spans, and has an input box
that sends whole lines. Agent sessions do not appear there any more — they are
under dtach, and their card's terminal tab is the real thing.
