# Health — the spec

What roost measures about itself, so that a slow, starved or crash-looping
server is seen on the dashboard and not first by whoever is using it.
Changes to the monitoring are checked against this file.

## Rules

1. **It costs next to nothing, and that is measured.** One line a minute.
   No measurement reads a transcript, walks a directory tree, takes a lock
   a request takes, or runs a subprocess. The whole of it stays under
   0.1% of a core and 1 MB of memory; a test holds it to that.
2. **Counters, not samples.** What a request costs is added to a counter
   as it finishes (two clock reads and a dictionary update). Nothing looks
   at other threads' stacks: sampling them from outside the interpreter
   crashed the live server three times in a row.
3. **A measurement never breaks the thing measured.** Every part of it is
   inside its own try; a failure writes nothing and is not retried in a
   loop.
4. **Numbers first, opinions after.** The file holds what was measured. What
   counts as unhealthy is decided where it is shown, from thresholds
   written in this spec, so they can be changed without losing history.
5. **Private, bounded, local.** `~/.roost/health.jsonl`, mode 0600, rotated
   at 2 MB (one `.old` kept: about two weeks). Nothing leaves the machine.
   No session's text and no file's path is in it -- routes, sizes, and the
   card names the dashboard already shows.

## What is measured

One JSON line a minute, written by one thread (`_health_loop`):

| field | what | how it is got | cost |
|---|---|---|---|
| `t`, `up` | when; seconds since this start | clock | none |
| `lag_ms` | how late a 1 s sleep woke, the worst this minute. Catches a process that is stuck; it does **not** catch one that is overloaded -- it read 6 ms through a minute of 20-second requests. Requests over 1 s is the number for that | the health thread's own sleep | none |
| `cpu` | the process's CPU this minute, as a share of one core | `os.times()` | one call |
| `rss_mb` | memory in use | `/proc/self/statm` | one small read |
| `threads` | live threads | `threading.active_count()` | one call |
| `req` | requests finished this minute | counter | -- |
| `slow` | of those, how many took over 1 s | counter | -- |
| `routes` | the five routes that used most time: count, total ms, worst ms, and the CPU ms their own threads used -- time against CPU says whether a slow request was working or waiting | counters kept by route; `time.thread_time()` at each end | a sort of <40 items |
| `bg` | CPU each background loop used this minute | `time.thread_time()` around each tick | two calls a tick |
| `conv_mb`, `conv_n` | conversations held parsed in memory: their source size, how many | the cache's own bookkeeping, summed | a sum of <50 numbers |
| `tx_mb`, `tx_n` | transcripts on disk, codex and Claude: size, count | **once every 30 minutes**, by the one loop that already lists them; carried forward between | a stat per file, 48 times a day |

**Per session**, in a `sessions` line written with the transcript totals,
every 30 minutes -- for each running session, by its card name:

| field | what | how it is got |
|---|---|---|
| `tx_mb` | its transcript's size on disk | one `stat` of the file roost already knows |
| `rss_mb` | the memory of its agent process and that process's children | `/proc/<pid>/statm`, summed over the process tree roost already tracks for it |
| `conv_mb` | its share of the conversations roost holds parsed in memory | the cache's bookkeeping |

So a session whose transcript has grown past what roost reads well (hundreds
of megabytes), or whose agent is holding gigabytes, is on a list instead of
being found by its page going slow. Forty sessions is forty stats and a few
hundred small reads, twice an hour.

A **route** is the path up to its first `?`, with a trailing name or id cut
(`/api/goal`, `/t`, `/term`), so the set is small and holds nothing private.
A terminal's relay is counted when it opens, not for as long as it is open.

Separately, in the same file:

- **A `start` line** when the server starts: its pid.
- **A `stop` line** when it is stopped on purpose (SIGTERM: a deploy, a
  restart). A start with no stop -- and no minute's line after one -- before
  it means the server before it died: a crash. Nothing outside the server
  has to write anything.
- **A `slow` line** for any single request over 5 s: route and milliseconds.
  At most 20 a minute.

## What it says

`GET /api/health` -- the last hour, summed, and the state of each check:

| check | amber | red |
|---|---|---|
| lag, worst in the last 10 minutes | over 250 ms | over 1 s |
| CPU, mean over the last 10 minutes | over 50% of a core | over 100% |
| memory | over 1.5 GB | over 3 GB |
| slow requests, last 10 minutes | over 5 | over 30 |
| starts in the last hour | 3 or more | 6 or more |
| of those, after a crash | 1 or more | 3 or more -- a crash loop |
| a session's transcript | over 200 MB | over 1 GB |
| a session's agent memory | over 2 GB | over 6 GB |

The dashboard's cog shows one line -- the worst state and its number -- and
opens to the table, below the agents and the switches: the measurements
are a long list, and what the cog is opened for is above them. The cog itself is tinted when anything is red, so it is
seen without opening it. Read when the cog is opened and with the
dashboard's own refresh; never on a timer of its own.

## The machine

Not measured every minute: it is not what runs short. Checked by hand on
2026-12-26 (`tmp/ra/wslsize.sh`): 64 cores, 128 GB, 14 GB in use, no CPU,
memory or I/O pressure, no out-of-memory kills in 17 days up, half the disk
free; `.wslconfig` sets no limits. What is short is the one core a Python
server can use at a time: `src/server.py` averaged 119% of a core over its
life while the machine sat 90% idle. More machine does not help; less work
per request does. `/api/health` carries the load average and available
memory as two numbers for context, read once a minute from `/proc`.

## Not in it

- Timing as the phone sees it (how long a page took to arrive there).
- Whether a session is hung (says it is working and writes nothing). Its
  own spec when it is built; the sizes above are the part that is cheap.
- Alerts that go anywhere but the dashboard.

## Tests

`tests/health_unit.py`: the counters and the minute's line from made-up
requests; the thresholds; rotation; that a failing measurement writes
nothing and stops nothing; and the cost -- a minute's bookkeeping for 10 000
requests under 50 ms of CPU. `tests/test.sh`: `/api/health` on a
disposable server, and that a start is recorded. `tests/browser.js`: the
cog's line.
