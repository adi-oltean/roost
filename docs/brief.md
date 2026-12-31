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
   knowing: under 700 characters.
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

`src/roost-watch --brief <card>` prints what a card's session would be
told.

## Not covered

Pi, Copilot CLI and OpenCode run no hook of roost's at session start, so
their sessions are not told. Whether Grok Build passes the context on to
its model has not been seen.

## Tests

`tests/hooks_e2e.py`: the brief is the hook's context field and nothing
else; a codex or Claude Code session gets the goal line and others do not; a session
roost did not start, or of no card, is told nothing; no other event says
anything.
