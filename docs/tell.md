# A message one session proposes for another — the spec

An agent often ends with "tell the other session to …" — hand this to the
reviewer, answer the session that sent the work. Its owner then copied the
words, opened the other session and pasted them. This lets the agent write
the message where its owner reads it, with a button that sends it. Changes
to it are checked against this file.

## Rules

1. **The agent proposes; a person sends.** Nothing goes anywhere until the
   button is pressed. An agent cannot message another session by writing
   this: it can only offer the words.
2. **What is written.** In an answer, a block of code whose first line is
   `/tell @<session>` and whose other lines are the message; or, for one
   line, `/tell @<session> <message>` on a line of its own. The session is
   named as roost names it (the `@name` on its card).
3. **What is shown.** Beside each such block in the agent's answers, a
   button: **Send to @name**. The message is the block, in full, above it:
   what is sent is what is seen. Not in the owner's own messages, and not
   in a forwarded message as it arrives in the other session.
4. **Pressed** (`docs/async.md`, rules 1 to 5): the button says "sending…",
   is held and pulses -- the goal button's pulse -- until the server has
   answered; then what came of it is said beside it: "sent to @name", or
   the server's reason in its words, with the button given back. A block
   already sent says so and offers "Send again".
5. **How it goes.** Through `api/say`, as a message typed in the other
   session's box goes, with all its checks: the target must be an agent
   session, nothing is typed into one waiting on a question, control
   characters are removed. It arrives marked `[forwarded by @sender]`, as a
   forward does, and the receiving session's page then offers
   **↩ Reply to @sender**, once.
6. **Both ways.** The same block is how a session answers the one that
   sent it work: there is one mechanism, not a forward and a reply.
7. **Sessions are told.** The brief (`docs/brief.md`) has the line, and a
   session that was already running is told with its next tool result.

## A passage, forwarded by its owner

The other direction: not the agent proposing, but its owner picking what
another session should see.

8. **Where.** Select a passage of a session's conversation -- an answer,
   or the owner's own message -- and choose Ask, Explain, Expand, Fix or
   Mark, as for any note. The box that opens has a **Forward to…** list at
   its foot, of the other sessions.
9. **Not used unless chosen.** With nothing chosen the note is this
   session's, exactly as before. With a session chosen, the note's card
   says where it is going ("Explain → @name") and it needs no words of
   its own.
10. **Sent with the notes.** Send sends each note where it is bound: this
    session's as one message to it, and each other session's as one
    message to that session -- the passage whole, what is asked of it, and
    the note -- headed as from this session's conversation. It goes as rule
    5 says. One that is refused comes back to the margin, with the reason.
11. **The passage is one line.** A selection is taken as running text:
    its line breaks are not kept. (The file view's notes already choose
    their session.)

## Asked for, not built yet

- **A button in the cog that sends the brief to every running session as
  a message**, for the harnesses that run no hook of roost's.

## Not done

A session is not told which other sessions exist: its owner names them.
The button is on the web view, so it is there for the harnesses whose
conversation roost shows.

## Tests

`tests/browser.js`: a block in an answer gets its button; pressed with the
answer held it says "sending…", is held and pulses; what is sent is the
block's message, to the session named, from this one; a refusal is said
beside it and gives the button back; a block in the owner's own message
gets none. A note with a session chosen at the foot of its box goes there
whole, as this session's, and one with none chosen goes here as before. `tests/say_e2e.py`: what the other session receives, marked as
forwarded, and that it owes its reply to the sender. `tests/hooks_e2e.py`:
the brief's line.
