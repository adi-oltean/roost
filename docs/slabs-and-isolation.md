# Slabs and isolation

How sessions are kept from writing into each other's work, and how the
places they *should* share are described.

Names of actual projects are deliberately absent: the mechanism belongs in
this repo, the topology of one machine does not. The live grants live in
`~/.roost/workspace.json`, which is never committed.

## Why not the agent's own permissions

Both agents can express file permissions — Claude Code has
`permissions.allow`/`deny` and `additionalDirectories`, codex has its own
config. Neither is a boundary, for three reasons found by testing rather
than by reading documentation:

- **They govern tools, not processes.** A `grep` issued as a Bash command
  read a directory in the same minute that the Read tool refused to. Any
  script the agent launches opens files with the ordinary rights of the
  user; nothing in the harness is consulted.
- **They are per-vendor.** A rule written for one agent means nothing to the
  other, and a session's protection would depend on which agent happened to
  start it.
- **Grants come with writes.** `additionalDirectories` was measured to grant
  read *and* write, recursively. There is no read-only form of it, and a
  `deny` rule written to restore that distinction did not block a write in
  the working directory when tried.

One of those findings is reassuring and worth keeping: an agent cannot edit
its own permission settings — that is refused as self-modification. So the
weakness is not that agents can escalate. It is that the setting was never a
wall, so it does not matter how honestly it is obeyed.

**The principle this repo follows instead: implement mounts, not checks.** A
policy engine can be argued with, forgotten, or bypassed by a subprocess. A
filesystem mounted read-only cannot be written by anything — not the agent,
not a script it spawns, not a stray `git push`. It is also the same
mechanism whichever agent is running, which is the property the permission
files could not offer.

## The shape of the problem

Measured on the machine this was designed for, and the numbers are the
reason the design looks the way it does.

**Session paths are repositories, and some contain others.** Every session
runs in its own git repository, which makes the writable unit obvious. But
several of those repositories sit *inside another session's working tree* —
in one case a single tree contains four other session repositories, each
with its own remote.

This matters more than any setting: **that exposure exists today, with no
configuration change at all.** An agent working in the parent tree can write
into four sibling projects simply because they are beneath its working
directory. Cross-repo write isolation is not a new protection to add; it is
a hole to close.

**Shared directories are already in use, but undeclared.** Where projects
share, they do it by absolute path in an ordinary config key, or by
hand-written allow-lists in per-project agent settings. One such list
enumerates read-only git verbs — `log`, `show`, `diff`, `grep`, `ls-files`,
`blame` — to approximate "may read that repository". A read-only mount says
the same thing in one line, for any agent, with no verb list to keep current
as new subcommands appear.

**The declared graph is partly stale.** Of the paths named in config files,
three no longer exist; one config comments that it is a tombstone. Grants
generated mechanically from configs would encode dead edges, so the table is
worth writing by hand once and then maintaining.

**Sizes are lopsided.** One tree is over half the total; two directories
account for most of the rest. Anything resembling a quota has to be
per-slab, and a shared area of tens of gigabytes cannot be versioned by git
however much one might want the history.

### Frozen projects, and why activity cannot identify them

A finished project is still worth reading and should never be written again.
Binding it read-only everywhere — including in its own session — makes "we
don't work on that any more" something the filesystem enforces rather than
something everyone remembers. It costs nothing: a session that was not going
to write is not inconvenienced by being unable to.

The state has to be declared by a person. It cannot be inferred, and the
attempt is worth recording as a failure: two projects described by their
owner as abandoned had both been committed to within the previous three
weeks, and a sixty-day dormancy rule flagged neither. The repositories that
rule did flag were a different set entirely, none of them the ones that
mattered. Recency measures activity, not intent. So the state is declared by
hand, and the code never guesses it.

**Where that declaration lives matters, and the obvious answer is wrong.**
The first design put a marker file at each finished project's own root, on
the reasoning that the project's remote would carry it, so the fact would
survive the machine — while the map describing the machine was gitignored
and survived nothing.

That was right about the problem and wrong about the fix, for two reasons.
A finished project is very often an *archived* one, and writing a file into
an archive, then asking for a commit to record it, is precisely what an
archive exists to prevent: the declaration that a repository should never
change again cannot itself be a change to that repository. And the premise
dissolved anyway once the map moved into a private repository of its own,
which gave it the remote it had been missing.

So the map is the record, and nothing is written into the projects it
describes. A directory inside a frozen project is frozen with it. The
validator's remaining job is internal consistency — a session marked frozen
must appear in the frozen list — rather than reconciling two sources that
should never have been two.

## Phase 1 — write isolation

`bwrap` is already present on the target machine and unprivileged user
namespaces work there, so this needs no daemon, no image, no root, and
nothing installed.

Wrap the session's launch:

```sh
bwrap --dev-bind / / \
      --ro-bind "$SRC"            "$SRC" \
      --bind    "$SRC/$SESSION"   "$SRC/$SESSION" \
      --ro-bind "$SRC/$SESSION/$NESTED" "$SRC/$SESSION/$NESTED" \
      -- bash -lc "cd $SRC/$SESSION && $AGENT"
```

Read the whole source tree, write only this session's own repository. Later
binds override earlier ones, which is what makes the third line work: a
repository nested inside this one is punched back out read-only, so a parent
project cannot quietly rewrite a child that has its own remote.

What makes it worth doing first is how little it disturbs:

- **Paths do not change.** A repository is at the same absolute path inside
  the sandbox as outside, so no project's config, script, or virtualenv
  needs to know this happened, and neither does the dashboard.
- **The agent's own state stays shared and writable**, so credentials keep
  working and the transcripts the dashboard renders stay where it can read
  them. This is the integration cost that makes a container-per-agent design
  a multi-day project instead of an afternoon: every container needs
  credentials, and a transcript the dashboard cannot see is a session it
  cannot show.
- **A refused write is honest.** It fails with `EROFS`, which the agent
  reports, rather than succeeding against a repository nobody meant to
  touch.
- **It is reversible.** Remove the wrapper and everything is as before.

### What this does not do

Worth stating so it is not oversold. It is a boundary against mistakes and
runaway automation, which is the actual risk; it has not been tested against
an agent deliberately trying to escape. It does nothing about the network —
an agent with a socket can still fetch and send whatever it likes. And it
confines the filesystem only: CPU, memory and disk are shared as before.

## Phase 2 — slabs

> **A note on the word.** roost has used *slot* since well before this work
> for a message waiting to be delivered between sessions. The shared data
> areas here are a different thing, so they have their own word: a **slab**.
> Slots carry messages; slabs hold shared data.

A slab is a directory with one owner and a set of grants. Phase 1 needs no
slabs at all — the writable area is just the session's own repository — so
slabs are added only where a real dependency exists, and each one costs one
more bind.

### Two kinds, and why they must not be one

The temptation is a single "shared" directory. Measuring one in the wild
showed why that fails: a directory holding coordination documents also held
tens of gigabytes of computational output — compressed run archives, solver
dumps, binary panels — in the same tree. Documents want history, review and
a remote. Run output wants space, expiry and no history at all. Fusing them
means either committing gigabytes or leaving the documents unversioned.

So:

- **Versioned slabs** hold small, durable, reviewable text. Backed by a bare
  git repository: writers push to it, readers fetch from it, and no two
  sessions ever share a working tree. A remote elsewhere is then just
  another remote, per slab, optional.
- **Volatile slabs** hold everything large or regenerable. Immutable
  timestamped directories with a `latest` symlink, plus a retention policy.
  Readers resolve the symlink once and see a consistent snapshot; writers
  never mutate a published one. No daemon, no index, no locking.

### A cache is only a cache if it can be rebuilt

A volatile slab is cheap to lose only when something records how to recreate
it. Before classifying a directory as a cache, check the claim: in the case
examined, the belief was that it held downloadable source documents, and
measurement found those were under two percent of it. The rest was output
that could only be recreated by re-running the work that produced it. That
is not a cache; it is a result store, and it needs backup rather than a
retention policy.

The test is whether a manifest exists recording where each item came from.
Where one does, the slab can expire freely. Where none does, expiry is data
loss with extra steps.

### One writer, and how to keep one when several must contribute

Each slab has one writer and any number of readers. The interesting case is
the one that looks like it breaks the rule: several sessions fetching
material from outside and adding it to a shared local store, which one
session then indexes for everybody.

That does not need many writers on one directory. It needs a **dropbox**:
contributors write to an inbox, an ingesting session moves material into the
store, and the store keeps its single writer. The inbox is safe to share
because every write creates a new file rather than modifying an existing
one, so contributors cannot overwrite each other. In mount terms,
contributors get `rw` on the inbox and `r` on the store.

Where an item has a natural stable identifier — the identifier the outside
world already gave it — make that the directory name. Two sessions
contributing the same item then write identical bytes, which is idempotent
rather than a conflict, and the question "where did this come from" is
answerable from the path.

### Fetched and made are not the same thing

A slab must not mix them, because their recovery stories are opposite.

**Fetched** material can be got again. Ignore the heavy original and commit
the *shortened* form — the extracted text, the metadata, the manifest saying
where it came from. The index then rebuilds on a new machine without
re-fetching anything, and the originals stream back in over time. The
shortened form is usually a few percent of the bytes and carries nearly all
of the searchable value.

**Made** material has no other copy. Its sources are tracked, it is backed
up, and it is never subject to a retention policy. A directory of run output
that can only be recreated by re-running the work belongs here, not in a
cache — deleting it is data loss however much it looks like scratch.

The test for the first category is whether provenance exists *and is
committed*. Provenance sitting only on the disk that also holds the
originals protects nothing: the machine that loses one loses both.

### Ask the repository that owns the path

Worth recording because it produced a confident, wrong finding during this
survey. Git does not descend into a nested repository, so asking a parent
about a path owned by a child reports it as untracked — which read as "this
cache has no provenance committed anywhere" when in fact its own repository
tracked several hundred files of exactly that. In a tree where session
repositories nest inside one another, every tracked-or-ignored question has
to be put to the repository that actually owns the path.

### Grants

One declarative file, read by the session launcher, which turns it into bind
flags:

```json
{
  "slabs": {
    "<name>": {"path": "...", "kind": "git|blob", "writer": "<session>"}
  },
  "grants": {
    "<session>": {"<slab>": "r|rw"}
  }
}
```

Nothing checks a permission at runtime. The mount is either writable or it
is not, which is the whole point: there is no code path in which a grant is
consulted and could be got wrong.

## A hazard this survey found, unrelated to slabs but worth recording

Large generated directories are frequently *untracked but not ignored* —
the state in which `git add -A` tries to commit all of them. One such
directory held 145,000 files and tens of gigabytes, with a few hundred of
its files already committed, and no ignore rule anywhere. The same shape
turned up three times in one day in unrelated places.

Whatever else is decided, every volatile slab needs an ignore rule in the
repository that contains it, written when the slab is created rather than
after the first accidental commit.

## Open questions

- Whether the agent's own state stays shared (simple, and the dashboard
  keeps working) or is isolated per session (stronger, and then the
  transcripts need their own read-only slab so the dashboard can still
  render them). Phase 1 assumes shared.
- Whether network isolation belongs in the same wrapper or is left alone.
- Quotas: per-slab, and enforced how, given the volume involved.
- Whether a result store large enough to matter should be backed up
  somewhere other than the machine that produced it.
