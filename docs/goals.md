# Goals — the spec

What the goal line on a session's page shows and does. Changes to it are
checked against this file; a behaviour not written here is not a feature,
and a change that breaks a line here is a regression. Tests are named per
rule; `docs/requirements.md` has the history behind each.

## Rules

1. **The page shows what the agent has, never what roost assumes.** Every
   state on the goal line is read from the session's own record (the codex
   rollout), each time it is asked. Nothing is remembered in the browser or
   the server. So a goal set, paused or stopped in the terminal shows on
   the page, and one set from the page shows the same after a reload and on
   another device.
2. **Whatever is shown can be read in full.** A goal or task longer than
   the line is cut with an ellipsis; a tap on it opens all of it, a second
   tap closes it.
3. **A state that is shown says what its button does, and the button does
   it or says why not.** No tag that looks like a button and is not one.
4. **An attempt that set nothing is said.** If `/goal …` was sent and no
   goal came of it, the line says so until a goal exists.
5. **A button that stops work asks twice.** Stopping a running turn takes a
   second tap within a few seconds.
6. **Nothing is sent while the session waits on a question** — an Escape
   or an Enter there is an answer to the question.

## States, in the order they are looked for

| the record says | the line shows | the button |
|---|---|---|
| a goal, `active` | `active ⏸` + the objective | pause: sends `/goal pause` |
| a goal, `paused` / `stalled` / out of budget | that status `▶` + the objective | resume: sends `/goal resume` |
| a goal, `complete` | `complete` + the objective | none; **set goal** starts another |
| no goal; persistent mode on; working | `persistent ⏸` + the task | stop: interrupts the turn (Escape), after a second tap |
| no goal; persistent mode on; not working | `persistent ▶` + the task | resume: sends "Keep going" |
| no goal; mode off; a `/goal …` taken as a message | in the warning colour: "no goal set — codex took "/goal …" as a plain message" | **turn on persistent mode**: sends bare `/goal` |
| none of these | nothing but **set goal** | starts `/goal ` in the message box |

"The task" is the words of the last `/goal …` message, when there is one;
otherwise a line saying the mode is on.

## Claude Code's goal

Claude Code has a goal of its own (seen on 2.1.358): `/goal <condition>`
makes it check the condition before it stops, turn after turn, until a
second model judges it met. It is on the same line, by the same rules.

| the record says | the line shows | the button |
|---|---|---|
| a goal, not yet met | `active ✕` + the condition | clear: sends `/goal clear`, after a second tap (rule 5) |
| a goal judged met | `achieved` + the condition | none; **change** starts another |
| a goal its owner cleared, or none | nothing but **set goal** | starts `/goal ` in the message box |

There is no pause: Claude Code has none. A tap on the condition opens all
of it and, under it, the reason its last check gave (rule 2).

Where it comes from: the last `goal_status` attachment in the session's
transcript -- `met: false, sentinel: true` when set, `met` and a `reason`
after each turn's check, `met: true, sentinel: true` when cleared.
`claude_goal()`. Only the record counts: the same words inside something
the agent read are not one.

## A goal proposed in the conversation

Asked to improve the goal, an agent answers with the text of a new one, as
the line to type: `/goal <words>`. Copying that into the message box and
sending it was the only way to take it up.

7. **A proposed goal carries its own button.** Where an answer of the
   agent's has a block of code, a piece of inline code or a paragraph that
   begins `/goal ` followed by words (not `pause`, `resume`, `clear`,
   `edit`), a **Set goal** button is shown beside it. Only in the agent's
   answers -- never in what the person sent -- and only where there is a
   goal line: a codex session, or a Claude Code one.
8. **One click sets it, by the same road as the goal line.** What is sent is
   exactly the text shown, all of it, and nothing the person did not see.

   | the record says | one click sends |
   |---|---|
   | a Claude Code session | `/goal <words>`: it sets the goal, or replaces the one there is |
   | a goal exists, or this codex has no persistent mode | `/goal <words>` |
   | no goal; persistent mode on | `/goal <words>` -- the task it works at |
   | no goal; persistent mode off | bare `/goal` first, to turn the mode on; then, once the record says it is on, `/goal <words>`. If it does not come on within 15 s, nothing more is sent and that is said |

9. **The button keeps to rules 3, 4 and 6**, and to `docs/async.md`: pressed,
   it says "setting…", pulses and cannot be pressed again; what came of it
   is said beside it -- sent, or the server's refusal in its words (waiting
   on a question, another panel has the keyboard) -- and whether a goal
   came of it is for the goal line to say, as for any `/goal`. On a Claude
   Code session, which records a goal the moment it takes one, the button
   stays "setting…" and pulsing until the session's record has that goal,
   and then says "set"; after a quarter of a minute without it, that it
   was sent and is not the goal yet.
10. **It is not a second tap.** Setting a goal starts work, it does not stop
    any; rule 5 is for what stops work.

## Where each state comes from

- **A goal**: the last `thread_goal_updated` event (codex to 0.172), or the
  last tool output named `goal_objective` (0.179 on; no status, shown as
  active). `goal_state()`.
- **Persistent mode** (codex 0.180's `/goal`): the `reasoning_effort` of
  the thread's last `thread_settings_applied` record is `persistent`.
  `codex_persistent()`.
- **Working or not**: the same answer the status line above the box uses
  (`/api/ask`).
- **A `/goal …` that set nothing**: a user message starting `/goal ` with
  no goal record after it. `goal_state()`.

## What roost sends, and only this

| action | bytes to the agent | refused when |
|---|---|---|
| set goal / pause / resume a goal | the text, pasted, then Enter | waiting on a question; another panel has the keyboard |
| Set goal beside a proposed goal | `/goal <words>` as shown, pasted, then Enter -- after bare `/goal` where rule 8 says so | the same |
| turn on persistent mode | `/goal`, pasted, then Enter | the same |
| clear a Claude Code goal | `/goal clear`, pasted, then Enter | the same |
| stop a persistent turn | Escape | the same; or the session is not working |
| resume after a stop | `Keep going`, pasted, then Enter | the same |

## Known limits

- Persistent mode cannot be switched **off** from the page: codex has it
  only inside its model picker. Stopping the turn is what the page offers;
  the mode stays on, and the next message is worked at persistently.
- On codex 0.180 a thread that never had a goal cannot be given a goal
  object at all (`/goal <words>` is a message; the model's `create_goal`
  is unavailable). Persistent mode and a task is what there is.
- The newer goal record has no status: a goal the model finished or paused
  still shows as active.
- A Claude Code goal judged impossible has not been seen: what its record
  holds is not known, and it shows as whatever `met` says.
- A session of another harness has no goal line.

## Tests

`tests/codexscan_unit.py` (the record: goals, persistent mode, a `/goal`
that set nothing; Claude Code's goal set, judged, achieved, replaced and
cleared), `tests/hist_live.sh` (the line and its buttons, on a live page,
desktop and phone width; the Set goal button beside a proposed goal, and
what one click sends in each state; a Claude Code card's goal line, its
clear on a second tap, and its Set goal button), `tests/test.sh` (the stop
route's refusals). A change to the goal line runs all three and adds its
case.
