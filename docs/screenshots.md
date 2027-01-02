# Screenshots — the spec

The README shows what roost looks like. Those pictures are published, so
where they come from matters more than how they look. Changes to them, or
to how they are made, are checked against this file.

## Rules

1. **Never from the machine roost runs on.** Every picture is taken from
   the disposable instance the tests use: a throwaway server, a scratch
   home, stand-in agent programs. No picture is ever taken of the live
   dashboard, a live session's page or a live terminal -- not cropped, not
   blurred, not "just this once".
2. **Everything in a picture is made up, and written down here.** The
   session names, folders, repositories, conversations and file contents
   come from one fixture (`tests/readme_shots.sh`), and are the ones
   listed below. A picture shows nothing that fixture did not put there.
3. **Made by one command, the same every time.**
   `bash tests/readme_shots.sh` writes the pictures into `docs/img/`,
   replacing what is there. Sizes, device and theme are fixed in the
   script, so a picture changes only when roost does.
4. **Checked before they are committed.** The script ends by reading back
   what each page showed as text and refusing if any of it is a session
   name, a folder under the real `~/src`, the machine's or tailnet's name,
   or a real home path. The publishing scan (names, hostnames) runs over
   the tree as before; pictures are binary, so this check is what covers
   them.
5. **Few, and each earns its place.** A picture is in the README only if
   it shows something a sentence does not, and nothing is shown twice: a
   page that an animation shows has no still as well.
6. **Small, and cut to what it shows.** A still is the part of the page it
   is about, not a whole window with the empty part of it: the dashboard
   on a tall window was half black. PNG, under 400 KB. They are in the
   repository, and every clone carries them.
7. **Remade when the page they show changes.** A commit that changes how
   the dashboard or a session page looks runs the command and commits the
   result with it. A picture that no longer matches the page is a defect.

## The fixture

| what | made-up value |
|---|---|
| sessions (Claude Code) | `atlas`, `orbit`, `ledger` |
| sessions (codex) | `atlas-cx`, `quill` |
| a session of another harness | `orbit-gk` (Grok Build) |
| their folders | `~/src/atlas`, `~/src/orbit`, `~/src/ledger`, `~/src/quill` |
| states shown | one working, one idle, one waiting on a question, one waiting on a job, one stopped |
| a conversation | a short exchange about a made-up function, with a table, a code block and file paths that link |
| files in `~/src/atlas` | `docs/design.md`, `docs/queue.md`, `client/upload.py`, `tests/test_retry.py`, a few lines each |
| a goal | "Keep the test suite green until the release is cut" |
| the terminal of `atlas` | a stand-in program: the last exchange of the conversation, a test run with two failures, and on a typed line one with six passes |
| GitHub sources | the fake ones the tests already use (`acme`, `me`) |

## The pictures

| file | what it shows | size |
|---|---|---|
| `harnesses.png` | the cog's Harnesses section: the agent programs, their switches and beta marks | that section, at most 1000 wide |

## The animations

A still does not show that a session has a web view and a terminal one tab
apart, that a sweep follows the finger, that a path is a link, or what
selecting a passage offers. Six short animations do, made by the same
command from the same fixture, under the same rules.

| file | what it shows | size |
|---|---|---|
| `modes-desktop.gif` | the README's first picture: the dashboard, a session opened to its web view, switched to its terminal tab, a line typed there and answered, and switched back | 900 wide |
| `swipe-phone.gif` | a phone: a sweep across a session's web view brings the next session in under the finger, and it opens with its conversation there | 360 wide |
| `scroll-phone.gif` | a phone: the dashboard, a tap on a card for its actions, the session opened and its conversation scrolled | 360 wide |
| `files-desktop.gif` | a path in an answer is a link: clicked, the file opens in the viewer in a window of its own, with the tree of its folder, and another file is picked from the tree | 900 wide |
| `notes-conversation.gif` | notes on a conversation: a passage is selected and **Expand** chosen, another selected and a question asked of it, and both go to the agent as one message | 900 wide |
| `notes-file.gif` | the same on a file: a passage selected and explained, another marked to fix, sent to the session that works in the folder | 900 wide |

8. **Real input, recorded as it happens.** The finger, the wheel, the
   mouse and the keyboard are the browser's own events, sent a step at a
   time as a person's would be -- text is selected by pressing at its
   start and dragging to its end, and typed a few letters at a time -- and
   each frame is a screenshot of the page between steps. Nothing is drawn
   over the page except a dot where the finger or the pointer is, which a
   screenshot does not otherwise show.
9. **Short and light.** At most 12 seconds, 10 frames a second, 256
   colours, and 3 MB each. Only what changed between frames is stored.
10. **No tool the repository does not carry.** There is no ffmpeg or
    ImageMagick to rely on: the frames are PNGs the browser wrote, and
    `tests/gif.js` turns them into a GIF with what Node has alone.

The terminal tab is shown on a desktop only: in a headless browser at a
phone's pixel ratio the terminal draws at the wrong scale (seen while
testing). What it shows is the real path -- a terminal service of the
fixture's own in its scratch home, dtach, the relay -- with a stand-in
program at the end of it, which says "stand-in agent" on its first line,
prints a made-up screen and answers a typed line with a made-up test run.

Still to add (asked for, not made yet): the dashboard on a phone, a sweep
left and right across a row to pick between the sessions that share a
folder.

## In the README

`modes-desktop.gif` under the opening paragraph; then the two phone
animations side by side, the file and note animations, and the harnesses
still. Quick start comes after the pictures. Each has alt text saying what
it shows.

## Tests

`tests/readme_shots.sh` is its own check (rule 4) and exits non-zero when
a picture is missing, over its size or its length, or shows a name it
should not. Each animation is read back by the browser, every frame of it,
and its last frame compared with the page's last screenshot: an encoder
that wrote something a browser cannot play, or plays wrongly, fails there.
It is not in `tests/all.sh`: it writes into `docs/img/`.

How the cards come by their states: the fixture's sessions are stand-ins
that are not running, so the dashboard's listing is the server's own with
each card's state filled in by the script, and the line above a session's
message box likewise. For the same reason the list of sessions a note can
go to, the session a file's notes are offered to, and the answer to a
send are the script's. The conversations, the goal, the files, the links
and the pages are the server's, from the fixture's transcripts and
folders.
