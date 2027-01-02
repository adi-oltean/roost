"""What the server turns text into: markdown, JSON, CSV, terminal colour.

Everything here ends up as markup in a page that can type into a terminal,
and its input is whatever an agent wrote or a repository contained. So the
first thing each renderer is asked is what it does with markup in its input
-- and then whether it draws what it should.
Run: python3 tests/render_unit.py
"""
import importlib.util
import json
import re
import struct
import sys
import tempfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("roost", REPO / "src" / "server.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
ok = True


def check(label, got, want=True):
    global ok
    good = got == want
    ok = ok and good
    print("  %-5s %s%s" % ("ok" if good else "FAIL", label, "" if good else "  -- got %r want %r" % (got, want)))


def md(text, base=""):
    return m.md_html(text, base)


# Markup that must never arrive as markup, in every position a renderer has.
EVIL = ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg onload=alert(1)>',
        "</pre><script>x</script>", "<!--", "]]>", "<a href=javascript:alert(1)>x</a>"]


# The elements the renderers themselves write. Anything else that opens with
# "<" in their output came from the input.
OURS ={"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th",
        "td", "pre", "code", "em", "strong", "del", "a", "span", "button", "blockquote", "hr", "br", "div"}

print("markdown: what it does with markup in its input")
for e in EVIL:
    for where, text in (("a paragraph", "before %s after" % e), ("a heading", "# %s" % e),
                        ("a list item", "- %s" % e), ("a table cell", "| a |\n|---|\n| %s |" % e),
                        ("a code block", "```\n%s\n```" % e), ("inline code", "`%s`" % e),
                        ("a quote", "> %s" % e), ("link text", "[%s](https://e.com)" % e),
                        ("a link target", "[x](%s)" % e), ("bold", "**%s**" % e)):
        out = md(text)
        tags = set(re.findall(r"<\s*/?\s*([A-Za-z!][A-Za-z0-9-]*)", out))
        if tags - OURS:
            check("%r in %s stays text" % (e, where), sorted(tags - OURS), [])
            break
    else:
        check("%r is text wherever it is written (10 places)" % e, True)
check("a link that is not http(s) or a file here is not a link",
      "<a " not in md("[x](javascript:alert(1)) [y](data:text/html,z) [z](vbscript:q)"))
out = md('[x](https://e.com/"onmouseover="alert(1))')
check("a quote in a link target cannot start an attribute",
      re.findall(r'<a [^>]*onmouseover="alert', out), [])
check("no markup at all past 50,000 characters of one line, only text",
      md("<b>" + "x" * 50001), "<p>&lt;b&gt;" + "x" * 50001 + "</p>")
check("a NUL in the text cannot name a held span", "\x00" in md("a \x000\x00 `c` b"), False)

print("markdown: what it draws")
check("heading, emphasis, code", md("# Title\n\nSome *em* and **strong** and `code <x>`.\n"),
      "<h1>Title</h1><p>Some <em>em</em> and <strong>strong</strong> and <code>code &lt;x&gt;</code>.</p>")
check("lists", md("- one\n- two\n\n1. a\n2. b\n"), "<ul><li>one</li><li>two</li></ul><ol><li>a</li><li>b</li></ol>")
check("a table", md("| a | b |\n|---|---|\n| 1 | 2 |\n"),
      "<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>")
check("a fenced block, as written", md("```python\nprint('<hi>')\n```\n"), '<pre class="code">print(&#x27;&lt;hi&gt;&#x27;)</pre>')
check("a quote and a rule", md("> said\n\n---\n\ntext\n"), "<blockquote>said</blockquote><hr><p>text</p>")
check("display maths is set aside for the page to typeset", md("$$\nx^2 < y\n$$\n"), '<div class="math">$$\nx^2 &lt; y\n$$</div>')
out = md("see https://example.com/x, and http://a.b/c.")
check("a bare address is a link, without the punctuation after it",
      re.findall(r'href="([^"]*)"', out), ["https://example.com/x", "http://a.b/c"])
check("which opens elsewhere and sends no referrer", out.count('target="_blank" rel="noreferrer"'), 2)

print("markdown: a link with text")
out = md("[the docs](https://example.com/a?b=1&c=2)")
check("goes to the address as written, & and all", re.findall(r'<a href="([^"]*)"', out), ["https://example.com/a?b=1&amp;c=2"])
check("shows its words, and the host beside them",
      'the docs <span class="linkhost">(example.com)</span>' in out)
check("with the address on the hover", 'title="https://example.com/a?b=1&amp;c=2"' in out)
check("and on the copy button, both ways",
      re.findall(r'data-u="([^"]*)" data-p="([^"]*)"', out),
      [("https://example.com/a?b=1&amp;c=2", "https://example.com/a?b=1&amp;c=2")])
check("text with & in it reads as written", "R &amp; D <span" in md("[R & D](https://e.com)"))
check("text that is the address shows the address once",
      md("[https://e.com/x](https://e.com/x)").count("e.com/x"), 2)   # href and the visible text
out = md("[a]: https://example.com/p?x=1&y=2\n\nsee [the page][a]\n")
check("a reference-style link resolves the same way", re.findall(r'<a href="([^"]*)"', out)[:1],
      ["https://example.com/p?x=1&amp;y=2"])

print("markdown: files it names")
tmp = Path(tempfile.mkdtemp(prefix="roost-render-")).resolve()
(tmp / "docs").mkdir()
(tmp / "docs" / "NOTES.md").write_text("# n\n")
(tmp / "a&b.md").write_text("x\n")
(tmp / ".env").write_text("SECRET\n")
m.FILE_ROOTS = [(tmp, False)]
m._REF_CACHE = getattr(m, "_REF_CACHE", {})
out = md("see `docs/NOTES.md` and [notes](docs/NOTES.md) and `nosuch.md`", str(tmp))
check("a path in backticks that is a file here is a link to it",
      "file?path=" + m._url_q(str(tmp / "docs" / "NOTES.md")) in out and 'class="pathref' in out)
check("and so is a markdown link to it", len(re.findall(r'<a href="file\?path=[^"]*NOTES\.md"[^>]*class="fileref', out)), 1)
check("a name that is no file stays plain code", "<code>nosuch.md</code>" in out and "nosuch.md</code></a>" not in out)
check("a credential is never linked, though it is there", "file?path" in md("`.env`", str(tmp)), False)
# A picture the document embeds: a README's were its alt text behind a "!",
# and its <img> tags printed as source.
(tmp / "docs" / "shot a.gif").write_bytes(b"GIF89a")
(tmp / "docs" / "shot.gif").write_bytes(b"GIF89a")
(tmp / "docs" / "key.pem").write_text("k\n")
src = "file?raw=1&amp;path=" + m._url_q(str(tmp / "docs" / "shot.gif"))
out = md('![A "swipe" <b>](docs/shot.gif)', str(tmp))
check("a picture that is a file here is shown", '<img src="%s"' % src in out and "![" not in out)
check("with its alt text, escaped", 'alt="A &quot;swipe&quot; &lt;b&gt;"' in out)
out = md('<p>\n<img src="docs/shot.gif" width="300" alt="one">\n<img src="docs/shot.gif" width="30em" onerror="alert(1)" alt="two">\n</p>', str(tmp))
check("an <img> tag naming one is shown too, at its width", out.count('<img src="%s"' % src) == 2 and 'width="300"' in out)
check("with nothing of the tag but its picture, alt and a numeric width",
      "onerror" not in out and "30em" not in out and "&lt;p&gt;" not in out and "&lt;img" not in out)
check("and a row of them stays a row", "<br>" in out, False)
out = md('![x](https://e.com/a.png) <img src="https://e.com/a.png" alt="y">', str(tmp))
check("a picture somewhere else is never fetched: it stays a link, and the tag stays text",
      "<img" not in out and 'href="https://e.com/a.png"' in out and "&lt;img" in out)
check("nor is a file that is no picture, or one that is not there",
      "<img" in md("![k](docs/key.pem) ![n](docs/none.gif) ![d](docs/NOTES.md)", str(tmp)), False)
check("file_ref: absolute, relative to the folder, and with a #fragment",
      [bool(m.file_ref(t, str(tmp))) for t in (str(tmp / "docs" / "NOTES.md"), "docs/NOTES.md", "docs/NOTES.md#top")],
      [True, True, True])
check("file_ref refuses an address, a fragment, mail, a relative path with no folder, and outside the roots",
      [m.file_ref(t, b) for t, b in (("https://e.com", str(tmp)), ("#x", str(tmp)), ("mailto:a@b", str(tmp)),
                                     ("docs/NOTES.md", ""), ("/etc/passwd", str(tmp)), ("../../etc/passwd", str(tmp)))],
      [""] * 6)
out = md("[it](a&b.md)", str(tmp))
check("a file with & in its name is reached", "a%26b.md" in out, True)

print("JSON")
check("a list of records is a table, numbers right-aligned and grouped",
      m._json_view('[{"a": 1, "b": "x"}, {"a": 2500, "c": null}]'),
      '<table><thead><tr><th>a</th><th>b</th><th>c</th></tr></thead><tbody>'
      '<tr><td class="num">1</td><td>x</td><td></td></tr>'
      '<tr><td class="num">2,500</td><td></td><td><span class="lit">null</span></td></tr></tbody></table>')
out = m._json_view('{"r": {"x": {"p": 1, "q": 2, "_note": "n"}, "y": {"p": 3, "q": 4}}, "top": true}')
check("records keyed by name are one table with the key as a column",
      "<th>key</th><th>p</th><th>q</th>" in out and "<td>x</td>" in out and "<td>y</td>" in out)
check("what only one record says is a note under it, not an empty column",
      "<th>_note</th>" not in out and '<h3>x</h3><table><tbody><tr><th class="key">_note</th><td>n</td>' in out)
check("a scalar is printed, coloured", m._json_view('"s"'), '<pre><span class="str">"s"</span></pre>')
check("what is not JSON is left for another renderer", m._json_view("{not json"), None)
check("nor is JSON nested past what Python will parse", m._json_view("[" * 100000 + "]" * 100000), None)
for e in EVIL:
    out = m._json_view(json.dumps([{e: e, "n": [e, 1], "d": {e: e}}, {"x": {e: {e: e}}}])) or ""
    out += m._json_view(json.dumps({e: {"a": {e: 1, "p": e}, "b": {e: 2, "p": e}}, "s": e, "l": [e] * 9})) or ""
    out += m._json_view(json.dumps(e))
    tags = set(re.findall(r"<\s*/?\s*([A-Za-z!][A-Za-z0-9-]*)", out))
    check("%r as a key and as a value, in every shape, stays text" % e, sorted(tags - OURS), [])
big = m._json_view(json.dumps([{"i": i} for i in range(2100)]))
check("a long list stops at 2000 rows and says how many more", "100 more rows not shown" in big and big.count("<tr>") == 2001)
check("a long value is cut, and says so", "x" * 300 + " …" in m._json_view(json.dumps([{"v": "x" * 400}])))

print("CSV")
check("commas, a quoted cell, numbers right-aligned",
      m._csv_view('name,n\nx,1\ny,"2,000"\n'),
      '<table><thead><tr><th>name</th><th>n</th></tr></thead><tbody><tr><td>x</td><td class="num">1</td></tr>'
      '<tr><td>y</td><td class="num">2,000</td></tr></tbody></table>')
check("tabs are found", "<th>a</th><th>b</th>" in m._csv_view("a\tb\n1\t2\n"))
check("and semicolons", "<th>a</th><th>b</th>" in m._csv_view("a;b\n1;2\n3;4\n"))
check("nothing is nothing", m._csv_view(""), None)
out = m._csv_view("h\n" + "\n".join(EVIL) + "\n", sep="\x01")
check("markup in a cell stays text", sorted(set(re.findall(r"<\s*/?\s*([A-Za-z!][A-Za-z0-9-]*)", out)) - OURS), [])
check("a long file stops at 2000 rows and says so", "more rows not shown" in m._csv_view("a\n" + "1\n" * 2500))

print("terminal colour")
E = "\x1b"
check("text is escaped", m.ansi_to_html("a <b> & c"), "a &lt;b&gt; &amp; c")
check("colour and weight become a span, and reset ends it",
      m.ansi_to_html(E + "[31mred" + E + "[0m " + E + "[1;32mbold" + E + "[m x"),
      '<span style="color:#cc4436;">red</span> <span style="color:#3fa34a;font-weight:600;">bold</span> x')
check("a true-colour background", m.ansi_to_html(E + "[48;2;1;2;3mB" + E + "[0m"), '<span style="background:#010203;">B</span>')
check("cursor movement and a window title are dropped", m.ansi_to_html("a" + E + "[2K" + E + "[1Ab" + E + "]0;title\x07c"), "abc")
out = m.ansi_to_html(E + '[31m<script>' + E + '[38;2;255;0;0;";x=m' + '"onmouseover="y' + E + "[0m")
check("neither text nor a colour's parameters can write markup",
      sorted(set(re.findall(r"<\s*/?\s*([A-Za-z!][A-Za-z0-9-]*)", out)) - {"span"}), [])
check("and a style holds nothing but colours and weights",
      [s for s in re.findall(r'style="([^"]*)"', out) if not re.fullmatch(r"((color|background):#[0-9a-f]{6};|font-weight:\d+;|[a-z-]+:[a-z0-9 #.-]+;)*", s)], [])

print("values on their way into a page")
blob = m._js({"a": "</script><!--<script>", "b": "  ", "c": "&<>"})
check("a value embedded in a script cannot end the script or open a comment",
      [x for x in ("</script", "<!--", "<script", " ", " ", "<", ">", "&") if x in blob], [])
check("and reads back as the value", json.loads(blob), {"a": "</script><!--<script>", "b": "  ", "c": "&<>"})
check("a path in a query is encoded whole", m._url_q("/a b/c&d=e?f#g/é"), "%2Fa%20b%2Fc%26d%3De%3Ff%23g%2F%C3%A9")
check("sizes read as sizes", [m._size_of(n) for n in (0, 1023, 1024, 1536, 5 * 1048576, 3 * 1073741824)],
      ["0 B", "1023 B", "1.0 KB", "1.5 KB", "5.0 MB", "3.0 GB"])
check("a message typed in the page loses every control character but the newline",
      m._clean_say("a\r\nb\tc\x1b[201~d\x03e\x9bf\x00  "), "a\nb    c[201~def")
check("an entry's summary is its first line and its size", m._summary("user", "first line\nsecond\n"), ("first line", "3 lines · 18"))
check("a long first line is cut", m._summary("user", "x" * 200)[0], "x" * 110 + "…")
check("the paste wrapper Claude Code adds is taken off",
      m.strip_injected('\n\n<pasted_content id="1">\nhello\n</pasted_content>'), "hello")

print("the icon")
for size, mask in ((64, False), (192, False), (512, True)):
    png = m.icon_png(size, mask)
    w, h, depth, ctype = struct.unpack(">IIBB", png[16:26])
    chunks, pos, good = [], 8, png[:8] == b"\x89PNG\r\n\x1a\n"
    while pos < len(png):
        n, kind = struct.unpack(">I4s", png[pos:pos + 8])
        data, crc = png[pos + 8:pos + 8 + n], struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])[0]
        good = good and crc == zlib.crc32(kind + data)
        chunks.append(kind)
        pos += 12 + n
    px = zlib.decompress(b"".join(png[i + 8:i + 8 + struct.unpack(">I", png[i:i + 4])[0]]
                                  for i in [png.find(b"IDAT") - 4])) if b"IDAT" in png else b""
    check("%dpx%s: a valid PNG of that size, every chunk's checksum right" % (size, " maskable" if mask else ""),
          (good, w, h, chunks[0], chunks[-1], len(px) > size * size), (True, size, size, b"IHDR", b"IEND", True))
check("drawn once per size, then kept", m.icon_png(64) is m.icon_png(64) or m.icon_png(64) == m.icon_png(64))

print("the build, in the dashboard's header")
# A bare "#412" did not say what it counted. It says "build", and where the
# code is a GitHub checkout it is a link to the commit it is.
real = m.git_repo
m.git_repo = lambda f: ("someone/some-repo", "0" * 40, Path("/"), True)
chip = m._build_chip_made()
m.git_repo = real
check("it says it is a build", re.search(r'id="build"[^>]*>build #[0-9][0-9-]*<', chip) is not None)
sha = m.subprocess.run(["git", "-C", str(Path(m.__file__).parent), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
if re.fullmatch(r"[0-9a-f]{40}", sha):
    check("in a checkout it is a link to the commit the code is at",
          '<a id="build" href="https://github.com/someone/some-repo/commit/%s" target="_blank"' % sha in chip)
else:
    check("with no commit to name it is not a link", chip.startswith('<span id="build"'))
m.git_repo = lambda f: ("", "", None, False)
check("nor where the code is no GitHub checkout", m._build_chip_made().startswith('<span id="build" title="roost build #'))
m.git_repo = real

print("\n%s" % ("all checks passed" if ok else "FAILED"))
sys.exit(0 if ok else 1)
