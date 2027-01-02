# Waiting — the spec

Every page asks the server for things, and the server can be slow, restarting
or gone. This is what a person is shown while that is so. It applies to every
control that sends something and every part of a page that is filled in after
the page is drawn. A control that does not keep to it is a defect; a new one
is written to it.

Why it exists: with the server not answering, the list of sessions to forward
to was an empty box for a minute and then full, with nothing said in
between; and **fork** turned into "…" and sat there, so it was pressed
again, on the other agent, and two forks appeared later. Nothing was lost
and nothing was said.

## Rules

**For something a person starts** (a button, a send, a choice from a list):

1. **Seen at once, and for as long as it lasts.** Within a tenth of a
   second the button that was pressed says the request has gone: its label
   changes to what it is doing ("forking…", not "…"), it is disabled, and
   its background pulses -- the one pulse everywhere, the goal button's
   (`busy`) -- until the answer is in. A button that is pulsing is one whose
   work is going on out of sight; one that is not, is not waiting on
   anything. Every button press that asks the server for something gets
   it, however quick the answer usually is.
2. **Not twice.** While it is in flight, that control and any beside it
   that would start the same thing another way (the other agent's button,
   a second Send) are disabled. For an action that makes something -- fork,
   new session, rename, restart, forward -- the server also refuses a second
   request for the same card while the first is running, and says so.
3. **Still waiting is said.** After 3 seconds: "still working… 5 s", counting,
   beside the control. After 15 seconds: "roost is not answering — still
   trying". A request is given up after 60 seconds, and that is said too.
4. **The answer is where the question was.** What came of it -- done, or
   the error in the server's words -- is shown beside the control that was
   pressed, and stays until the next action or 10 seconds. The dashboard's
   top line may repeat it; it is not the only place.
5. **A failure gives the control back.** After an error or a give-up the
   control is as it was, and can be pressed again.

**For something the page fetches by itself** (a list's contents, a
conversation, a status):

6. **Empty is never the loading state.** Until it arrives the place says
   "loading…" -- a list that will have choices shows a disabled first entry
   saying so. Plain words, no pulse: nothing was pressed, and a page that
   flashes while it fills is noise.
7. **Failure is said, and tried again.** If it does not arrive: "could not
   load — retrying", and it is asked again after 2, 5, then every 15
   seconds, for as long as the page is open. Never caught and dropped.
8. **Late is fine, silent is not.** When it arrives, it replaces the
   message with no further notice. Nothing that was not asked for is done
   on arrival: a list filling in sends nothing.

**For the server itself:**

9. **One sign for "roost is not answering".** When any request from a page
   has failed, or has gone 5 seconds unanswered, the page shows one plain
   marker in its header -- the same on every page -- until a request
   succeeds. The controls stay as rules 1-8 say; the marker is why.
10. **A restart is not an error.** Requests that fail because the server is
    restarting are retried quietly behind that marker; what a person
    started is not reported as failed until rule 3's 60 seconds.

## What it covers

Sent by a person -- rules 1 to 5:

| where | control | request |
|---|---|---|
| dashboard | fork (Claude Code / codex) | `api/fork` |
| dashboard | start, restart, stop, end | `api/press`, `api/restart`, `api/stop`, `api/end` |
| dashboard | rename | `api/rename` |
| dashboard | new session, clone | `api/session` |
| dashboard | reorder, favourite | `api/reorder`, `api/favorite` |
| dashboard, cog | restart all / those behind | `api/manage/restart` |
| session | Send, Keep going, notes | `api/say` |
| session | goal: pause, resume, stop, turn on | `api/say`, `api/interrupt` |
| session | answer a question | `api/answer` |
| session | forward, reply, slot chips | `api/slot/dump`, `api/slot/draft`, `api/slot/send`, `api/slot/drop` |
| file view | send notes | `api/say` |

Fetched by the page -- rules 6 to 8:

| where | what | request |
|---|---|---|
| session, file view | the sessions to forward or send to | `api/peers` |
| session | the conversation | `api/codex`, `api/transcript` |
| session | what it is doing; the goal | `api/ask`, `api/goal` |
| session | messages sent and not yet taken | `api/said` |
| session | slots and the reply button | `api/slots` |
| dashboard | the cards | `api/status` |
| dashboard, cog | versions; health | `api/manage`, `api/health` |
| dashboard | repositories to clone | `api/repos` |
| file view | the tree, a document, git state | `api/tree`, `api/doc`, `api/gitstate` |

## Where it stands

Kept to:

- **fork** (rules 1 to 5): pressed, it says "forking…", is held and
  pulses, with every other button of its bar held; the wait is counted
  beside it past three seconds; the server refuses a second fork of the
  same card while one is being made; a failure is said beside the buttons
  and gives them back. What came of it is said there and on the top line,
  and the row then redraws to show the new session, which is the result.
  It goes through `pressed()`, the dashboard's helper for rules 1 to 5:
  the next control brought to them uses it.
- **start, restart, stop, end, rename** (rules 1 to 5), through the same
  helper: each says what it is doing ("stopping…", "renaming…") and
  pulses, the other buttons of its bar are held and come back as they
  were -- one that was off stays off -- the wait is counted beside it, and
  what came of it is said there as well as on the top line. A failure
  stays beside the buttons for ten seconds before the cards are drawn
  again. The server does not yet refuse a second request of these for the
  same card (rule 2's second half): the page holding the buttons is what
  there is.
- **the forward list** (rules 6 to 8): "loading sessions…" as a line that
  cannot be chosen until it has them, "could not load sessions —
  retrying" when it fails, and asked again after 2 s, 5 s, then every
  15 s. The file view's list of sessions says the same on a failure,
  where it read "no session is running".

- **the cog's panel** (rules 6 to 8): drawn the moment the cog is pressed
  with what the page has -- the harnesses' switches, this device's, the
  versions from the last time it was open -- and each agent's line says
  "loading…" until `api/manage` answers, "could not load — retrying" when
  it does not, asked again after 2 s, 5 s, then every 15 s. Versions,
  harnesses and health are asked for separately, so a slow one holds up
  nothing else. It was the one word "checking…" until all three were in.

Known not to keep to it:

- **rule 9**: there is no such marker. The session page says "disconnected"
  in its item count when the conversation poll fails, and nothing else does.

Every other row above is **not yet checked**. They are to be gone through
one by one against the rules -- with the server made slow and made absent,
in the browser harness -- and this section replaced by the result, before
any of them is changed.

## How it is tested

In `tests/browser.js`, by answering a route late or not at all: each control
is pressed with its request held, and the label, the disabled state, the
"still working" text and the second press are checked; then with the request
failed, the message and the control given back. One shared helper in the
pages does rules 1 to 5 and one does 6 to 8, so a control keeps to them by
using it, and the test of the helper is the test of the rule.
