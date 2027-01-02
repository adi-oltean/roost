# The brief — the spec

A session roost started is told, as it starts, what roost is: a few lines
of context, so an agent can use what the page offers without its owner
explaining it in every session. Changes to what a session is told, or how,
are checked against this file.

## Rules

1. **Only a session roost started.** The brief goes to a session whose
   environment carries a card's name (`ROOST_NAME`) and whose card has a
   definition. An agent run from a plain shell is told nothing.
2. **At the start, and again when the conversation is cleared, resumed or
   compacted** -- whenever the agent program says a session is starting --
   so it is not lost with the context it was in.
3. **Through the hook every agent already runs then.** `roost-watch` is
   run at session start by Claude Code, codex and Gemini CLI, and by Grok
   Build through Claude Code's settings. It answers that one event with
   the brief, as the hook's own context field
   (`hookSpecificOutput.additionalContext`), and every other event with
   nothing, as before. Nothing is added to anyone's configuration, and no
   message is typed into the session: the brief costs no turn.
4. **It is context, not a decision.** The sensor still allows, denies and
   alters nothing.
5. **A few lines.** Every session pays for the brief in every turn. It
   says only what an agent cannot find out and would do differently for
   knowing: under 1000 characters.
8. **A session already running is told too, once.** When the brief is
   not the one a session was last told -- a line was added, or the session
   began before there was a brief -- it is given with the result of the
   session's next tool call, through the same hook, as that event's
   context, headed as a note with nothing to do about it. Claude Code and
   codex take context there; no other harness is sent any. A session reads
   only its own folder, so it cannot be pointed at a file of roost's, and
   its owner is not made to type the brief into every session. Which brief
   a session was told is one small file each in `~/.roost/briefed/`; where
   that cannot be written the session is not told, rather than told with
   every tool call.
6. **What it says is what roost does.** A line is in the brief only while
   the page does the thing it describes, for that harness. A feature that
   needs the agent's part gets its line here in the commit that builds it.
7. **It does not tell an agent to run a command the guard refuses.**
   `ccmsg` typed as a command is refused as a one-off where the guard is
   on, so messaging other sessions is not in the brief: that is done from
   the page.

## What it says

To every session:

> This session runs under roost, a web dashboard its owner uses from a
> phone or a browser. Here it is @*name*.
> A file path in an answer becomes a link there: write it relative to the
> working folder, or in full.

To a codex or a Claude Code session, also (`docs/goals.md`: the Set goal
button, which is on their pages and no other harness's):

> When you propose a goal for this session, put it on a line of its own
> that begins `/goal ` followed by the goal's whole text: the web view
> shows a "Set goal" button beside it, and the owner sets it with one tap.

To every session, last (`docs/tell.md`: the Send button):

> To propose a message for another session -- handing work over, or
> answering the one that sent you work -- write a code block whose first
> line is `/tell @<session>` with the message under it: the web view shows
> a "Send to @<session>" button, and the owner sends it with one tap.
> Nothing is sent until then.

`src/roost-watch --brief <card>` prints what a card's session would be
told.

## Not covered

Pi, Copilot CLI and OpenCode run no hook of roost's, so their sessions are
not told. Whether Grok Build passes the context on to its model has not
been seen. A running Gemini CLI or Grok Build session is told only at its
next start. A button that sends the brief to every session as a message,
for these, is not built.

## Tests

`tests/hooks_e2e.py`: the brief is the hook's context field and nothing
else; a codex or Claude Code session gets the goal line and others do not;
every session gets the message line; a session roost did not start, or of
no card, is told nothing; a session told an older brief is told the
present one with its next tool result and not with the one after; another
harness is sent nothing there; where the telling cannot be recorded it is
not done. Seen on a live Claude Code session: the brief arrived with a
tool's result the moment the hook had the new line.
