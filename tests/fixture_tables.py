"""Prose and tables, as a document and as a codex answer, for the screenshots.

Run: python3 tests/fixture_tables.py <home> <demo dir> <session cwd>
"""
import json
import sys
from pathlib import Path

home, demo, cwd = (Path(a) for a in sys.argv[1:4])
MD = """# Results

A paragraph of prose, long enough to fill the reading column from one side
to the other, so the table beneath it can be compared against its edges.

| check | result | time |
|---|---|---|
| parse | {green} passed | 0.4s |
| prove | {red} failed | 12.1s |

And a wide one, which has more to say than the column has room for.

| stage | input | output | notes |
|---|---|---|---|
| fetch | the list of every repository on the machine | a folder per repository | slow on the first run, quick after |
| build | each folder in turn, newest first | one artefact per folder | skips a folder with nothing changed |

A closing paragraph after the tables.
"""
(demo / "t.md").write_text(MD)

d = home / ".codex" / "sessions" / "2026" / "10" / "07"
d.mkdir(parents=True, exist_ok=True)
rows = [
    {"timestamp": "2026-10-07T10:00:00Z", "type": "session_meta",
     "payload": {"id": "0000-tables", "cwd": str(cwd.resolve())}},
    {"timestamp": "2026-10-07T10:00:01Z", "type": "response_item",
     "payload": {"type": "message", "role": "user",
                 "content": [{"type": "input_text", "text": "how did the checks go?"}]}},
    {"timestamp": "2026-10-07T10:00:05Z", "type": "response_item",
     "payload": {"type": "message", "role": "assistant",
                 "content": [{"type": "output_text", "text": MD.replace("{green} ", "").replace("{red} ", "")}]}},
]
(d / "rollout-2026-10-07T10-00-00-0000-tables.jsonl").write_text(
    "".join(json.dumps(r) + "\n" for r in rows))
