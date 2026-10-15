// A phone drags a finger in a terminal whose program owns the screen, and
// the program must hear it as wheel reports. tests/touch_wheel.sh sets up
// the server, the probe session and the log this reads.
const { chromium } = require(process.env.PW_PATH);
const fs = require("fs");
const { newPage, swipe } = require("./sim.js");

const LOG = process.env.PROBE_LOG;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const wheels = (s, code) => (s.match(new RegExp("\\x1b\\[<" + code + ";", "g")) || []).length;

(async () => {
  const browser = await chromium.launch();
  const p = await newPage(browser, {}, "phone");
  if (process.env.MODE === "switch") {
    // What a person does now: the page opens on the web view, the terminal
    // loads behind it, the terminal tab is opened, and keys are typed.
    await p.goto(process.env.BASE + "/t?name=" + process.env.PROBE);
    for (let i = 0; i < 80 && !fs.readFileSync(LOG, "latin1").includes("started"); i++)
      await sleep(250);
    await sleep(4000);
    // Not loaded behind the web view: connecting claims the terminal.
    const loadedBehind = p.frames().some((fr) => fr.url().includes("/term/"));
    if (loadedBehind) {
      console.log(JSON.stringify({ loadedBehind }));
      await browser.close();
      process.exit(1);
    }
    await p.click("#tterm");
    // It connects on the tap; wait for it to show its text.
    let frame = null;
    for (let i = 0; i < 100; i++) {
      frame = p.frames().find((fr) => fr.url().includes("/term/"));
      const up = frame && await frame.evaluate(() => {
        const t = window.term;
        return !!t && t.rows > 5 && !!t.buffer.active.getLine(t.buffer.active.viewportY + 2)
               && t.buffer.active.getLine(t.buffer.active.viewportY + 2).translateToString(true).trim() !== "";
      }).catch(() => false);
      if (up) break;
      await sleep(100);
    }
    const screen = frame ? await frame.evaluate(() => {
      const t = window.term;
      if (!t) return { term: false };
      let text = 0;
      for (let i = 0; i < t.rows; i++) {
        const l = t.buffer.active.getLine(t.buffer.active.viewportY + i);
        if (l && l.translateToString(true).trim()) text++;
      }
      const r = document.querySelector(".xterm-screen").getBoundingClientRect();
      return { term: true, cols: t.cols, rows: t.rows, text, w: Math.round(r.width), h: Math.round(r.height) };
    }) : { frame: false };
    const before = fs.readFileSync(LOG, "latin1").length;
    const box = await p.evaluate(() => {
      const r = document.getElementById("term").getBoundingClientRect();
      return { x: r.left + r.width / 2, y: r.top + r.height / 2,
               vis: getComputedStyle(document.getElementById("term")).visibility };
    });
    if (process.env.IME) {
      // A phone keyboard: a tap, then a word composed letter by letter and
      // committed -- what Gboard does with predictions on. The program must
      // receive the word once, not every intermediate state of it.
      await p.touchscreen.tap(box.x, box.y);
      await sleep(400);
      const cdp = await p.context().newCDPSession(p);
      for (const s of ["n", "no", "non"]) {
        await cdp.send("Input.imeSetComposition", { text: s, selectionStart: s.length, selectionEnd: s.length });
        await sleep(120);
      }
      await cdp.send("Input.insertText", { text: "non" });
      await sleep(1200);
      const got = fs.readFileSync(LOG, "latin1").slice(before).replace(/\x1b\[<[0-9;]*[mM]/g, "");
      console.log(JSON.stringify({ screen, imeReceived: JSON.stringify(got) }));
      await browser.close();
      process.exit(got === "non" ? 0 : 1);
    }
    await p.mouse.click(box.x, box.y);      // a tap focuses the terminal
    await sleep(300);
    await p.keyboard.type("qwz");
    await sleep(1200);
    const typed = fs.readFileSync(LOG, "latin1").slice(before);
    const r = { screen, termVisibility: box.vis, typed: JSON.stringify(typed.slice(0, 40)) };
    console.log(JSON.stringify(r));
    await browser.close();
    const ok = screen.term && screen.text > 2 && screen.h > 100 && box.vis === "visible"
               && typed.includes("qwz");
    process.exit(ok ? 0 : 1);
  }
  if (process.env.MODE === "codexkeys" || process.env.MODE === "codexinline") {
    // The live sessions' case: a codex nobody saw start, its mouse off. The
    // wheel and the thumb must reach it as Page Up and as nothing else.
    const open = async (q) => {
      await q.goto(process.env.BASE + "/t?name=" + process.env.PROBE + "&tab=term");
      await sleep(4000);
      return q.evaluate(() => {
        const r = document.getElementById("term").getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      });
    };
    const judge = (s) => ({
      pageUp: (s.match(/\x1b\[5~/g) || []).length,
      // Anything else that starts with ESC: wheel reports, arrows, a lone ESC.
      other: s.replace(/\x1b\[5~|\x1b\[6~/g, "").split("\x1b").length - 1,
      sample: JSON.stringify(s.slice(0, 40)) });
    const desk = await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
    let box = await open(desk);
    let mark = fs.readFileSync(LOG, "latin1").length;
    await desk.mouse.move(box.x, box.y);
    for (let i = 0; i < 4; i++) { await desk.mouse.wheel(0, -100); await sleep(150); }
    await sleep(800);
    const d = judge(fs.readFileSync(LOG, "latin1").slice(mark));
    d.page = await desk.evaluate(() => {
      const x = document.getElementById("term").contentWindow.term;
      return { KIND: typeof KIND === "undefined" ? "(none)" : KIND,
               mouse: x && x.modes && x.modes.mouseTrackingMode,
               buf: x && x.buffer.active.type, baseY: x && x.buffer.active.baseY,
               input: x && typeof x.input };
    });
    await desk.close();
    await sleep(800);
    box = await open(p);
    mark = fs.readFileSync(LOG, "latin1").length;
    await swipe(p, box.x, box.y - 150, box.y + 250);
    await sleep(800);
    const ph = judge(fs.readFileSync(LOG, "latin1").slice(mark));
    console.log(JSON.stringify({ desktop: d, phone: ph }));
    await browser.close();
    // The inline case is only the inline case with stale lines above: if the
    // fixture lost them, it proves nothing.
    const fixtureOk = process.env.MODE !== "codexinline" || (d.page.buf === "normal" && d.page.baseY > 0);
    process.exit(fixtureOk && d.pageUp > 0 && d.other === 0 && ph.pageUp > 0 && ph.other === 0 ? 0 : 1);
  }
  if (process.env.MODE === "realcodex") {
    // codex itself. A first viewer builds history (/status, answered
    // locally), then leaves; a second, on a desktop, opens the terminal and
    // turns the wheel back. What it sees must change: codex scrolling.
    const open = async (q) => {
      await q.goto(process.env.BASE + "/t?name=" + process.env.PROBE + "&tab=term");
      let fr = null;
      for (let i = 0; i < 150; i++) {
        fr = q.frames().find((x) => x.url().includes("/term/"));
        const up = fr && await fr.evaluate(() => !!window.term).catch(() => false);
        if (up) break;
        await sleep(100);
      }
      await sleep(9000);
      const box = await q.evaluate(() => {
        const r = document.getElementById("term").getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      });
      return { fr, box };
    };
    const screenText = (fr) => fr.evaluate(() => {
      const t = window.term, b = t.buffer.active, out = [];
      for (let i = 0; i < t.rows; i++) {
        const l = b.getLine(b.viewportY + i);
        out.push(l ? l.translateToString(true) : "");
      }
      return { text: out.join("\n"), alt: b.type, mouse: t.modes.mouseTrackingMode };
    });
    const first = await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
    let o = await open(first);
    await first.mouse.click(o.box.x, o.box.y);
    for (let i = 0; i < 4; i++) {
      await first.keyboard.type("/status"); await sleep(1500);
      await first.keyboard.press("Enter"); await sleep(3000);
    }
    await first.close();
    await sleep(1500);
    const desk = await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
    o = await open(desk);
    const before = await screenText(o.fr);
    await desk.mouse.move(o.box.x, o.box.y);
    for (let i = 0; i < 8; i++) { await desk.mouse.wheel(0, -300); await sleep(150); }
    await sleep(1500);
    const after = await screenText(o.fr);
    const r = { alt: before.alt, mouse: before.mouse, changed: before.text !== after.text,
                beforeTail: before.text.split("\n").filter(Boolean).slice(-3),
                afterHead: after.text.split("\n").filter(Boolean).slice(0, 3) };
    console.log(JSON.stringify(r, null, 1));
    await browser.close();
    process.exit(r.changed && r.alt === "alternate" ? 0 : 1);
  }
  if (process.env.MODE === "codex") {
    // A program that took the alternate screen and the mouse at startup,
    // long enough ago that its replay no longer says so: a viewer opening
    // the terminal now -- the second, on a desktop and then on a phone --
    // must still get its wheel through to the program, which is how codex
    // scrolls back. Before, it scrolled xterm's own empty buffer instead.
    const openTerm = async (q) => {
      await q.goto(process.env.BASE + "/t?name=" + process.env.PROBE + "&tab=term");
      for (let i = 0; i < 80 && !fs.readFileSync(LOG, "latin1").includes("started"); i++)
        await sleep(250);
      await sleep(3000);
      return q.evaluate(() => {
        const r = document.getElementById("term").getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      });
    };
    const first = await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
    await openTerm(first);                 // the first viewer: it sees the startup
    await first.close();
    await sleep(1000);
    const desk = await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
    let box = await openTerm(desk);
    let mark = fs.readFileSync(LOG, "latin1").length;
    await desk.mouse.move(box.x, box.y);
    for (let i = 0; i < 4; i++) { await desk.mouse.wheel(0, -300); await sleep(100); }
    await sleep(800);
    const deskLog = fs.readFileSync(LOG, "latin1").slice(mark);
    const deskBack = wheels(deskLog, 64);
    // Under the pointer, not at the corner: the page's wheel copies once had
    // no position, xterm reported every one at 1;1, and codex scrolled nothing.
    const atCorner = (deskLog.match(/\x1b\[<64;1;1M/g) || []).length;
    const modes = await desk.frames().find((x) => x.url().includes("/term/")).evaluate(() =>
      ({ alt: window.term.buffer.active.type, mouse: window.term.modes.mouseTrackingMode }));
    await desk.close();
    await sleep(1000);
    box = await openTerm(p);
    mark = fs.readFileSync(LOG, "latin1").length;
    await swipe(p, box.x, box.y - 150, box.y + 250);
    await sleep(800);
    const phoneBack = wheels(fs.readFileSync(LOG, "latin1").slice(mark), 64);
    const r = { secondDesktop: { wheelUpReports: deskBack, atCorner, ...modes }, secondPhone: { wheelUpReports: phoneBack } };
    console.log(JSON.stringify(r));
    await browser.close();
    process.exit(deskBack > 0 && atCorner === 0 && phoneBack > 0 ? 0 : 1);
  }
  if (process.env.MODE === "scroll") {
    // codex's case: plain output, history above the screen. A desktop wheel
    // and a phone thumb must each move the terminal back through it -- one
    // device at a time, since the terminal has one reader.
    const out = {};
    let ok = true;
    for (const dev of ["desktop", "phone"]) {
      const q = dev === "phone" ? p : await newPage(browser, { viewport: { width: 1200, height: 800 } }, "desktop");
      const ws = { n: 0, bytes: 0, first: "" };
      q.on("websocket", (w) => w.on("framereceived", (f) => {
        const d = typeof f.payload === "string" ? f.payload : f.payload.toString("latin1");
        ws.n++; ws.bytes += d.length;
        if (!ws.first) ws.first = JSON.stringify(d.slice(0, 60));
      }));
      await q.goto(process.env.BASE + "/t?name=" + process.env.PROBE + "&tab=term");
      let fr = null;
      for (let i = 0; i < 100; i++) {
        fr = q.frames().find((x) => x.url().includes("/term/"));
        const up = fr && await fr.evaluate(() => !!window.term && window.term.buffer.active.baseY > 50).catch(() => false);
        if (up) break;
        await sleep(100);
      }
      await sleep(1500);
      const pos = () => fr.evaluate(() => {
        const b = window.term.buffer.active;
        return { y: b.viewportY, base: b.baseY,
                 top: document.querySelector(".xterm-viewport").scrollTop };
      });
      const before = await pos();
      const box = await q.evaluate(() => {
        const r = document.getElementById("term").getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
      });
      if (dev === "desktop") {
        await q.mouse.move(box.x, box.y);
        for (let i = 0; i < 5; i++) { await q.mouse.wheel(0, -300); await sleep(80); }
      } else {
        await swipe(q, box.x, box.y - 150, box.y + 250);
      }
      await sleep(900);
      const after = await pos();
      const state = await q.evaluate(() => ({
        paused: !document.getElementById("paused").classList.contains("gone"),
        frame: (document.getElementById("term").src || "").slice(-40) }));
      out[dev] = { before, after, state, ws };
      ok = ok && before.base > 50 && after.y < before.y - 5;
      if (dev === "desktop") await q.close();
    }
    console.log(JSON.stringify(out));
    await browser.close();
    process.exit(ok ? 0 : 1);
  }
  await p.goto(process.env.BASE + "/t?name=" + process.env.PROBE + "&tab=term");
  for (let i = 0; i < 60 && !fs.readFileSync(LOG, "latin1").includes("started"); i++)
    await sleep(250);
  await sleep(2500);                 // xterm built, roost's handlers bound
  if (process.env.MODE === "normal") {
    // A plain program with scrollback: go to the top of it and keep pulling
    // down, hard. That is "further back"; it must not change tabs.
    const ft = p.frames().find((fr) => fr.url().includes("/term/"));
    await ft.evaluate(() => { document.querySelector(".xterm-viewport").scrollTop = 0; });
    await swipe(p, 200, 250, 700, 16);
    await sleep(900);
    const r = await p.evaluate(() => ({
      stillTerminal: document.getElementById("hist").classList.contains("gone"),
      tab: document.getElementById("tterm").classList.contains("on") ? "terminal" : "web",
    }));
    console.log(JSON.stringify(r));
    await browser.close();
    process.exit(r.stillTerminal ? 0 : 1);
  }
  // Real fullscreen sessions are never exactly flush: rows do not divide
  // the box, leaving 3px of slack on a phone and 31px on a laptop. The probe
  // alone gives 0, and a fix that only worked at 0 passed here and did
  // nothing on the phone. So the slack is put back before the swipe.
  const f = p.frames().find((fr) => fr.url().includes("/term/"));
  const slack = await f.evaluate(() => {
    const v = document.querySelector(".xterm-viewport");
    const a = document.querySelector(".xterm-scroll-area");
    if (a) a.style.height = (v.clientHeight + 31) + "px";
    v.scrollTop = v.scrollHeight;
    return v.scrollHeight - v.clientHeight;
  });
  console.log("viewport slack: " + slack + "px");
  // A real phone reloads the page on a thumb-down nothing consumes --
  // Chrome's pull to refresh, which headless has not got. So check the two
  // things that keep it out: every touchmove arrives cancelled (seen from a
  // bubble-phase listener, after roost's capture one), and the page root
  // forbids overscroll.
  await f.evaluate(() => {
    window.__tm = { n: 0, prevented: 0 };
    window.addEventListener("touchmove", (e) => {
      window.__tm.n++; if (e.defaultPrevented) window.__tm.prevented++;
    }, { passive: true });
  });
  const rootOS = await p.evaluate(() =>
    getComputedStyle(document.documentElement).overscrollBehaviorY);
  const before = fs.readFileSync(LOG, "latin1").length;
  await swipe(p, 200, 300, 600);     // thumb down: older lines
  await sleep(800);
  const mid = fs.readFileSync(LOG, "latin1");
  await swipe(p, 200, 600, 300);     // thumb up: back towards the end
  await sleep(800);
  const end = fs.readFileSync(LOG, "latin1");
  const down = mid.slice(before), up = end.slice(mid.length);
  const tm = await f.evaluate(() => window.__tm);
  const r = { back: wheels(down, 64), fwdInDown: wheels(down, 65),
              fwd: wheels(up, 65), backInUp: wheels(up, 64),
              touchmoves: tm.n, cancelled: tm.prevented, rootOverscroll: rootOS };
  console.log(JSON.stringify(r));
  await browser.close();
  const ok = r.back > 0 && r.fwd > 0 && r.fwdInDown === 0 && r.backInUp === 0
             && tm.n > 0 && tm.prevented === tm.n && rootOS === "none";
  process.exit(ok ? 0 : 1);
})();
