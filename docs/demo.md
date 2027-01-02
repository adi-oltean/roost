# The demo site — the spec

A page anyone can open, on a phone or a desk, to see what roost is like
before installing anything: the dashboard, a session's conversation and
terminal tab, the file viewer. It is a static site. Changes to it, or to
how it is made, are checked against this file.

## Rules

1. **Nothing runs behind it.** The site is files on a static host. There
   is no server, no agent, no model, and nothing a visitor types goes
   anywhere. A hosted roost with live agents is a different thing -- a
   shell for strangers on a machine someone pays for -- and is not this.
2. **It says so.** Every page carries a small mark, "demo", that says in
   full on the first page of a visit that the sessions are made up and
   nothing runs here, and links to roost. A message sent to a session is
   answered, in the conversation, by a line saying that it went nowhere.
   The terminal tab says it is not a terminal.
3. **The pages are roost's own.** They are what the server sent, as it
   sent them, recorded with a real browser from the instance the README's
   pictures are taken from (`docs/screenshots.md`): the same made-up
   sessions, conversations and files, and nothing of any machine roost
   runs on. What the pages ask the server for is answered from that
   recording by one small script (`tests/demo_shim.js`), which is the only
   thing added to them.
4. **Made by one command, from the published code.**
   `bash tests/demo_build.sh <folder>`, run in the scrubbed snapshot that
   is published, not in the development tree: the pages carry the source's
   comments, and the development tree's name this machine's sessions.
5. **Checked before it is published**, twice. The builder refuses if any
   file of the site has a session name, a folder under the real `~/src`,
   the machine's name, a real home path or the scratch folder it was made
   in. Then the site is opened from a plain file server that behaves as
   the host does -- under a sub-path, `/t` served from `t.html`, the query
   ignored -- and used as a visitor would, on a desktop and on a phone
   (`tests/demo_check.js`): no page may throw, and no request for the
   server's `api/` may reach the host.
6. **What can be done in it.** Open the dashboard and its cog; open each
   session; read, scroll and swipe; send a message; switch to the terminal
   tab and type; follow a path into the file viewer and its tree; make
   notes on a selection. What would change something on a real roost --
   start, stop, fork, rename, a new session -- answers "this is a demo".
7. **The terminal tab is a stand-in page**, not a recording of a terminal
   and not a terminal: it shows what the made-up session's program printed
   and answers a typed line as that stand-in does.
8. **Published as the public repository's pages**, from a branch of its
   own that holds only the site. Remade and republished when a page it
   shows changes, as the pictures are.

## Not in it

Sessions of the other harnesses beyond the ones in the fixture; pictures
pasted into a message; anything that needs the server to have changed
state between two requests, other than a sent message showing.

## Tests

`tests/demo_build.sh` is its own check (rules 4 and 5) and exits non-zero
on a leak, a page that throws, or a request that reached the host. It is
not in `tests/all.sh`: it stands up the README's instance.
