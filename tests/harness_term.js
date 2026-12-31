// One agent program, the real one, in the web terminal (tests/harness_term.sh):
// typed text reaches it and is shown; what it draws fits the terminal the
// page gave it. Desktop, then a phone attaching to the same session.
const { chromium } = require(process.env.PW_PATH);
const { execFileSync } = require("child_process");
const { newPage, T } = require("./sim.js");
const NAME = process.env.NAME, PROG = process.env.PROG;
let bad = 0;
const check = (label, ok, detail) => {
  if (!ok) bad++;
  console.log(`  ${ok ? "ok   " : "FAIL "} ${PROG}: ${label}${detail === undefined ? "" : " -- " + detail}`);
};
// The size the program's own terminal has, asked of the kernel.
const ptySize = () => {
  try {
    return execFileSync("python3", ["-c", `
import fcntl, os, struct, sys, termios
from pathlib import Path
want = b"ROOST_NAME=" + sys.argv[1].encode()
best = None
for d in Path("/proc").iterdir():
    if not d.name.isdigit():
        continue
    try:
        if want not in (d / "environ").read_bytes().split(b"\\0"):
            continue
        comm = (d / "comm").read_text().strip()
        fd = os.open("/proc/%s/fd/0" % d.name, os.O_RDONLY | os.O_NOCTTY)
        r, c, _, _ = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\\0" * 8)); os.close(fd)
        if comm not in ("bash", "dtach"):
            best = (c, r)
    except OSError:
        pass
print("%dx%d" % best if best else "")
`, NAME]).toString().trim();
  } catch (e) { return ""; }
};
const snap = (p) => p.evaluate(() => {
  const f = document.getElementById("term");
  const t = f && f.contentWindow && f.contentWindow.term;
  if (!t) return null;
  const buf = t.buffer.active, lines = [];
  for (let i = buf.baseY; i < buf.baseY + t.rows; i++) lines.push((buf.getLine(i) || { translateToString: () => "" }).translateToString(true));
  const doc = f.contentDocument, scr = doc.querySelector(".xterm-screen");
  return { cols: t.cols, rows: t.rows, type: buf.type, lines, text: lines.join("\n"),
           frame: Math.round(f.getBoundingClientRect().width), screen: scr ? Math.round(scr.getBoundingClientRect().width) : 0,
           widest: Math.max(0, ...lines.map((l) => l.length)) };
});
const settled = async (p, ms) => {
  let last = "", same = 0;
  for (const until = Date.now() + T(ms); Date.now() < until;) {
    const s = await snap(p);
    const now = s ? s.text.replace(/[\u2800-\u28ff]/g, "") : "";
    same = now.trim() && now === last ? same + 1 : 0;
    last = now;
    if (same >= 3) return s;
    await p.waitForTimeout(400);
  }
  return snap(p);
};

async function one(b, device, marker, first) {
  const p = await newPage(b, device === "desktop" ? { viewport: { width: 1165, height: 700 } } : {}, device);
  await p.goto(process.env.BASE + "/t?name=" + NAME + "&tab=term");
  let s = await settled(p, 30000);
  if (!s) { check(device + ": the terminal came up", false); await p.close(); return; }
  // A question about trusting the scratch folder is answered yes, for it.
  for (let i = 0; i < 3 && /trust/i.test(s.text); i++) {
    await p.locator("#term").click({ position: { x: 60, y: 60 } });
    await p.keyboard.press(/\by\b.*\bn\b|Yes, proceed\s+y/i.test(s.text) ? "y" : "Enter");
    await p.waitForTimeout(T(2500));
    s = await settled(p, 15000);
  }
  check(device + ": it draws its screen in the terminal", s.text.trim().length > 20, s.cols + "x" + s.rows + ", " + s.type + " buffer");
  if (process.env.SHOW) console.log("    before typing: " + s.lines.filter((l) => /[A-Za-z]{3}/.test(l)).slice(-14).map((l) => l.trim().slice(0, 90)).join(" | "));
  // Not at a prompt -- a sign-in, a menu: say so, and type nothing into it.
  // A letter typed there is an answer to whatever it is asking.
  if (/sign in|signing in|log ?in to|login required|authenticate|api key/i.test(s.text) && !/signed in|logged in/i.test(s.text)) {
    check(device + ": it is at a prompt to type into", false, "it is asking to sign in: " + s.lines.filter((l) => /sign|log|auth|key/i.test(l)).slice(0, 3).map((l) => l.trim().slice(0, 80)).join(" | "));
    await p.screenshot({ path: process.env.SHOTS + "/harness-" + PROG + "-" + device + ".png" });
    await p.close();
    return;
  }
  const pty = ptySize();
  check(device + ": the program's terminal is the size the page shows", pty === s.cols + "x" + s.rows, "program " + pty + ", page " + s.cols + "x" + s.rows);
  check(device + ": what it drew fits across (widest line " + s.widest + " of " + s.cols + " columns; " + s.screen + "px in a " + s.frame + "px frame)",
        s.widest <= s.cols && s.screen <= s.frame + 1);
  await p.locator("#term").click({ position: { x: 60, y: 60 } });
  await p.keyboard.type(marker, { delay: 30 });
  const seen = await p.waitForFunction((m) => {
    const t = document.getElementById("term").contentWindow.term, buf = t.buffer.active;
    for (let i = 0; i < buf.length; i++) if ((buf.getLine(i).translateToString(true) || "").includes(m)) return true;
    return false;
  }, marker, { timeout: T(12000) }).then(() => true, () => false);
  s = await snap(p);
  const row = s.lines.findIndex((l) => l.includes(marker));
  check(device + ": what is typed in the terminal reaches it and is shown", seen && row >= 0, row >= 0 ? "row " + (row + 1) + " of " + s.rows : "not on screen");
  await p.screenshot({ path: process.env.SHOTS + "/harness-" + PROG + "-" + device + ".png" });
  if (!seen || row < 0) console.log("    screen: " + s.lines.filter((l) => l.trim()).slice(-12).map((l) => l.trim().slice(0, 100)).join(" | "));
  // Out again, so the next viewer starts with an empty box: one backspace a letter.
  for (let i = 0; i < marker.length; i++) await p.keyboard.press("Backspace");
  await p.waitForTimeout(T(600));
  await p.close();
}

(async () => {
  const b = await chromium.launch();
  await one(b, "desktop", "roostdesk", true);
  await one(b, "phone", "roostphone", false);
  await b.close();
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
