"""Numbered lists in the web view keep their numbers.

A numbered list with a blank line between its items -- the notes message
roost itself sends, and how agents often space a long list -- was drawn as a
list per item, every one "1.". A list cut by a code block started again at
1 after it.
Run: python3 tests/mdlist_unit.py
"""
import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


def shape(html):
    """Each list as (start, number of items)."""
    return [(int(s or 1), body.count("<li>"))
            for s, body in re.findall(r'<ol(?: start="(\d+)")?>(.*?)</ol>', html, re.S)]


# What the notes send: items apart, each note indented under its passage.
notes = ("Notes on the conversation above -- please deal with each:\n\n"
         "1. Question about: “A”\n   elaborate this\n\n"
         "2. Fix this: “B”\n   is this fixed\n\n"
         "3. Expand on this: “C”\n")
h = m.md_html(notes)
check("a spaced-out numbered list is one list of three", shape(h), [(1, 3)])
check("a note stays with its item", "elaborate this" in h.split("<li>")[1], True)
check("tight lists are unchanged", shape(m.md_html("1. a\n2. b\n3. c\n")), [(1, 3)])
check("a list cut by code goes on at its own number",
      shape(m.md_html("1. a\n2. b\n\n```\nx\n```\n\n3. c\n4. d\n")), [(1, 2), (3, 2)])
check("an indented paragraph after a blank line belongs to the item",
      m.md_html("1. first\n\n   more of the first\n\n2. second\n").count("<li>"), 2)
check("a bullet list is not merged into a numbered one",
      len(re.findall(r"<(?:ol|ul)", m.md_html("1. a\n\n- b\n"))), 2)
# A table and a formula inside an item, indented under it after a blank
# line: blocks of the item, not text run into its sentence.
inner = ("11. **Can we prioritize?** Yes. The order should be:\n\n"
         "    | Priority | Outcome |\n    |---|---|\n    | First | Correct mission |\n\n"
         "12. **The plan?** The target is:\n\n"
         "    \\[ W_{in} \\subseteq W_{out} \\]\n\n"
         "    Inside the inner set, a policy.\n")
h = m.md_html(inner)
li = re.findall(r"<li>(.*?)</li>", h, re.S)
check("still one list, numbered from 11", shape(h), [(11, 2)])
check("an indented table inside an item is a table", "<table>" in (li[0] if li else ""), True)
check("and none of its pipes are left as text", "|---|" in h, False)
check("an indented formula inside an item is display maths", '<div class="math">' in (li[1] if len(li) > 1 else ""), True)
check("the paragraph after it stays with the item", "Inside the inner set" in (li[1] if len(li) > 1 else ""), True)
# Display maths in the middle of a sentence, as agents write it.
mid = m.md_html("the hull already satisfies \\[ \\operatorname{conv}(S)=S. \\] So ordinary convexification fails.")
check("a \\[ ... \\] mid-sentence is display maths", '<span class="math">\\[ \\operatorname{conv}(S)=S. \\]</span>' in mid, True)
check("and the sentence goes on after it", mid.rstrip("</p>").endswith("fails."), True)
print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)
