#!/usr/bin/env python3
"""Check workspace.json against the filesystem it describes.

A mapping that has drifted is worse than none: it reads as authority while
naming paths that moved, repositories that are no longer repositories, and
grants to things that were deleted. This reads the declarations and confirms
each one against the disk.

It checks, and does not guess. Declared state -- which projects are frozen,
who writes a shared store -- is a person's call and is never inferred here;
the most this can say about it is that the path it names still exists.

    python3 src/check-workspace.py [path/to/workspace.json]

Exit status is 0 when every declaration holds, 1 otherwise, so it can gate a
commit.
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent   # the repo's top


def is_repo(p):
    return (p / ".git").exists()


def load(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        raise SystemExit("no %s -- copy workspace.example.json and fill it in"
                         % path.name)
    except json.JSONDecodeError as e:
        raise SystemExit("%s does not parse: %s" % (path.name, e))


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "workspace.json"
    d = load(path)
    src = Path(d["src"]).expanduser()
    if not src.is_dir():
        raise SystemExit("src %s does not exist" % src)

    problems = []

    def check(cond, msg):
        if not cond:
            problems.append(msg)
        return cond

    # -- sessions ----------------------------------------------------------
    sessions = d.get("sessions") or []
    print("sessions (%d)" % len(sessions))
    known = set()
    for s in sessions:
        p = src / s["path"]
        known.add(s["path"])
        if not check(p.is_dir(), "session path missing: %s" % s["path"]):
            print("  %-34s MISSING" % s["path"][:34])
            continue
        repo = is_repo(p)
        check(repo, "session is not its own repo: %s" % s["path"])
        print("  %-34s %-6s %s" % (s["path"][:34], s.get("state", "?"),
                                   "repo" if repo else "NOT A REPO"))

    # -- nesting -----------------------------------------------------------
    print("\nnested repositories re-bound read-only")
    for parent, kids in (d.get("nested") or {}).items():
        if parent.startswith("_"):
            continue
        check((src / parent).is_dir(), "nested parent missing: %s" % parent)
        for k in kids:
            kp = src / k
            ok = kp.is_dir() and is_repo(kp)
            check(ok, "nested child is not a repo: %s" % k)
            check(k.startswith(parent + "/"),
                  "%s is not actually inside %s" % (k, parent))
            print("  %-22s -> %-38s %s" % (parent[:22], k[:38],
                                           "repo" if ok else "NOT A REPO"))

    # -- frozen ------------------------------------------------------------
    # This file is the record. An earlier design put a marker inside each
    # finished project instead, on the grounds that the map was gitignored
    # and so survived nothing; the map now has a remote of its own, and a
    # finished project is frequently an archived one that should never be
    # written to again. Nothing is written into the projects themselves.
    print("\nfrozen (read-only for everyone, their own session included)")
    declared = {p for p in (d.get("frozen") or {}) if not p.startswith("_")}
    for p in sorted(declared):
        ok = (src / p).exists()
        check(ok, "frozen path missing: %s" % p)
        why = str((d.get("frozen") or {}).get(p, ""))
        print("  %-30s %-8s %s" % (p[:30], "exists" if ok else "MISSING",
                                   why[:36]))

    # The two places a project's state is written must agree with each other.
    for s in sessions:
        if s.get("state") == "frozen" and s["path"] not in declared:
            problems.append("session %s has state frozen but is absent from "
                            "the frozen list" % s["path"])

    # -- slabs -------------------------------------------------------------
    print("\nslabs")
    shared = {k: v for k, v in (d.get("slabs") or {}).items()
              if not k.startswith("_")}
    for name, s in shared.items():
        p = src / s["path"]
        ok = p.exists()
        check(ok, "slab path missing: %s (%s)" % (name, s["path"]))
        # A store with several writers and no deposit route is the shape the
        # protocol exists to avoid; say so rather than silently accepting it.
        if isinstance(s.get("writers"), list) and len(s["writers"]) > 1 \
                and s.get("kind") != "dropbox":
            problems.append("%s has %d writers but is not a dropbox -- "
                            "contributors should deposit, not write directly"
                            % (name, len(s["writers"])))
        print("  %-22s %-8s %-9s %s" % (name[:22], s.get("kind", "?"),
                                        "exists" if ok else "MISSING",
                                        s["path"][:34]))

    # -- grants ------------------------------------------------------------
    print("\ngrants")
    for sess, g in (d.get("grants") or {}).items():
        if sess.startswith("_"):
            continue
        check(sess in known, "grant from an unknown session: %s" % sess)
        for target, mode in g.items():
            if target.startswith("_"):
                continue
            if target in shared:
                where = "slab"
            else:
                where = "exists" if (src / target).exists() else "MISSING"
                check(where == "exists",
                      "grant target missing: %s -> %s" % (sess, target))
            if isinstance(mode, str) and mode not in ("r", "rw"):
                problems.append("%s -> %s has mode %r, expected r or rw"
                                % (sess, target, mode))
            print("  %-12s %-28s %-4s %s" % (sess[:12], target[:28],
                                             str(mode)[:4], where))

    # -- stale -------------------------------------------------------------
    stale = {k: v for k, v in (d.get("_stale") or {}).items()
             if not k.startswith("_")}
    if stale:
        print("\nstale, deliberately excluded")
        for k in stale:
            back = (src / k).exists()
            if back:
                problems.append("%s was listed stale but exists again" % k)
            print("  %-30s %s" % (k[:30],
                                  "REAPPEARED -- revisit" if back
                                  else "still absent"))

    print()
    if problems:
        print("%d problem(s):" % len(problems))
        for p in problems:
            print("  - %s" % p)
        return 1
    print("every declaration in %s holds" % path.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
