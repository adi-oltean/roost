// How fast the web view shows something on a phone over a bad link.
// tests/web_perf.sh sets up the server, the transcript and the network.
const { chromium } = require(process.env.PW_PATH);
const { newPage } = require("./sim.js");

(async () => {
  const browser = await chromium.launch();
  const p = await newPage(browser, {}, "phone");
  const bytes = { codex: 0, term: 0, other: 0 };
  const firstTermAt = { t: null };
  const t0 = Date.now();
  p.on("response", async (r) => {
    const u = r.url();
    let n = 0;
    try { n = (await r.body()).length; } catch (e) {}
    if (u.includes("/api/codex")) bytes.codex += n;
    else if (u.includes("/term/")) {
      bytes.term += n;
      if (firstTermAt.t === null) firstTermAt.t = Date.now() - t0;
    } else bytes.other += n;
  });
  p.on("websocket", () => { if (firstTermAt.t === null) firstTermAt.t = Date.now() - t0; });
  await p.goto(process.env.BASE + "/t?name=" + process.env.SESSION, { waitUntil: "commit" });
  let first = null, filled = null, settled = null, lastCount = -1, stableSince = 0;
  const limit = Number(process.env.LIMIT_MS || 60000);
  while (Date.now() - t0 < limit) {
    const s = await p.evaluate(() => {
      const h = document.getElementById("hist");
      if (!h) return { n: 0, fill: false };
      const n = h.querySelectorAll(".e").length;
      return { n, fill: h.scrollHeight >= h.clientHeight && n > 0,
               bottom: h.scrollHeight - h.scrollTop - h.clientHeight < 60 };
    }).catch(() => ({ n: 0 }));
    const now = Date.now() - t0;
    if (s.n > 0 && first === null) first = now;
    if (s.fill && s.bottom && filled === null) filled = now;
    if (s.n !== lastCount) { lastCount = s.n; stableSince = now; }
    if (filled !== null && now - stableSince > 3000) { settled = stableSince; break; }
    await p.waitForTimeout(100);
  }
  // The terminal, loaded behind the web view: once it has connected, open
  // its tab and time how long until it shows text at a real size.
  let termReadyMs = null, termAtOpen = null, termAfter = null;
  const termBeforeTab = firstTermAt.t;   // anything loaded while on the web view
  if (process.env.TERM_SWITCH) {
    await p.waitForTimeout(Number(process.env.TERM_SWITCH));
    const ready = () => p.evaluate(() => {
      try {
        const w = document.getElementById("term").contentWindow;
        const t = w && w.term;
        if (!t || t.cols < 20 || t.rows < 5) return { ok: false, cols: t && t.cols, rows: t && t.rows };
        const b = t.buffer.active;
        let text = 0;
        for (let i = 0; i < t.rows; i++) {
          const l = b.getLine(b.viewportY + i);
          if (l && l.translateToString(true).trim()) text++;
        }
        return { ok: text > 2, cols: t.cols, rows: t.rows, text };
      } catch (e) { return { ok: false, err: String(e) }; }
    });
    termAtOpen = await ready();
    const c0 = Date.now();
    await p.click("#tterm");
    for (let i = 0; i < 400; i++) {
      const r = await ready();
      if (r.ok) { termReadyMs = Date.now() - c0; break; }
      await p.waitForTimeout(50);
    }
    await p.waitForTimeout(800);       // long enough for any resize to land
    termAfter = await ready();
  }
  const out = await p.evaluate(() => ({
    items: document.querySelectorAll("#hist .e").length,
    atBottom: (() => { const h = document.getElementById("hist");
                       return h.scrollHeight - h.scrollTop - h.clientHeight < 60; })(),
    meta: (document.getElementById("meta") || {}).textContent || "",
  }));
  console.log(JSON.stringify({ firstMs: first, filledMs: filled, settledMs: settled,
                               termStartedMs: firstTermAt.t,
                               termAtOpen, termReadyMs, termAfter,
                               kb: { codex: Math.round(bytes.codex / 1024),
                                     term: Math.round(bytes.term / 1024),
                                     other: Math.round(bytes.other / 1024) },
                               ...out }));
  // Pass/fail, not only numbers. MIN_ITEMS: the background fill reached past
  // the first screenful. The terminal, when it started within the run, did
  // so after the web view had drawn.
  const checks = [
    ["something showed", first !== null],
    ["it ended at the newest item", out.atBottom],
    ["the rest of the window filled in", out.items >= Number(process.env.MIN_ITEMS || 1)],
    ["the terminal waited for the web view",
     firstTermAt.t === null || (first !== null && firstTermAt.t >= first)],
  ];
  // The terminal does not load behind the web view: connecting claims it,
  // and a page on the web view took it from the device using it.
  checks.push(["the terminal did not load behind the web view", termBeforeTab === null]);
  if (process.env.TERM_SWITCH) {
    checks.push(["opening its tab brings it up", termReadyMs !== null]);
    checks.push(["at a real size, not the 2x1 of a hidden frame",
                 !!(termAfter && termAfter.cols >= 20 && termAfter.rows >= 10)]);
  }
  let bad = 0;
  for (const [label, good] of checks) {
    if (!good) bad++;
    console.log("  " + (good ? "ok   " : "FAIL ") + " " + label);
  }
  await browser.close();
  process.exit(bad ? 1 : 0);
})();
