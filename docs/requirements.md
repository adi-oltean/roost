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
| A tap on a card shows its actions -- open, start, stop, fork, end -- and opens nothing; stop and end ask first; no start/stop buttons beside the cards | `tests/browser.js` (fails on dd46827) |
| Sessions in one folder share a row: one card shown, the rest as pills beside it in their state's colour; a pill or (phone) a swipe flips to one, remembered on the device | `tests/browser.js` (desktop and phone) |
| A pill dragged sideways (mouse at once, finger after a hold) reorders its row's sessions, and the order is kept | `tests/browser.js` (desktop and phone; fails on e53ce4e) |
| The card's grip (or a held finger) drags it sideways past the pills to reorder its row, and up or down to move the whole row; the first movement decides | `tests/browser.js` (desktop and phone; sideways fails on 58adfee; up/down with a second row made for it, so it cannot pass with nothing to move) |
| Fork starts another session (Claude Code or codex) in the card's folder, on its row; End stops a session and takes its card off, keeping its definition in ~/.roost/ended | `tests/browser.js` (real routes) |
| Many open dashboards asking at once (after a restart) cost one status build, not one each; any action drops the shared copy | `tests/status_unit.py` (fails on d524672); measured: 8 at a cold copy of the live config, 22.6s -> 7.9s (`tmp/ro/coldburst2.sh`) |
| The codex transcript listing reads each file's header once and is shared for 2s; a goal is read from the end of its transcript, not through a parse of the whole file. Under tab-like load on a copy of the live data: goal 7s -> 0.17s mean, status 19s -> 0.6s (`tmp/ro/profile_server.sh`) | `tests/codexscan_unit.py` (fails on a2b356e: 105 opens for 5) |
| Answer buttons (Yes, Always, No) say "sending…" at once and hold until the server replies; every button shows its press; a refusal banner clears itself; a goal tap's outcome shows beside the button, for a few seconds | `tests/browser.js`, `tests/hist_live.sh` (fail on a2b356e) |
| A first message to a codex started a minute earlier reaches it. Seen lost once (codex 0.163, a new folder, 80s after start, sent from the web tab with no terminal tab open): never in the composer, no transcript. Not a trust or update menu (neither shown), not a long-paste problem (a 2000-char message submits to a throwaway 0.163), not the socket. The session took /status afterwards. Cause unknown: watch with the terminal tab open if it recurs | **GAP** |
| Requests answer promptly in the first minute after a restart. Today the background pre-read of the newest transcripts and every open tab reconnecting at once can hold a web view load past 30s (a large session's, after deploying 1655c51's successor; 17ms once settled) | **GAP** |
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
