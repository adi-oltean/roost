# Requirements

What roost must keep doing, each with the test that would fail if it
stopped. A change is not done until `bash tests/all.sh` passes and
`bash scripts/deploy.sh` (which ends with `tests/live_check.py`) passes.

A requirement with no test is marked **GAP**. Closing a gap, or fixing a
regression, means a test that fails against the code before the fix, and
saying so in the commit.

## Why this list exists

Every regression of October 2026 came the same way: the test that existed
checked something *near* the requirement, not the requirement, and passed
while the thing a person uses was broken.

- **A program unlike the real one.** The probe set its screen and mouse
  modes and printed a little, so its replay always still held them; codex
  sets them once and then redraws for hours, and a later viewer never heard
  them. Scroll-back in codex did nothing while every touch test passed.
- **A proxy instead of the property.** The replay was tested at the socket
  ("the bytes arrive") but nothing asked whether a viewer can scroll back
  through them. Scroll tests checked "the tab did not change", never "the
  view moved".
- **A fixture unlike the machine.** Harness configs had no display suffix
  and no replay, which the live config has; uploads were refused on the live
  machine for a week while the test passed. A Claude card under tmux, or a
  codex that draws only with cursor moves, existed live and in no fixture.
- **The route answered by the test itself.** The browser tests fulfil
  `/api/paste` themselves, so a server that refused every upload passed.
- **A fix for one path, the other path left.** tmux was removed from the
  cards by hand; two code paths still created it.
- **No check after deploy.** Nothing looked at the real sessions once the
  code was live.

So: test the property a person sees, in a fixture configured like the live
machine, through the real route; and check the live machine after deploy.

## Terminal

| requirement | test |
|---|---|
| A phone's thumb scrolls a program that owns the screen (Claude Code fullscreen) | `tests/touch_wheel.sh` (full, late) |
| A desktop wheel and a phone thumb scroll back through a line-output program's history, on a second device too | `tests/touch_wheel.sh scroll` |
| A thumb-down at the top of scrollback stays on the terminal tab | `tests/touch_wheel.sh normal` |
| A wheel never reaches a program as text or as an Esc: the terminal is told only the modes the program was seen to set | `tests/modes_unit.py`, `touch_wheel.sh codexkeys` |
| A codex nobody saw start (its modes unknown, its mouse possibly off) still scrolls back: wheel and thumb become Page Up / Page Down, and nothing else | `tests/touch_wheel.sh codexkeys` |
| ...and so does one in the normal buffer with stale lines above it in xterm (alpha): those lines are not codex's history, and the wheel goes to codex, not to them | `tests/touch_wheel.sh codexinline` (fails on a7267b3: no Page Up at all) |
| A codex's history can be scrolled back by whoever opens its terminal later, desktop wheel and phone thumb, the wheel reported under the pointer | `tests/touch_wheel.sh codex`, `modes_unit.py`; on the live machine `tmp/ro/livewheel.sh` |
| Selected text in a Claude Code terminal can be copied | **GAP** |
| Typing reaches the program once, keyboard composition included | `tests/touch_wheel.sh switch`, `ime` |
| The terminal survives a server restart with its screen | `tests/replay_e2e.py`, `replay_persist.py` |
| One reader at a time; the other device says paused | `tests/browser.js` |

## Sessions

| requirement | test |
|---|---|
| No agent runs under tmux; a Claude card starts from a dtach definition | `tests/test.sh` (new card), `tests/live_check.py` |
| A tap on a card shows its actions -- open, start, stop, fork, rename, end -- and opens nothing; stop and end ask first; no start/stop buttons beside the cards | `tests/browser.js` (fails on dd46827) |
| A card can be renamed: a fork is named by rule (a Claude Code session beside codex's `zeta-cx` came out `zeta-cxcc`), and the rule cannot know the name meant. Asked in place of the card's buttons; the same folder, conversation and place on the dashboard; its definition, the name it exports, its saved terminal output, held forwards and drafts move with it. Only a stopped session -- a running one carries its old name in its environment. A refusal is said beside the box (said only in the line at the top of the page, "typed the name, pressed Enter, nothing happened"); for a running session the button becomes "stop & rename", and a second tap stops it, renames it and starts a Claude card again -- nothing is stopped for a name that cannot be had, and a codex terminal is left stopped. A name in use, or one that is not letters, digits, `-` and `_`, is refused | `tests/test.sh` (the route), `tests/rename_unit.py` (a machine with a display suffix), `tests/browser.js` (the menu) |
| Sessions in one folder share a row: one card shown, the rest as pills beside it in their state's colour; a pill or (phone) a swipe flips to one, remembered on the device | `tests/browser.js` (desktop and phone) |
| A pill dragged sideways (mouse at once, finger after a hold) reorders its row's sessions, and the order is kept | `tests/browser.js` (desktop and phone; fails on e53ce4e) |
| The card's grip (or a held finger) drags it sideways past the pills to reorder its row, and up or down to move the whole row; the first movement decides | `tests/browser.js` (desktop and phone; sideways fails on 58adfee; up/down with a second row made for it, so it cannot pass with nothing to move) |
| Fork starts another session (Claude Code or codex) in the card's folder, on its row; End stops a session and takes its card off, keeping its definition in ~/.roost/ended | `tests/browser.js` (real routes) |
| Many open dashboards asking at once (after a restart) cost one status build, not one each; any action drops the shared copy | `tests/status_unit.py` (fails on d524672); measured: 8 at a cold copy of the live config, 22.6s -> 7.9s (`tmp/ro/coldburst2.sh`) |
| The codex transcript listing reads each file's header once and is shared for 2s; a goal is read from the end of its transcript, not through a parse of the whole file. Under tab-like load on a copy of the live data: goal 7s -> 0.17s mean, status 19s -> 0.6s (`tmp/ro/profile_server.sh`) | `tests/codexscan_unit.py` (fails on a2b356e: 105 opens for 5) |
| Answer buttons (Yes, Always, No) say "sending…" at once and hold until the server replies; every button shows its press; a refusal banner clears itself; a goal tap's outcome shows beside the button, for a few seconds | `tests/browser.js`, `tests/hist_live.sh` (fail on a2b356e) |
| A first message to a codex started a minute earlier reaches it. Seen lost once (codex 0.163, a new folder, 80s after start, sent from the web tab with no terminal tab open): never in the composer, no transcript. Not a trust or update menu (neither shown), not a long-paste problem (a 2000-char message submits to a throwaway 0.163), not the socket. The session took /status afterwards. Cause unknown: watch with the terminal tab open if it recurs | **GAP** |
| Where a transcript is, is looked for once and remembered (confirmed with one look that it is still there; one not yet there is looked for again after 3 s). The search read every project folder, per session record, per request: with every open page reconnecting after a restart, four in ten of the stuck requests were in it | `tests/claudecwd_unit.py` |
| The parsed conversation is kept across a restart (`~/.roost/conv`, private, appended to as the transcript grows): a start reads the copy and parses only what was appended since. It was in memory only, so each restart had every open page ask for its conversation at once -- 880 MB of transcripts parsed again on one core, the dashboard 23 s and the forward list 35 s in that minute (the health file's first numbers). The copy is dropped when the transcript is another file or the code that reads transcripts has changed | `tests/convcache_unit.py` |
| A request does not make thousands of small system calls. Each one hands the interpreter away and has to take it back, and beside one busy thread each take waited its turn: listing the sessions a message can go to read all of `/proc` once per session -- 17,000 reads, a fifth of a second alone, over ninety seconds beside a thread that was computing (`tmp/ro/convoy.sh`). It reads `/proc` once; and the interpreter's switch interval is 0.5 ms, not 5. That, not parsing, was the minute after a restart: three restarts side by side showed the kept conversations made no difference to it | `tests/ccmsg_unit.py`, `tests/security_e2e.py`, `tests/mutants.py` (who a message may reach is unchanged); the timing is measured, not tested: **GAP** |
| Requests answer promptly in the first minute after a restart, and the polls a session page makes take milliseconds | measured at each deploy from `~/.roost/health.jsonl` (requests over 1 s, the slowest routes, their CPU against their time); no test: **GAP** |
| On a desktop a card's actions sit at the right of its first line, over it: a click does not make the card taller or move the ones below. On a phone they are a row of their own | `tests/browser.js` |
| A forward from the web view says where it went, or why it could not go, on a phone over a bad link too. `tests/browser.js`'s two toast checks fail on `browser.sh phone airplane` (033f980 and after; the requests themselves are made): the toast is gone or not yet up when read 800ms later. Not in `all.sh`, which runs phone at lan and high | **GAP** |
| An open session page reloads onto a new build by itself -- every few seconds, and at once when the tab is looked at again, even with its timers frozen in the background | `tests/browser.js` (the second fails on 1655c51) |
| What a session is doing and (codex) its goal share one line above the box: the state at the left, "goal ... change" at the right, on desktop and at a phone's width; with no goal, just "set goal" | `tests/hist_live.sh` (fails on 3d608d9); `tests/shots.sh` say-empty, say-phone-empty |
| A goal's status shows ahead of the objective, whole, however long the objective (beta's and alpha's paused goals showed nothing) | `tests/hist_live.sh` (desktop and phone; fails on b3f38c9) |
| The status is a button: "active ⏸" sends /goal pause, "paused ▶" (or stalled, budget-limited) sends /goal resume; complete is a plain tag | `tests/hist_live.sh` (fails on 7f2bb56) |
| From the tap until codex records the change the button says "pausing…" / "resuming…" (pulsing, not pressable); after 30s with no change it shows the state again and says the command was not taken | `tests/hist_live.sh` (fails on a2b356e: it sat on the old state) |
| A codex session's web view shows its goal above the box, with a button that starts "/goal " in it; a goal change is drawn in the conversation; a slash command sent from the box says it went (it leaves no bubble) | `tests/hist_live.sh` (codex; fails on 15196fa) |
| A codex quiet in the middle of a turn -- compacting, a long model call -- reads working, on its card and in its web view, not idle; only a finished (or aborted, or half-hour-dead) turn reads idle | `tests/compact_unit.py` (fails on 514225c) |
| The dashboard keeps itself up to date: left open, a change shows within 15 seconds, and at once on coming back to the page; never mid "stop?"/"restart?" or with the picker open | `tests/browser.js` (fails on 8ad0b07: never refreshes) |
| Every running session's page has a web view, of its own conversation | `tests/sid_unit.py`, `transcript_unit.py`, `live_check.py` |
| Notes: selecting text in the web view offers Ask, Explain, Expand, Fix and Mark (incorrect, needs fixing); every action opens a note box with the cursor in it (fails on aa50970: added with no box); Ask needs a note, the rest can go without. Notes collect beside the column (desktop, when the margin has room) or above the box (phone), and go to the agent as one message, each saying what is asked of which passage -- along with whatever is in the box | `tests/browser.js` (desktop and phone) |
| Text selected in the web view stays selected while replies arrive; the view catches up once it is let go | `tests/hist_live.sh` (fails on 15196fa: selection dropped) |
| Hovering a message in the web view shows when it was written and how long ago, e.g. "09:19 AM (3 minutes ago)", Claude and codex | `tests/hist_live.sh` (fails on 15196fa: no title) |
| Numbered lists keep their numbers: items spaced by blank lines are one list (1, 2, 3, not 1, 1, 1), and a list cut by a code block goes on at its own number | `tests/mdlist_unit.py` (fails on 58adfee) |
| A table, formula or second paragraph indented under a list item renders as blocks of that item, not as text run into it; display maths written mid-sentence (`\[ ... \]`) is typeset | `tests/mdlist_unit.py` (fails on 163b4ed); alpha's real conversation: 181 tables and no raw `\[`, as before 163b4ed's regression (`tmp/ro/alpharender.sh`) |
| A message sent twice, the first lost and the second taken at once: the record settles the second, the first says "not received" (tap to dismiss) and keeps saying it; two queued behind a busy agent still pair oldest first | `tests/browser.js` (fails on 13caeea: the one that arrived stayed "queued") |
| codex's questions to the person (request_user_input) show in the web view, each with its options as buttons; a tap puts the question and the choice in the box (several questions answer in one message) | `tests/hist_live.sh` (fails on 1166e71: a hidden tool call) |
| A web view opened before its session has a transcript (a codex makes its file on the first message) shows it once it appears, without a reload, and its queued messages settle | `tests/hist_live.sh` (fails on 19e1678: "no transcript" for good) |
| Every running session's web view loads (200), whatever its messages say: "~r/2" in an answer is text, not user r's home | `tests/tilde_unit.py` (fails on e0ad76f: RuntimeError), `live_check.py` (web view loads) |
| Start, stop, restart keep the conversation | `tests/test.sh` (stop), `browser.js` |
| A browser-made session does not inherit child-session markers | `tests/attach_env.sh` |
| A bad-form command (a one-off that belongs in a tmp/ro script) is refused with the note, every time -- it never becomes a question for you; only destructive commands ask | `tests/guard_unit.py`, `src/roost-guard --test` |
| Every shell command is a script under tmp/ro, tmp/ra or tmp/rw; `git` and `gh` the only plain commands; any other one-off refused, `python -c` in any spelling included | `src/roost-guard --test` (43 cases) |
| The web view's text size can be raised and lowered behind the cog, is remembered per device, and starts a step up on a phone | `tests/browser.js` |
| The time sessions spend waiting on you is measured, with what they waited on, and shown on each session's own card | `tests/waited_unit.py`, `tests/say_e2e.py`, `tests/browser.js` |
| A new Claude card (from the picker or a fork) starts on a conversation id of its own (`--resume <id> \|\| --session-id <id>`), not `--continue` -- which on 2026-10-09 put a new card inside another card's live conversation. Cards made before this keep their definitions | `tests/test.sh` (new card), `tests/transcript_unit.py` (fail on 5386584) |
| A Claude card's web view shows its own Claude conversation or nothing -- never a codex rollout found by folder (epsiloncc2, a Claude fork of a codex session, showed the codex conversation), and a pinned card never another card's in the same folder | `tests/transcript_unit.py` (fails on 5386584) |
| A session's web view follows the conversation running now: a session that logged its end, or events from before its current process started, do not name it. After a reboot delta's codex started anew while its page kept showing the October conversation, and messages sent there sat "queued" | `tests/sid_unit.py` (fails on 5fd612d) |
| The new-session picker has two tabs: "on this machine" (the folder tree, and a new repository) and, with `repo_sources` set, "clone from GitHub" -- the repositories of those orgs and users (listed through gh) not already on disk, known by origin whatever the folder is called. Public ones are marked `public`, in both tabs. Choosing one clones it into src_dir and makes its card; only a listed repository can be cloned, and every card check is made before cloning | `tests/test.sh`, `tests/browser.js` (fail on 033f980), `tests/live_check.py` (the live listing) |
| After a reboot, `scripts/restart.sh` brings back what was running before it -- codex terminals included -- and nothing that was stopped; its hints name dtach, not tmux; its test never touches the live tailnet mapping | `tests/restart_test.sh`, `running_unit.py` |

## Web view and message box

| requirement | test |
|---|---|
| An open web view shows a new reply without a reload, Claude and codex alike | `tests/hist_live.sh` |
| A message from the box, recorded by Claude Code as a paste (`<pasted_content>`), settles and shows as the text sent | `tests/turns_unit.py` |
| A sent message shows at once, short ones included, and settles against the transcript | `tests/browser.js`, `queued_unit.py`, `turns_unit.py` |
| It reaches the agent as one paste and one Enter; never a plain shell | `tests/say_e2e.py`, `codex_submit_e2e.py` |
| An upload shows its progress, a percentage and a bar | `tests/browser.js` (phone, slow link) |
| An attached file is readable by the agent without asking: stored in the session's own folder (`.roost-pasted/`, ignored by git, never through a symlink) | `tests/say_e2e.py` |
| Any file can be attached, on a machine with a display suffix -- by the paperclip, a paste or a drop, on either tab -- up to 256 MB (a paper's PDF), and a refusal says why in words | `tests/say_e2e.py` (31 MB PDF, stored whole), `browser.js` |
| "Forward to…" in the web view puts the session's last answer in the chosen session's web message box, ready to send, and says it did -- or says why not. Nothing is typed into the target's terminal (never both), and two open pages do not both fill | `tests/browser.js` (both pages), `tests/say_e2e.py` (the server: no bytes typed, taken once; fails on d012736) |
| A forward that does type into a terminal (a sticky route, a held chip) arrives as one bracketed paste and its Enter submits it | `tests/say_e2e.py` (fails on d012736: bare keystrokes) |
| Codex's approval question shows with its answers | `tests/say_e2e.py`, `ask_unit.py`, `browser.js` |
| Answers, messages and tables share one centred column at every width | `tests/browser.js` |
| The empty box is one line, and the attach, clipboard and Send buttons are exactly its height, edge for edge, whichever tab opened, on desktop and phone and at 150% text; typed into, the box grows and the buttons keep their height at its bottom | `tests/browser.js` (fails on df93aa7: 60px box beside 36px buttons); `tests/shots.sh` say-empty, say-phone-empty |
| No status line under the box: "sent ..." notes are not shown at all; a refusal or an upload's progress shows as a banner under the header; nothing moves the box | `tests/browser.js` (desktop and phone; fails on dcf3af1: the box rose 18.5px for each note) |
| Up in an empty box brings back what was sent from it (down comes forward, past the newest empties it); never over a draft; an edited recall is a new message | `tests/browser.js` (fails on df93aa7) |
| Fast on a slow phone link | `tests/web_perf.sh`, `browser.sh phone high` |

## Files

| requirement | test |
|---|---|
| PDFs open in Chrome; everything else raw stays sandboxed | `tests/test.sh` |
| The viewer refuses credentials and stays under its roots | `tests/test.sh`, `SECURITY.md` |
| Notes on a file: selecting text in the file viewer offers the same Ask, Explain, Expand, Fix and Mark as the web view; the notes collect in a column beside the document (desktop) or a sheet over its foot (phone), kept per file, and go as one message naming the file to a session you choose -- through the message box's own route, so a session with no agent in front or stopped on a question refuses and the notes stay | `tests/browser.js` (desktop and phone; fails on c704dd0: no notes in the viewer), `tests/say_e2e.py` |
| The session offered first is the one that last wrote the file, from roost-watch's own log of finished writes (paths only; no conversation is read), believed only from the folder that session runs in; failing that, one whose folder holds it, and every session sharing that folder is among the choices. Only sessions with an agent running | `tests/docsess_unit.py`, `src/roost-watch --test`, `tests/say_e2e.py` (the three fail on c704dd0) |

## Messages between sessions

| requirement | test |
|---|---|
| A session picked by its name -- "Forward to…", a note's "send to" -- is reached, whatever another session is called on the side: a session's own name outranks another's alias. A forward to `alphacc2` was refused as "ambiguous: claude:alphacc2, claude:omega2". Two sessions sharing the name itself, or an alias, are still refused | `tests/resolve_unit.py` (fails on the commit before, with that refusal) |
| A session's alias is the name in the record of its own process, not of the first live record whose folder matches: an agent that changes directory into another card's folder lent that card its name | `tests/resolve_unit.py` |
| Two cards never run one conversation. A card defined as `cd <folder> && claude --continue`, with no conversation of its own pinned, continues whatever conversation was last active in that folder -- another card's, if that card's agent had changed directory there. Seen after a restart: two Claude processes on one conversation, the second card with the first one's name and no web view. Cards made since pin their own (`claude_launch`); the older definitions are not migrated | **GAP** |

## Links in the web view

| requirement | test |
|---|---|
| A file an answer names is a link in a Claude session's web view, as it is in its terminal tab. A bare name is resolved against the conversation's folder, and that is the one its own latest lines were written in -- not a per-PID session record's: one conversation has several of those, and a session resumed in a worktree was read against the folder it began in, so none of its files were linked | `tests/claudecwd_unit.py` (fails on the commit before); on the live machine `tmp/ro/linkreal.sh <session> <name>` |

| A name becomes a link once its file exists, and stops being one when it is gone. Today an entry's rendering is kept for as long as the server runs: an answer shown before its file was written stays unlinked, and a link to a file since moved stays (it opens "no such file") | **GAP** |

## Codex threads that fork

| requirement | test |
|---|---|
| The web view of a codex session shows what its terminal shows when codex has forked the thread. codex 0.172 starts a new thread, with a new id and its own rollout, for a side chat (`/btw`: `thread_source: tui_side_chat`) and each time a turn is stopped by a safety check and retried reworded (`turn_trigger: safety_recourse_follow_up`); the fork's rollout holds only its own records and names its parent (`forked_from_id`, `forked_from_ordinal_exclusive`, `history_base`). The page follows the newest thread under the session's name, so after a fork it shows a few kilobytes -- a prompt nobody typed -- where the terminal shows the whole conversation; seen on a session five forks deep. Now: the parent chain's history up to each fork (cut by time, so a parent that went on is not lent to its fork), a mark where codex changed thread, then the fork's own; a side chat's start and end do not move the page | `tests/fork_unit.py` (8 of its checks fail on 3a1d6bb); on the live machine `tmp/ro/forkreal.sh beta` (5504 entries where the page had 2) |
| A message sent from the box is settled against the whole conversation -- every thread of the chain and the side chats opened from it -- not the newest thread alone: three answered in a `/btw` side chat and a "go" recorded in an earlier fork were all reported as never received | `tests/fork_unit.py` |
| A codex split screen has a page for each thread: `t?name=<session>` is the main thread, `<session>-side` its first side chat, `-side2` the next, each on the session's one terminal and linking to the others. A side chat works beside the main thread -- one ran 58 turns and 860 tool calls -- and none of it was to be seen. A session really named `x-side` keeps its name; a side that does not exist shows no conversation, not the main one | `tests/side_unit.py` (fails on the commit before), `tests/say_e2e.py`; on the live machine `tmp/ro/sidereal.sh <session>` |
| A message is typed into the thread whose page sent it, or not at all. Which panel has the keyboard is read from the status line codex draws under it (`… · Side from main thread · … · ^/ to switch`): the main page refuses while the side has it, the side page unless the side is known to. Three messages sent from the main page were answered in a side chat | `tests/side_unit.py`, `tests/say_e2e.py` |
| The main panel's own status line has not been seen, only the side's: a switch line that does not name the side is taken to be the main panel's. And roost does not move the keyboard itself (ctrl-/): the page says to press it in the terminal | **GAP** |
| With "tool calls" ticked the web view of a forked thread shows the whole conversation too. Today that view re-reads the one file, so a fork shows only its own records | **GAP** |

## The live check itself

| requirement | test |
|---|---|
| `tests/live_check.py` passes on a healthy machine. Two failures after the notes-on-files deploy, neither from it: a Claude card whose definition predates `ROOST_NAME` and has run no hook since it started names no conversation (its page has no web view until it is restarted); and a message sent from the box before a `/clear` is looked for in the conversation that came after it, and reported as never received | **GAP** |

## The agents' shell

| requirement | test |
|---|---|
| A script under `tmp/ro` cannot write: not in the repository, not in `$HOME`, not in `/tmp`, screenshots included (those belong in `tmp/ra`). It runs through `src/roost-ro`, under bubblewrap with every filesystem read-only and a private `TMPDIR`; where the policy has `ro_sandbox` (this repository does) the guard refuses it run any other way, and the allow rule names the launcher. It stops writes to files, not a POST or a push | `src/roost-ro --test` (with its control: the same write lands unprotected), `src/roost-guard --test` (the `ro-sandbox` cases) |
| The same on the rest of the machine: `ro_sandbox` in `~/.roost/guard.json`, and each session's allow rule changed from `bash tmp/ro/*.sh` to the launcher. Not done: other repositories' `tmp/ro` holds scripts that write, as this one's did (test harnesses, redirects), and each would start failing mid-work | **GAP** |

## Security rules

| requirement | test |
|---|---|
| Who may in: exactly one login header, of an allowed account, to an expected host; a refused login is shown escaped | `tests/security_e2e.py`; `tests/mutants.py` takes each rule out and sees it caught |
| What another site can make the browser do: a top-level visit to a page (dashboard, session, file viewer, transcript, logs, terminals) and nothing else -- not a frame, a fetch, a transcript's data, the status, an icon or the terminal; every route that changes something is a POST behind same-origin | `tests/security_e2e.py`, `tests/mutants.py` |
| A card's "open" reaches its session on a phone. On one it answered "cross-site request refused" for every card while a laptop went in: the browser reported the dashboard's own `window.open` as coming from another site, and only a visit to `/` was let through. Why that phone's browser says so has not been seen -- each refusal is now logged (`~/.roost/refused.jsonl`) and says on the page what was asked and what the browser reported | `tests/security_e2e.py` (the visit); the phone itself: **GAP** |
| The file viewer hands over no credential -- by name, by a link to one, by a second name for one -- and nothing outside its roots; finding a file by name cannot climb | `tests/security_e2e.py`, `tests/mutants.py` |
| Looking at a folder runs nothing its `.git/config` names (fsmonitor, a clean filter), with the control that plain git does run them | `tests/security_e2e.py`, `tests/mutants.py` |
| Pages run script by nonce only, a new one each answer; nothing may be framed by another site or sniffed | `tests/security_e2e.py`, `tests/mutants.py` |
| Markup in what an agent wrote or a file contained stays text in every renderer -- markdown, JSON, CSV, terminal colour -- and a value embedded in a page script cannot end it | `tests/render_unit.py` |
| A markdown link goes where it says: an address with `&` in it was escaped twice and led to a parameter called `amp;c`; its copy button copied `&amp;` | `tests/render_unit.py` (fails on the commit before) |
| The hooks, run as an agent runs them: a refusal in the hook's JSON or as exit 2, an allowed command in silence, either agent's payload shape, policy files, the log; the sensor never prints, never fails, never keeps what was written | `tests/hooks_e2e.py` |

| A forward between sessions: a slot holds and sends nothing; a person sends it, once; an answer owes one reply back and no more; the one automatic route never sends an answer to a forward, nor more than once a minute; a forward from the web view goes to the message box, never the terminal | `tests/slots_unit.py`, `tests/say_e2e.py` |
| `auto_decline` only ever says no: never to an allowed or a destructive command, Escape once per question, the reason typed only at a session back at its prompt, and a session that did not move is left alone and reported | `tests/decline_unit.py` |
| A message from one agent to another loses every control character, arrives as one bracketed paste and one Enter, and a forward goes one hop | `tests/ccmsg_unit.py` |

## Kept, though rarely used

`/logs` (any tmux pane; today the only one is the server's own, so it is
where the server's log can be read from a phone), `/codex` (any transcript
by file, including conversations no card points at) and `/terminals`, with
the tmux paths under them. Asked whether to remove them (2026-12): no --
not without knowing they are dead. `tests/security_e2e.py` checks each page
answers and that `/api/type` and `/api/pane` take only a session tmux
reports.

## More agent programs than two

| requirement | test |
|---|---|
| Grok Build and Gemini CLI can be switched on in the dashboard's cog (`docs/harnesses.md`); Claude Code and codex are always on. One that is on and installed is offered in the new-session picker and in fork; a session of it is a terminal card whose definition starts its program, named with its own letters when forked | `tests/harness_unit.py`, `tests/browser.js` |
| A message reaches such a session only when its agent is in front: each program's process, as seen on a throwaway session of it, is what is recognised -- not a shell, not node running something else, not a program whose name merely begins the same | `tests/ccmsg_unit.py`, `tests/security_e2e.py`, `tests/mutants.py` |
| A card of another harness is not told about a codex session that shares its folder: it has no conversation to show, says nothing of working, idle or asking, and a message to it is not held back for the codex session's question. Its card names its harness and is the colour for "running, not known" | `tests/harness_unit.py` |
| A message sent from the page to such a session is not left saying "queued" for good, there being no conversation to settle it against: it says it was typed into the terminal and where the answer is, and can be tapped away. Its web view says the conversation is not shown | `tests/browser.js` (fails on eb8dce6: "queued") |
| A Grok card's web view is its own conversation, read from Grok's files: what was typed and what Grok said, not its rules, reminders or tool calls (those with "tool calls" ticked). The session is the one the card's own process has open, so two Grok cards in a folder each show theirs; a message sent from the page is settled against what Grok recorded as typed | `tests/harness_unit.py` (files shaped as a real session's), `tests/live_check.py` |
| A Grok card says what its session is doing, from Grok's own event log: working inside a turn, idle after one, waiting when a permission is asked and not yet answered -- then the card and the page name the tool, and a message from the page is held back. With no session to read it is "not known", not idle | `tests/harness_unit.py` |
| A Gemini card's web view is its own conversation, read from Gemini's session file: what was typed and what Gemini said, with the time of each, not its opening account of where it is, its notices or its tool calls. A conversation Gemini writes again replaces what was read. The session is the newest of the card's folder | `tests/harness_unit.py` (a file shaped as a real session's) |
| The guard judges the shell commands of Grok and Gemini as it does any agent's: their names for the shell tool are known to it. (Grok runs the hooks in Claude Code's settings; its commands were passed without being read) | `tests/hooks_e2e.py` |
| Where Gemini's hooks run roost's sensor, a Gemini card says what its session is doing -- working in a turn, waiting on its question (the tool named, a message held back), idle after -- and shows the session its hooks named, so two cards in a folder are told apart. `scripts/gemini-hooks.sh` adds the hooks to Gemini's settings only when run with `install`, keeps every other hook and a copy of the file, and takes only roost's out again | `tests/harness_unit.py` (events as the sensor writes them; the script on a settings file with a hook of its owner's) |
| A variant -- a harness started with options of its own, as `codex --oss` -- is defined in the config and offered beside its harness under its label; a session of it starts the harness with those options, is that harness to everything else, and its card carries the label. A page can name a variant and nothing more: options never come from a request. Switching a harness in the cog keeps the variants | `tests/harness_unit.py` |
| Every harness works in the web terminal, on a desktop and on a phone: what is typed in the terminal tab reaches the program and is shown, the program's terminal is the size the page shows, and what it draws fits across. Checked with the real programs -- Claude Code, codex, Grok Build, Gemini CLI, Pi, Copilot CLI, OpenCode, OpenCode 2 -- with nothing sent to a model | `tests/harness_term.sh` (not in `all.sh`: it needs the programs installed) |
| An OpenCode card's web view is its own conversation, read from OpenCode's database: what was typed and what was answered, with the time of each -- and an answer that failed shown as that, with the reason, so a session whose requests all fail does not look silent. Its card says working until the newest answer is finished or has failed, then idle | `tests/harness_unit.py` (a database shaped as a real one) |
| A picture a markdown file or an answer embeds is drawn in place -- `![alt](file)` and the `<img src width alt>` a README uses, an animated GIF playing -- when it is a raster image here, through the file route and its checks. One from elsewhere is never fetched; nothing of an `<img>` tag but its picture, alt text and a numeric width is used. A README's pictures were its alt text and its tags printed as source | `tests/render_unit.py`, `tests/browser.js` (a real browser decodes them) |
| A message an agent proposes for another session -- a block beginning `/tell @name` in its answer -- gets a **Send to @name** button (`docs/tell.md`). Nothing goes until it is pressed; pressed, it says "sending…", is held and pulses, and what came of it is said beside it. It goes through `api/say` with its checks, arrives marked as forwarded by the sender, and the receiver's page offers the reply | `tests/browser.js`, `tests/say_e2e.py` |
| A selected passage of a conversation can be forwarded to another session: the note box has a **Forward to…** list at its foot, not used unless a session is chosen; chosen, the passage goes there whole with the note, as this session's, when the notes are sent (`docs/tell.md`, rules 8 to 11) | `tests/browser.js` |
| A session already running is told the brief once, with its next tool result, when it is not the one it was last told (`docs/brief.md`, rule 8): it cannot read a file of roost's, and its owner does not type it into every session | `tests/hooks_e2e.py`; seen on a live Claude Code session |
| The cog's panel is drawn the moment it is pressed: the harnesses' switches and this device's are there at once, each agent's versions say "loading…" until the server answers, "could not load — retrying" when it does not, and fill in late. It showed the one word "checking…" until every answer was in, and nothing else with a slow server. Health comes after the switches | `tests/browser.js` (the answer held, failed, then given) |
| codex's menu of choices ("enter select · esc back") is a question like its approval prompt: the card says it is waiting, and a message from the page is held back. A session whose safety check had stopped a turn and offered rewrites read as an ordinary one, and each "Keep going" was typed into the menu, where its Enter chose the first rewrite | `tests/ask_unit.py` (fails without the fix) |
| A Claude card whose definition names no conversation (`claude --continue`), and whose conversation is not found by its folder, shows the one its own session record names. Two cards on the live machine had no web view: their sessions had no name in their environment for a hook to report under, and nothing found for their folders | `tests/transcript_unit.py`, `tests/live_check.py` |
| A Claude Code session whose turn is over while a job it started still runs is "waiting on a job it started": the colour between working and idle on its card, and said above the message box. Its own record says `shell` then, which was taken for work -- "working" on the page and bright green on the dashboard over a terminal that had stopped | `tests/ask_unit.py` |
| A Claude Code card has a goal line too (`docs/goals.md`): its own `/goal`, read from the session's transcript -- active with its condition, achieved, or none -- with the reason of its last check on a tap, a clear that takes a second tap, and the Set goal button beside a goal the agent proposes. A plain terminal has no goal line | `tests/codexscan_unit.py`, `tests/hist_live.sh` (fails on 839e594: no goal line on a Claude card) |
| On a Claude Code card the Set goal button stays "setting…" and pulsing from the press until the session's record has the goal, then says it is set. It went back to "Set goal" as soon as the text was sent, and the press looked like one that had done nothing | `tests/hist_live.sh` |
| A session roost started is told what roost is as it starts (`docs/brief.md`): who it is there and that a path becomes a link, and a codex session how to offer a goal so the page shows its Set goal button. A few lines, as the start hook's context; a session roost did not start is told nothing, and no other event says anything | `tests/hooks_e2e.py` |
| A Pi card's web view is its own conversation, read from Pi's session file: what was typed and what Pi said, with the time of each, not its instructions, thinking or tool calls; an answer that failed is shown as that. Its card says working after a message, a tool call or a tool's result, and idle after an answer that ends the turn | `tests/harness_unit.py` (a file shaped as a real session's) |
| The dashboard's header shows which build is running -- "build #412", the count of commits; a bare "#412" did not say what it was -- at the right, before the buttons, with the commit behind it on hover. Where the code is a GitHub checkout it is a link to that commit | `tests/browser.js` (desktop and phone), `tests/render_unit.py` |
| In settings every harness but Claude Code and codex is marked beta | `tests/browser.js`, `tests/harness_unit.py` |
| Whether Grok acts on the guard's refusal; Gemini's hooks seen on a real session; two Gemini cards without hooks in one folder told apart; whether the Enter after a paste submits in Grok every time (one message sent from the page on the live machine was not recorded by Grok); how each takes a pasted message and its Enter, which needs a signed-in session; Pi's conversation and state (it is a terminal card for now: its process is recognised, `tests/ccmsg_unit.py`) | **GAP** |

## What a codex card says it is doing

| requirement | test |
|---|---|
| A session in the middle of a turn is not idle, however long ago the turn began: the marker that opens a turn is found wherever it is in the thread, and after that only what is added is read. It was looked for in the last 512 KB; a turn in persistent mode writes tens of megabytes, read as closed, and forty quiet seconds turned a working session's card blue | `tests/ask_unit.py` |
| What codex's own helper threads write -- its reviewer, agents it spawns -- counts as the session stirring: its own thread silent while the reviewer passes on a command is neither idle nor a question put to anyone | `tests/ask_unit.py` |
| A session inside a turn but only looking in on a job it started -- its last call a poll, or a wait of a minute or more announced, or the turn open and nothing written for a while -- has a colour of its own on its card, between working and idle, and its page says so. Never the idle colour | `tests/ask_unit.py`, `tests/browser.js` |


## The server watches itself, and pages say when they wait

| requirement | test |
|---|---|
| The server measures itself to `docs/health.md`: a line a minute (lag, CPU, memory, requests by route, each background loop's CPU), starts and stops so that a crash is a start with no stop before it, and twice an hour the transcripts on disk and each session's transcript and agent memory. Shown at the top of the dashboard's cog, which is outlined amber or red when a check is over its limit. Its own cost is held under budget | `tests/health_unit.py`, `tests/test.sh`, `tests/browser.js` |
| At the end of a conversation, the view stays at the end when the room for it changes (the line above the box appearing, the box growing): every load ended 31 px short | `tests/swipe.sh` |
| What a person is shown while the server is slow or gone is `docs/async.md`: a pressed button says what it is doing, pulses and cannot be pressed twice; a list that is loading says so and is asked for again. Written after a fork pressed twice made two forks and the forward list sat empty for a minute | see the two rows below; every other control is unchecked: **GAP** |
| A pressed fork says "forking…", pulses and is held, with the other agent's button; past three seconds the wait is counted beside it; a second press makes nothing, in the page or at the server; a failure is said beside the buttons and gives them back | `tests/browser.js` (fails on 51abaa5: "…", the other button live, two forks) |
| Start, restart, stop, end and rename do the same: what it is doing on the button, the pulse, the bar's other buttons held and given back as they were, a failure said beside them | `tests/browser.js` (stop, with the server slow and then failing; rename's own flows) |
| The list of sessions to forward to says "loading sessions…" until it has them, "could not load sessions — retrying" when it fails, and is asked again until it does | `tests/browser.js` (fails on 51abaa5: empty, and never asked again) |

## Keep going

| requirement | test |
|---|---|
| With nothing in the message box its button says "Keep going" and sends that -- the commonest thing said to an agent that has stopped, which on a phone was a word to type and then a button. Only the button: Enter in an empty box sends nothing. Not offered while the session waits on a question, where it would answer the question, nor while it is working, where it is going already: the button is then a plain Send, greyed until something is typed. Not kept among the messages Up recalls | `tests/browser.js` (desktop and phone) |

## From one session to the next, on a phone

| requirement | test |
|---|---|
| A sweep across a session's web view goes to the next session without the dashboard: from right to left for the row after this one, from left to right for the row before, landing on the session last used in that row (the dashboard's own record, kept up as it goes) and passing rows with no page. Not a scroll, not a drag inside something that scrolls sideways, not from the screen's edge, not with text selected; at either end it stays and says so | `tests/browser.js` on `phone` |
| The sweep is under the finger from its first pixels: the conversation moves with it and the next session's comes in beside it; let go short of 90 px (or of a quick 50) it slides back and nothing opens. The page is no wider while it is off to one side -- a phone zooms out to fit a wider page | `tests/swipe.sh` (`phone`, and `high`) |
| The sessions seen lately are kept ready in the tab: each one's last screenful, fetched behind the page and fetched again only when its conversation has grown. A sweep to one shows that conversation coming in, and the page it opens has it up before the server has answered, then loads as it always did. A session not kept comes in as an empty page with its name, and fills when the server answers | `tests/swipe.sh` |
| A session swiped to is where its conversation ends, at once and all the while it settles, and is not redrawn: the kept copy the server only confirms is left alone, the older part of the conversation goes in above it and what the session says next below, entry by entry. Scrolled by its reader it stays where put. (It landed 400 px short of the end and was rebuilt four times: the copy went up before the fonts were in, and a position worked out too early was then kept as "scrolled up") | `tests/swipe.sh` |
| Nor is a session with a **large transcript** that has said nothing since: every answer for one begins with the same notice, so the longer answer that follows the first screenful did not end with what was up, and the whole conversation was replaced a moment after it appeared -- 8 of 31 idle sessions on the live machine | `tests/swipe.sh` (fails on eb8dce6: redrawn once) |
| A session **at work** swiped to is not redrawn either. Its kept copy is always a little behind, so the server's answer is a different last screenful: the entries that are the same stay on the page as they are, the new ones are added, and the conversation is never taken down. (The check above only covered a session that had said nothing since, which is not the one a person swipes to: every swipe to a working session flashed the whole page) | `tests/swipe.sh` (fails on eb8dce6: none of the thirty entries survives) |
| What is kept is bounded: the five sessions seen most recently, each for an hour after it was last looked at, nothing over 400 KB, in `sessionStorage` (the tab's own, gone with it). Kept as what the server sent, never as pages running behind this one: a session's page claims its terminal from whoever is reading it | `tests/swipe.sh` |
| The dashboard's cog turns it off for this browser, and on again: off, nothing is fetched ahead or kept, and a sweep still follows the finger to an empty page | `tests/swipe.sh` |
| The gesture on a real phone -- beside the browser's own edge gestures, with a thumb's less-than-straight sweep, and how long the page a sweep opens takes to arrive over a real link (the kept copy shows meanwhile, but the box under it is not live until then) -- and any such gesture on the terminal tab, which has none | **GAP** |
| The browser's own prerendering of the next page would make the page itself arrive at once, not only its conversation. Not used: it is off wherever a debugger is attached, so no test here can see it work, and a prerendered session page would claim that session's terminal | **GAP** (by decision) |

## A card's question survives a refresh

| requirement | test |
|---|---|
| A question a card is asking -- fork as which agent, rename to what -- is not redrawn away by a refresh that answers late: on a phone over a slow link one asked for before the rename box opened arrived after it, and the box and what was typed in it were gone | `tests/browser.js` on `phone high` (failed twice running on the commit before) |

## Codex goals

| requirement | test |
|---|---|
| A goal set with `/goal <words>` shows on the session's page, whichever way codex recorded it: the `thread_goal_updated` event (to 0.172), or -- by 0.179 -- a tool output named `goal_objective` with no event. The second went unread: a goal was set from the box, ran for 1h40, and the page showed none | `tests/codexscan_unit.py` (fails on the commit before) |
| A `/goal <words>` that codex took as a plain message, with no goal made after it, is said on the goal line -- "no goal set -- codex took "/goal ..." as a plain message" -- and stays until a goal exists. On codex 0.180 that is every such send: `/goal` in its terminal is now a switch for persistent mode and takes no words. One was worked on for a quarter of an hour and written to a file by the model, with the page still offering "set goal" | `tests/codexscan_unit.py`, `tests/hist_live.sh` |
| codex 0.180's persistent mode -- what its `/goal` switches on, and all it has for a goal: the session works at what it is sent until done -- shows on the goal line as "persistent", with the task last sent as `/goal ...` when there was one, whichever side switched it on: read from the thread's last settings record. One switched on in a terminal ran a single turn for eleven hours with the page showing no goal | `tests/codexscan_unit.py`, `tests/hist_live.sh` |
| Where codex took `/goal ...` as a message, the page's button turns persistent mode on (bare `/goal`, which codex takes while working too) and waits for the record to say so | `tests/hist_live.sh` (the button's label); the send itself seen on a throwaway codex 0.180, not in a test: **GAP** |
| The goal line follows `docs/goals.md`, its spec: every state it shows can be read in full on a tap and has a button that acts. A session in persistent mode is stopped from the page -- "persistent ⏸", a second tap, an Escape -- and resumed with "persistent ▶" (Keep going); the tag was unclickable and the goal cut off after a dozen words with no way to read the rest | `tests/hist_live.sh`, `tests/test.sh` (the stop route's refusals). The Escape stopping a real codex 0.180 turn, and staying stopped, was seen on a throwaway session; the route against a real working codex is not in a test: **GAP** |
| A goal the agent proposes in an answer -- a block of code, inline code or a paragraph beginning `/goal ` and words -- has a **Set goal** button beside it; one click sends exactly that text, after turning persistent mode on where this codex needs that first. Not in what the person sent, not for `/goal pause` and its kin. It was copied into the message box by hand (`docs/goals.md`, rules 7-10) | `tests/hist_live.sh` |
| Persistent mode cannot be switched off from the page: bare `/goal` again leaves it on, `/goal off` is a message, and `/goal pause` answers "No goal is currently set". How the terminal switches it off, and whether the record says so while a turn is running, is not known. There is no goal object on such a thread at all: not from `/goal <words>` with the mode on, not from asking the model (`create_goal` is unavailable). A thread that already has a goal from an older codex can be given another by its model | **GAP** |
| The newer form says nothing of a goal being paused, finished or cleared, so the page shows it as active for good (the model ends one with `update_goal`, inside a tool call the page does not read); and `/goal pause` and `/goal resume`, which the chip sends, are plain messages on 0.180 too | **GAP** |

## Updates across every session

| requirement | test |
|---|---|
| The dashboard says which version of each agent is installed and which sessions still run an older one, behind a cog that is the last thing in its header; "check again" re-reads it | `tests/test.sh` (the route, on stand-in agents), `tests/browser.js` (the panel) |
| A restart of every session of an agent -- those behind, or all -- asks first, runs in the background one session after another, and answers for each: what was done, or why it was left. Only an idle session. A Claude card comes back on the conversation it is in (a `--continue` definition is pinned first); one sitting in another card's conversation is left for a person; a codex terminal is pinned to the thread it is on, a fork included, since a bare `codex` begins a new one. One session's failure does not stop the run | `tests/manage_unit.py`, `tests/browser.js`, `tests/test.sh` |
| On the live machine the rules were first run by hand (2026-12-21): 17 of 22 Claude cards restarted onto the new version, each on its own conversation; three found in another card's conversation were left. A real codex restart through the cog has not been seen: `codex resume <thread id>` on a forked thread, and what becomes of an open side chat, are assumptions | **GAP** |
| The cog does not install an update, nor say that a newer version exists than the one installed | **GAP** |

## The tests' own cost

| requirement | test |
|---|---|
| `tests/all.sh` is short enough to run before every deploy: four lanes at once, about 8 minutes (it was 21 one after another), each line saying how long its harness took | the `total` line it prints |
| What no harness reaches is knowable: `bash tests/coverage.sh` lists the lines, functions and routes of roost's Python that nothing ran (77% of executable lines at the time of writing) | not a gate |

## Rules for the tests themselves

- **Configured like the live machine**: display suffix `2`, replay on.
  `tests/live_check.py` covers what a fixture cannot.
- **Through the real route**: a browser test that answers a route itself
  needs an end-to-end test of that route as well.
- **Never assume a running program's state.** Telling a viewer that codex
  wanted the mouse, because a fresh codex does, sent wheel reports to one
  that had turned it off: the Esc interrupted its turn and the rest was typed
  into its composer. What goes into a session is what it asked for.
- **Able to fail**: a new check is run once against the code before the fix
  (or with the fix reverted) and seen to fail.
