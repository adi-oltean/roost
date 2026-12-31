# Harnesses — the spec

roost drives agent programs ("harnesses") in terminals. It was written for
two, Claude Code and codex, and knows them by name in some 660 lines. This
is what a harness is to roost, so that others can be added without each one
being threaded through the server by hand -- and so that the same prompt can
later be run under several and compared. Changes to how roost treats an
agent program are checked against this file.

## Rules

1. **One table.** Everything roost knows about a harness is in its entry in
   one table (`HARNESSES` in `src/server.py`): how to start it, how to
   recognise it, where its transcript is. Code outside the table asks the
   table; it does not say `"claude"` or `"codex"`. Adding a harness is
   adding an entry and its tests.
2. **Claude Code and codex are on; the rest are off until switched on.** A
   harness is offered -- in the new-session picker, in fork -- only when it
   is enabled and its program is installed. Enabled in roost's settings
   (the dashboard's cog), kept in `config.json` as `harnesses`, a list of
   names and of variants (below). A session that already exists keeps working when its harness is
   switched off; it is only no longer offered for new ones.
3. **Nothing changes for the two there are.** Moving Claude Code and codex
   into the table changes no behaviour: the whole suite passes before and
   after, and that is the test of the move.
4. **How a harness signs in is its owner's business, not roost's.** roost
   starts the program as it has been set up -- on a subscription, on an API
   key, on whichever provider and model it is configured for -- and types
   into its terminal. It never holds, reads, forwards or chooses a
   credential, and it blocks nothing: Pi on an API key for any model is as
   much a session as Claude Code on a subscription.

   What roost does do is say what is known about cost, where a choice is
   offered, so it is not found out from a bill: a harness's entry may carry
   a note (`billing`), shown beside it in settings. The one that matters
   today: a Claude subscription covers Anthropic's own programs only --
   signed in to from another harness it is outside Anthropic's terms and is
   reported to be billed per token as extra usage -- so Claude models under
   another harness mean an API key, paid per token.
5. **A message reaches an agent only** (`SECURITY.md`). A harness is not a
   target for a message until roost can tell its process from a shell: its
   entry says what that process is called.
6. **Support is by level, and said.** A harness need not have everything to
   be useful; what it lacks is shown as lacking, not faked.

## Variants

A harness started with options of its own is the same harness: `codex
--oss` on a local model, `claude --model <one>`, `grok -m <one>`, Pi set to
a given provider. It is recognised by its program, so everything its
harness has -- conversation, state, guard, goals -- it has too.

7. **A variant is a name for a harness and its options**, kept in
   `config.json` beside the harnesses that are on:

   ```json
   "harnesses": ["claude", "codex", "grok",
                 {"name": "codex-oss", "harness": "codex", "args": "--oss", "label": "codex (local)"}]
   ```

   It is offered wherever its harness is -- the picker, fork -- under its
   label, and a card made from it starts the program with those options
   and shows that label. The options are passed as written; roost does not
   interpret them, and (rule 4) does not care what they make the program
   sign in to.
8. **Options are an owner's words, not a page's.** A variant is defined in
   the config file, by whoever can edit it. The dashboard offers the
   variants there are; it does not take options typed into a page, which
   would be a command line built from a request.

## Levels

| level | what works | what the entry must give |
|---|---|---|
| 1 terminal | a card; start, stop, restart; the terminal tab; messages from the page | the command to start it in a folder, and to resume a conversation by id; the process name(s) that are the agent |
| 2 conversation | the web view: the conversation, live | where its transcript is for a folder or an id; a parser from its lines to roost's rows (who said it, the text, when) |
| 3 state | working / idle / waiting on a question, on the card and above the message box | how each shows -- in the transcript, or through a hook |
| 4 guard | roost's guard before every tool call; the event log | where its hooks are configured, in a form `roost-guard` and `roost-watch` can be run from |

Extras are a harness's own and are named in its entry: goals (codex), side
chats (codex), version and update check (any that report a version).

A card shows its harness's name where it now shows `codex`; a page whose
harness is below level 2 opens on the terminal tab and says the web view is
not available for it.

## An entry

```python
"grok": {
    "label": "Grok Build",          # what a person sees
    "suffix": "gk",                 # a fork of t1 is t1gk
    "program": "grok",              # looked for on the login shell's PATH
    "agent_comm": ("grok",),        # process names that are the agent
    "start": lambda d, sid: ...,    # the shell line a card's definition holds
    "transcript": lambda d, sid: ...,   # level 2: its file, or None
    "rows": grok_rows,              # level 2: a line -> rows
    "submit_gap": 1.0,              # seconds between a paste and its Enter
    "billing": "",                  # a note on cost shown in settings, if there is one to give
    "level": 1,
}
```

## The harnesses

| name | on by default | program | signs in with | level aimed at first |
|---|---|---|---|---|
| `claude` | yes | `claude` | Claude subscription | 4 (as now) |
| `codex` | yes | `codex` | ChatGPT subscription | 4 (as now) |
| `grok` | no | `grok` (installed here, 1.0.5) | Grok / X subscription | 2 -- sessions are JSONL under `~/.grok/sessions/<folder>/<id>/`; hooks exist, so 4 is reachable |
| `gemini` | no | `gemini` (installed here, 0.57) | Google account | 1, then 2 |
| `pi` | no | `pi` (not installed here) | whatever it is set up with: an API key for any provider, or its `/login` to a ChatGPT, Grok or Copilot subscription. Its note: Claude models here are per token (rule 4) | 1, then 2 (JSONL under `~/.pi/agent/sessions/`) |
| others | no | Copilot CLI, OpenCode, ... | their own | an entry each, when wanted |

What each program does with a paste, a resume and a question is found out
on a throwaway session before its entry is written, as codex's was.

## Where it stands

Built: `grok`, `opencode` and `pi` at level 3, `gemini` at level 2, `copilot` and `opencode2` at level 1, variants (below), the settings switch, the
picker and fork offering what is on and installed.

- **Grok's conversation** is read from its own files, as seen on a real
  session (1.0.122): `~/.grok/sessions/<folder, URL-quoted>/<id>/
  chat_history.jsonl`, a line a message. What was typed is the user lines
  that carry a prompt's number, inside `<user_query>`; the rest of that
  role is Grok's own (environment, rules, reminders) and is not shown. A
  card's session is the one its own process has open, by
  `active_sessions.json` and the card's name in that process's
  environment -- so two Grok cards in one folder are told apart -- else the
  newest of its folder no other card holds. Its lines carry no time; what
  was typed and when, for settling a message sent from the page, is
  `prompt_history.jsonl`. In the web view it is the file `grok:<id>`.

- **Gemini's conversation** is read from its own file, as seen on a real
  session (0.57): `~/.gemini/tmp/<project>/chats/session-<when>-<id>.jsonl`,
  `<project>` being the name `~/.gemini/projects.json` gives the folder. A
  line is a message (`user`, `gemini`, `info`, with its time) or a `$set`
  that replaces part of the session -- the whole list of messages
  included, which replaces what was read. The first user message of every
  session is Gemini's own account of where it is and is not shown. A
  card's session is the newest of its folder's project: Gemini does not
  say which process has which open, so two Gemini cards in one folder show
  the same one. In the web view it is `gemini:<project>:<session>`. The
  one real session read had a single exchange and no tool call; the shape
  of a tool call (`toolCalls`) is from Gemini's source, not seen.
- **Grok's state** is read from the end of its session's `events.jsonl`: a
  `turn_started` with no `turn_ended` after it is working; inside one, a
  `permission_requested` with no `permission_resolved` after it is waiting
  on the person (the card says which tool, and a message from the page is
  held back, since its Enter would answer the question); `turn_ended` is
  idle. No session to read is "not known", never idle.
- **Pi** (`@earendil-works/pi-coding-agent`, where the project moved in
  May 2026; 1.12.0 seen) names its own process `pi`. Started with nothing
  set up it takes an API key from the environment -- here OpenAI's -- which
  is per token; its note in settings says so. Its conversation is read
  from its session file (format 3):
  `~/.pi/agent/sessions/--<folder, slashes as dashes>--/<when>_<id>.jsonl`,
  a line of type `message` a message -- role `system`, `user`, `assistant`
  or `toolResult`, its content a list of parts. What was typed and what
  Pi said are the text parts; its instructions, thinking, tool calls and
  their results are not shown, and an answer whose `stopReason` is
  `error` is shown as failed with its reason. A card's session is the
  newest of its folder. Working after a message typed, a tool called or
  a tool's result; idle after an answer that ends its turn (`stop`,
  `length`, `error`, `aborted`). In the web view it is `pi:<id>`. The
  real session read had one exchange: the shape of a tool call and of a
  failed answer is from Pi's documentation, not seen.
- **Copilot CLI** (`@github/copilot`, GitHub's own; 1.0.129 seen) is node
  running a script called `copilot`, which starts a program whose process
  is named `MainThread`: the node script is what it is known by. It takes
  the alternate screen and the mouse. It signs in with a GitHub account
  that has Copilot (`/login`). Its conversation and state are not read
  yet.
- **OpenCode** (`opencode-ai`, its stable line; 1.19.6 seen -- 2.x is a
  separate beta with a program of another name) is a program called
  `opencode`. It takes the alternate screen and the mouse. With nothing
  set up it takes an API key from the environment -- here xAI's -- which is
  per token. Its conversation and state are not read yet.
- **OpenCode's conversation and state** are read from its SQLite
  database (`~/.local/share/opencode/opencode.db`), read-only and never
  held open: `message` rows of a session in order, each with its `part`
  rows. What was typed and what was answered are the text parts;
  reasoning, tool calls and step marks are not shown (tool calls with
  "tool calls" ticked). An answer that failed is shown as that, with the
  provider's reason -- a session whose every request fails otherwise
  looks like one that says nothing. A card's session is the newest of its
  folder that is not archived (OpenCode does not say which process has
  which). Working until the newest answer has a completed time or an
  error, then idle; its questions are not read. In the web view it is
  `opencode:<session id>`. OpenCode 2 writes other tables of the same
  database and is not read yet.
- **OpenCode 2** (`@opencode/cli`, 2.7.0 seen) is a harness of its own
  beside OpenCode. Both packages want the command name `opencode`, so 2 is
  installed in a place of its own and reached as `opencode2`, which is
  then what its process is called. It starts a helper of its own
  (`opencode.exe serve --service`).
- **Variants** (rules 7 and 8) are read from the config: `{"name",
  "harness", "args", "label"}` among `harnesses`. One is offered wherever
  its harness is, under its label; a session of it is its harness's
  definition with the options after the program, and its card carries the
  label. A page names a variant and nothing more: anything that is not a
  variant's name starts nothing. Refused: a name that is a harness's, or
  not letters, digits, `-` and `_`; options with a line break or other
  control character; a variant of a harness that is off. Not yet: a
  variant of Claude Code, whose card is not a definition that starts a
  program. Switching a harness in the cog leaves the variants as they are.
- **Who starts a session decides its environment.** Started with the
  Start button it has the server's; started by the first page to open it,
  ttyd's. Grok found an API key in the first and none in the second, and
  went to sign in with a browser. `tests/harness_term.sh` starts its
  sessions as the button does.
- **Beta.** In settings every harness but Claude Code and codex carries a
  "beta" mark, a variant as its harness does.
- **Grok runs the hooks in Claude Code's settings** (seen in its session's
  record of hook runs): `roost-watch` on every tool call, so its events are
  in roost's log under the card's name, and `roost-guard` on its shell
  tool, which it calls `run_terminal_command`. The guard judged only the
  shell tools it knew by name and passed Grok's unread; it knows Grok's
  and Gemini's (`run_shell_command`) now. Not seen: that Grok acts on a
  refusal the way Claude Code does.
- **Gemini has hooks of its own** (`BeforeAgent`, `AfterAgent`,
  `BeforeTool`, `AfterTool`, `Notification`, in `~/.gemini/settings.json`;
  its bundled `docs/hooks`), each given the session's id and transcript
  path. That is the way to its state and its guard, and to telling two
  cards in one folder apart. The file is its owner's, so roost does not
  write it: `bash scripts/gemini-hooks.sh` shows what it would add,
  `install` adds it (the sensor on those events, the guard before
  `run_shell_command`) and `remove` takes only roost's out. With the
  sensor there, a Gemini card is working from `BeforeAgent`, waiting on a
  `Notification` (naming the tool) and idle from `AfterAgent`, and its
  conversation is the file its hooks named. Without it the card's state
  is "not known". Built from Gemini's own description of its hooks; not
  yet seen with a real session.
- **The table is in two places, for a reason.** What a message must know to
  reach an agent only -- the program, what its process is called -- is
  `HARNESSES` in `src/ccmsg`, which works from a shell without the server.
  What the dashboard adds -- label, fork letters, level, billing note -- is
  `HARNESS_INFO` in `src/server.py`, keyed by the same names.
- **Below level 3 a card's state is "not known"**, in a colour of its own
  (slate), not green: a terminal card used to be told its state from
  codex's files for its folder, which for another harness is a codex
  session's state or a guess. A question seen on its screen by an open
  terminal tab still shows as waiting.
- **Below level 2 the web view says so** and shows nothing of a codex
  session that shares the folder.

Not built: variants of Claude Code; the conversation and state of Copilot CLI and OpenCode 2; the paste-and-Enter gap of each
(they use codex's: a paste is seen to land in Grok's box, its Enter has
not been tried, since that asks the model); level 3 for Gemini;
Grok's guard (level 4: it already runs the hooks in Claude Code's
settings); the remaining places the server names `claude` or `codex` (rule 1).

## Running the same prompt under several (later; its own section when built)

A run is one prompt, one starting commit, and a set of harnesses. For each,
roost makes a git worktree of that commit on a branch of its own -- a plain
copy where the folder is not a repository -- starts the harness there, and
sends the prompt. The run's cards are one row. Compared afterwards: how long
each took, what each answered, its diff against the starting commit, the
tokens each reports, and the result of one check command where one is
given. A run names the model each harness is on as well as the harness:
the same model under two harnesses, or two models under one, is the
comparison a benchmark is for. Each harness's instructions file (`CLAUDE.md`, `AGENTS.md`, ...) is
given the same content, so they are told the same thing.

Not decided: what is copied that a worktree does not carry (untracked
files, `.env`); how many may run at once; how a result is kept or thrown
away.

## Order of work

1. This spec.
2. The table, with Claude Code and codex moved into it and nothing else
   changed (rule 3).
3. The settings switch, and the picker and fork offering what is enabled.
4. `grok` at level 1, then 2. Then `gemini`. Then `pi`.
5. Levels 3 and 4 for each, as its hooks allow.
6. Runs and comparison.

## Tests

`tests/harness_unit.py`: the table's shape; that an entry's start line and
process names are what roost uses; that a variant starts its harness with
its options, is recognised as that harness, and cannot be defined from a
request; that a disabled or uninstalled harness
is not offered and an existing session of it still works; each parser
against a recorded transcript of its harness. `tests/test.sh`: a session
made for each enabled harness, on stand-in programs. `tests/security_e2e.py`
and `tests/mutants.py`: a message still reaches an agent only, for every
harness. Step 2 adds no test of its own: the suite unchanged is its test.
