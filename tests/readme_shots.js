// The README's pictures and animations, from the disposable instance that
// tests/readme_shots.sh stands up (docs/screenshots.md). Everything shown is
// that fixture's: made-up sessions, their made-up conversations.
const { chromium } = require(process.env.PW_PATH);
const fs = require("fs");
const path = require("path");
const { encode } = require("./gif.js");
const BASE = process.env.BASE, OUT = process.env.OUT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const FORBID = (process.env.FORBID || "").split("\t").filter((w) => w.length > 3);
const seen = [];                       // what each page showed, as text, for the check at the end
const problems = [];

// What the dashboard is told of each card: the server's own rows, with the
// state a stopped stand-in cannot have put in.
const STATE = {
  "atlas": { state: "claude", cc: "busy", href: "t?name=atlas", model: "opus",
             snip: "Working on the cold-cache case now: the test will warm the cache itself and then measure." },
  "term:atlas-cx": { state: "running", cc: "idle", snip: "Reviewed the retry schedule: no objections." },
  "orbit": { state: "claude", cc: "waiting", href: "t?name=orbit", model: "sonnet",
             snip: "May I add a notification for it? It needs the mail settings, which I should not change without asking." },
  "term:orbit-gk": { state: "running", cc: "busy", snip: "Reading the scheduler's tests." },
  "term:quill": { state: "running", cc: "watching",
                  snip: "Running it now over the 2,400 sample documents; it takes about twenty minutes." },
};
const ASK = {
  atlas: { kind: "claude", state: "working", command: null, text: "" },
  orbit: { kind: "claude", state: "waiting", command: null, text: "Claude Code is asking a question in the terminal" },
  quill: { kind: "codex", state: "working", watching: true, command: null, text: "" },
};

async function page(b, opts, init) {
  const ctx = await b.newContext(opts);
  const p = await ctx.newPage();
  if (init) await p.addInitScript(init);
  // On the context, so a window a page opens -- a file, from a linked path --
  // is told the same.
  await ctx.route("**/api/peers", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify([{ kind: "claude", name: "atlas", session: "atlas", via: "dtach" },
                          { kind: "claude", name: "orbit", session: "orbit", via: "dtach" },
                          { kind: "codex", name: "quill", session: "quill", via: "dtach" }]) }));
  await ctx.route("**/api/say?**", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify({ result: "sent to claude:atlas (dtach)" }) }));
  await p.route("**/api/status", async (route) => {
    const r = await route.fetch();
    const rows = await r.json();
    for (const row of rows) Object.assign(row, STATE[row.name] || {});
    if (process.env.SHOW_ROWS && !page.shown) { page.shown = true; console.log("  rows: " + JSON.stringify(rows).slice(0, 1500)); }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(rows) });
  });
  await p.route("**/api/ask?**", async (route) => {
    const n = new URL(route.request().url()).searchParams.get("name");
    await route.fulfill({ status: 200, contentType: "application/json",
                          body: JSON.stringify(ASK[n] || { kind: "codex", state: "idle", command: null, text: "" }) });
  });
  p.cdp = await ctx.newCDPSession(p);
  return p;
}
const note = async (p) => { seen.push(await p.evaluate(() => document.body.innerText)); };
// The dashboard once its cards have their states: a fresh server takes some
// seconds over its first listing, and until then every card is drawn stopped.
async function dash(p) {
  await p.goto(BASE + "/");
  await p.waitForFunction(() => !!document.querySelector(".sess.green") && !!document.querySelector(".sess.purple"), null, { timeout: 40000 })
    .catch(() => problems.push("the dashboard never showed its cards' states"));
  await sleep(800);
}
async function still(p, file, max) {
  await note(p);
  const f = path.join(OUT, file);
  await p.screenshot({ path: f, type: "png" });
  const kb = Math.round(fs.statSync(f).size / 1024);
  console.log("  " + file + "  " + kb + " KB");
  if (kb > max) problems.push(file + " is " + kb + " KB, over " + max);
}

// --- animations: frames are screenshots between the steps of real input
const finger = (p, x, y) => p.evaluate(([x, y]) => {
  let d = document.getElementById("readme-finger");
  if (!d) {
    d = document.createElement("div");
    d.id = "readme-finger";
    d.style.cssText = "position:fixed;z-index:2147483647;width:30px;height:30px;margin:-15px 0 0 -15px;border-radius:50%;"
      + "background:rgba(255,255,255,.3);border:2px solid rgba(255,255,255,.85);pointer-events:none";
    document.body.appendChild(d);
  }
  d.style.display = x < 0 ? "none" : "block";
  d.style.left = x + "px"; d.style.top = y + "px";
}, [x, y]).catch(() => {});
const frame = async (frames, p, hold) => { frames.push({ png: await p.screenshot({ type: "png" }), hold }); };
async function drag(frames, p, x0, y0, x1, y1, steps) {
  await finger(p, x0, y0);
  await p.cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: x0, y: y0 }] });
  await frame(frames, p);
  for (let i = 1; i <= steps; i++) {
    const x = Math.round(x0 + (x1 - x0) * i / steps), y = Math.round(y0 + (y1 - y0) * i / steps);
    await p.cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x, y }] });
    await finger(p, x, y);
    await sleep(40);
    await frame(frames, p);
  }
  await p.cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await finger(p, -1, -1);
}
// A mouse: the pointer is not in a screenshot, so the same dot marks it.
async function moveTo(frames, p, x, y, steps = 4) {
  const from = p.at || { x: 450, y: 300 };
  for (let i = 1; i <= steps; i++) {
    const cx = Math.round(from.x + (x - from.x) * i / steps), cy = Math.round(from.y + (y - from.y) * i / steps);
    await p.mouse.move(cx, cy);
    await finger(p, cx, cy);
    await sleep(30);
    await frame(frames, p);
  }
  p.at = { x, y };
}
async function clickOn(frames, p, sel, hold) {
  const r = await p.locator(sel).first().boundingBox();
  if (!r) { problems.push("nothing to click at " + sel); return; }
  await moveTo(frames, p, Math.round(r.x + Math.min(r.width / 2, 60)), Math.round(r.y + r.height / 2));
  await p.mouse.down(); await p.mouse.up();
  await sleep(250);
  await frame(frames, p, hold);
}
// Text selected as a person selects it: pressed at its start, dragged to its end.
async function sweep(frames, p, sel, text) {
  const r = await p.evaluate(([sel, text]) => {
    for (const el of document.querySelectorAll(sel)) {
      const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      for (let n = w.nextNode(); n; n = w.nextNode()) {
        const k = n.data.indexOf(text);
        if (k < 0) continue;
        el.scrollIntoView({ block: "center" });
        const g = document.createRange();
        g.setStart(n, k); g.setEnd(n, k + text.length);
        const rs = g.getClientRects(), a = rs[0], b = rs[rs.length - 1];
        return { x0: a.left + 1, y0: a.top + a.height / 2, x1: b.right - 1, y1: b.top + b.height / 2 };
      }
    }
    return null;
  }, [sel, text]);
  if (!r) { problems.push("no such text to select: " + text); return; }
  await moveTo(frames, p, Math.round(r.x0), Math.round(r.y0));
  await p.mouse.down();
  for (let i = 1; i <= 5; i++) {
    const x = Math.round(r.x0 + (r.x1 - r.x0) * i / 5), y = Math.round(r.y0 + (r.y1 - r.y0) * i / 5);
    await p.mouse.move(x, y);
    await finger(p, x, y);
    await sleep(40);
    await frame(frames, p);
  }
  await p.mouse.up();
  p.at = { x: Math.round(r.x1), y: Math.round(r.y1) };
  await sleep(600);
  await frame(frames, p, 50);
}
async function typeIn(frames, p, sel, text) {
  await p.focus(sel);
  for (let i = 0; i < text.length; i += 6) {
    await p.keyboard.type(text.slice(i, i + 6));
    await frame(frames, p);
  }
}
async function settle(frames, p, n, hold) {
  for (let i = 0; i < n; i++) { await sleep(90); await frame(frames, p, i === n - 1 ? hold : undefined); }
}
async function gif(b, frames, file, max) {
  // The browser reads its own PNGs back into pixels: no decoder to carry.
  const dec = await (await b.newContext()).newPage();
  await dec.goto(BASE + "/icon.png");            // a page of the local instance: the decoder needs a secure context
  const raw = [];
  for (const f of frames) {
    const r = await dec.evaluate(async (b64) => {
      const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
      const bmp = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
      const c = new OffscreenCanvas(bmp.width, bmp.height), g = c.getContext("2d");
      g.drawImage(bmp, 0, 0);
      const d = g.getImageData(0, 0, bmp.width, bmp.height).data;
      let s = "";
      for (let i = 0; i < d.length; i += 32768) s += String.fromCharCode.apply(null, d.subarray(i, i + 32768));
      return { w: bmp.width, h: bmp.height, data: btoa(s) };
    }, f.png.toString("base64"));
    raw.push({ w: r.w, h: r.h, data: Buffer.from(r.data, "base64"), hold: f.hold });
  }
  const out = encode(raw, 10);
  fs.writeFileSync(path.join(OUT, file), out);
  // DUMP=<folder>: a few of the frames as they were taken, to look at.
  if (process.env.DUMP)
    for (const k of [Math.floor(frames.length * 0.3), Math.floor(frames.length * 0.5), Math.floor(frames.length * 0.75)])
      fs.writeFileSync(path.join(process.env.DUMP, file.replace(".gif", "") + "-frame" + k + ".png"), frames[k].png);
  // Read back by the browser, every frame of it: an animation that does not
  // decode, or does not end on what the page ended on, is not one.
  const back = await dec.evaluate(async ([gifB64, pngB64]) => {
    const bytes = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
    const d = new ImageDecoder({ data: bytes(gifB64), type: "image/gif" });
    await d.tracks.ready;
    const n = d.tracks.selectedTrack.frameCount;
    let last = null;
    for (let i = 0; i < n; i++) last = (await d.decode({ frameIndex: i })).image;
    const px = async (src, w, h) => { const c = new OffscreenCanvas(w, h), g = c.getContext("2d"); g.drawImage(src, 0, 0); return g.getImageData(0, 0, w, h).data; };
    const want = await createImageBitmap(new Blob([bytes(pngB64)], { type: "image/png" }));
    const a = await px(last, want.width, want.height), b = await px(want, want.width, want.height);
    let diff = 0;
    for (let i = 0; i < a.length; i += 4) diff += Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]);
    return { n, off: diff / (a.length / 4) / 3 };
  }, [out.toString("base64"), frames[frames.length - 1].png.toString("base64")]).catch((e) => ({ n: 0, off: 999, err: String(e) }));
  await dec.context().close();
  if (back.n < 2 || back.off > 6) problems.push(file + " does not read back as it was made: " + JSON.stringify(back));
  const kb = Math.round(out.length / 1024), secs = raw.reduce((a, f) => a + (f.hold || 10), 0) / 100;
  console.log("  " + file + "  " + kb + " KB, " + raw.length + " frames, " + secs.toFixed(1) + " s; read back: " + back.n
              + " frames, its last " + back.off.toFixed(1) + " of 255 from the page's");
  if (kb > max) problems.push(file + " is " + kb + " KB, over " + max);
  if (secs > 12.5) problems.push(file + " runs " + secs.toFixed(1) + " s, over 12");
}

(async () => {
  const b = await chromium.launch();
  for (const f of fs.readdirSync(OUT)) if (/\.(png|gif)$/.test(f)) fs.unlinkSync(path.join(OUT, f));
  const DESK = { viewport: { width: 1400, height: 860 }, deviceScaleFactor: 1 };
  const PHONE = { viewport: { width: 412, height: 860 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true,
                  userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36" };

  // --- stills
  // The one still: the agent programs roost runs, from the cog. Cut to that
  // section -- a picture of a whole window is mostly the window's empty part.
  let p = await page(b, { viewport: { width: 1000, height: 700 }, deviceScaleFactor: 1 });
  await dash(p);
  await p.click("#cog");
  await sleep(2500);
  const clip = await p.evaluate(() => {
    const h = [...document.querySelectorAll("h1,h2,h3,h4,b,strong,div,span")].find((e) => e.children.length === 0 && e.textContent.trim() === "Harnesses");
    if (!h) return null;
    h.scrollIntoView({ block: "start" });
    const top = Math.max(0, h.getBoundingClientRect().top - 14);
    let box = h.parentElement;
    while (box.parentElement && box.getBoundingClientRect().height < 200) box = box.parentElement;
    const r = box.getBoundingClientRect();
    return { x: Math.max(0, r.left - 6), y: top, width: Math.min(innerWidth, r.width + 12), height: Math.min(innerHeight, r.bottom + 8) - top };
  });
  await note(p);
  if (!clip) problems.push("the cog has no Harnesses section");
  else {
    const f = path.join(OUT, "harnesses.png");
    await p.screenshot({ path: f, type: "png", clip });
    const kb = Math.round(fs.statSync(f).size / 1024);
    console.log("  harnesses.png  " + kb + " KB, " + Math.round(clip.width) + "x" + Math.round(clip.height));
    if (kb > 400) problems.push("harnesses.png is " + kb + " KB, over 400");
  }
  await p.context().close();

  // --- a phone: the sweep between sessions
  const SMALL = Object.assign({}, PHONE, { viewport: { width: 360, height: 700 }, deviceScaleFactor: 1 });
  p = await page(b, SMALL, () => {
    if (localStorage.getItem("readme")) return;
    localStorage.setItem("readme", "1");
    localStorage.setItem("roost.seen", JSON.stringify({ orbit: Date.now() - 600000 }));
  });
  await p.goto(BASE + "/t?name=atlas");
  await p.waitForFunction(() => !!sessionStorage.getItem("roost.snap.orbit") && !!sessionStorage.getItem("roost.rows"), null, { timeout: 20000 })
    .catch(() => problems.push("the session to sweep to was never kept ready"));
  await sleep(1500);
  let frames = [];
  await frame(frames, p, 80);
  const y = await p.evaluate(() => Math.round(document.getElementById("hist").getBoundingClientRect().top + 220));
  await drag(frames, p, 320, y, 90, y + 8, 12);
  await p.waitForFunction(() => new URL(location).searchParams.get("name") === "orbit", null, { timeout: 8000 })
    .catch(() => problems.push("the sweep did not open the next session"));
  await settle(frames, p, 8, 150);
  await note(p);
  await gif(b, frames, "swipe-phone.gif", 3000);
  await p.context().close();

  // --- a phone: the dashboard, a card's actions, a conversation scrolled
  p = await page(b, SMALL);
  await dash(p);
  frames = [];
  await frame(frames, p, 90);
  const card = await p.evaluate(() => {
    const c = [...document.querySelectorAll(".sess")].find((e) => e.textContent.includes("@atlas"));
    const r = c.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + 24) };
  });
  await finger(p, card.x, card.y);
  await frame(frames, p, 30);
  await p.touchscreen.tap(card.x, card.y);
  await finger(p, -1, -1);
  await settle(frames, p, 3, 90);
  await note(p);
  await p.goto(BASE + "/t?name=atlas");
  await sleep(4000);
  await frame(frames, p, 50);
  const mid = await p.evaluate(() => { const r = document.getElementById("hist").getBoundingClientRect(); return Math.round(r.top + r.height / 2); });
  await drag(frames, p, 180, mid - 60, 180, mid + 200, 8);
  await settle(frames, p, 2, 30);
  await drag(frames, p, 180, mid - 60, 180, mid + 200, 8);
  await settle(frames, p, 2, 40);
  await drag(frames, p, 180, mid + 180, 180, mid - 160, 8);
  await settle(frames, p, 3, 120);
  await note(p);
  await gif(b, frames, "scroll-phone.gif", 3000);
  await p.context().close();

  // --- the first thing in the README: the dashboard, a session's web view,
  // and the same session's terminal one tab away -- typed into, and back
  p = await page(b, { viewport: { width: 900, height: 520 }, deviceScaleFactor: 1 });
  await dash(p);
  frames = [];
  await frame(frames, p, 110);
  const c0 = await p.locator(".sess", { hasText: "@atlas" }).first().boundingBox();
  await moveTo(frames, p, Math.round(c0.x + 220), Math.round(c0.y + 22), 5);
  await frame(frames, p, 30);
  await p.goto(BASE + "/t?name=atlas");
  await sleep(4000);
  await finger(p, 670, 42);
  await frame(frames, p, 130);
  await clickOn(frames, p, "#tterm", 20);
  await p.waitForFunction(() => {
    const f = document.getElementById("term"), t = f && f.contentWindow && f.contentWindow.term;
    if (!t) return false;
    for (let i = 0; i < t.buffer.active.length; i++) if ((t.buffer.active.getLine(i).translateToString(true) || "").includes("stand-in agent")) return true;
    return false;
  }, null, { timeout: 20000 }).catch(() => problems.push("the terminal tab never showed the session's program"));
  await sleep(600);
  await frame(frames, p, 120);
  const tr = await p.locator("#term").boundingBox();
  await moveTo(frames, p, Math.round(tr.x + 200), Math.round(tr.y + tr.height - 120), 4);
  await p.mouse.down(); await p.mouse.up();
  const line = "run the tests again";
  for (let i = 0; i < line.length; i += 4) { await p.keyboard.type(line.slice(i, i + 4)); await sleep(120); await frame(frames, p); }
  await frame(frames, p, 40);
  await p.keyboard.press("Enter");
  await p.waitForFunction(() => {
    const t = document.getElementById("term").contentWindow.term;
    for (let i = 0; i < t.buffer.active.length; i++) if ((t.buffer.active.getLine(i).translateToString(true) || "").includes("6 passed")) return true;
    return false;
  }, null, { timeout: 10000 }).catch(() => problems.push("what was typed in the terminal tab did not reach the program"));
  await sleep(300);
  await frame(frames, p, 170);
  seen.push(await p.evaluate(() => {
    const t = document.getElementById("term").contentWindow.term, out = [];
    for (let i = 0; i < t.buffer.active.length; i++) out.push(t.buffer.active.getLine(i).translateToString(true));
    return out.join("\n");
  }));
  await clickOn(frames, p, "#thist", 20);
  await finger(p, -1, -1);
  await settle(frames, p, 4, 200);
  await note(p);
  await gif(b, frames, "modes-desktop.gif", 3000);
  await p.context().close();

  // --- a desktop browser: a path in an answer is a link; the file opens in
  // the viewer, with the tree of its folder beside it
  const SMALLDESK = { viewport: { width: 900, height: 600 }, deviceScaleFactor: 1 };
  p = await page(b, SMALLDESK);
  await p.goto(BASE + "/t?name=atlas");
  await sleep(4000);
  await p.evaluate(() => {
    const a = [...document.querySelectorAll("#hist a.fileref, #hist a.pathref")].find((x) => x.textContent.includes("docs/design.md"));
    if (a) a.scrollIntoView({ block: "center" });
  });
  await sleep(400);
  frames = [];
  await frame(frames, p, 70);
  const link = await p.evaluate(() => {
    const a = [...document.querySelectorAll("#hist a.fileref, #hist a.pathref")].find((x) => x.textContent.includes("docs/design.md"));
    if (!a) return null;
    const r = a.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  });
  if (!link) problems.push("the path in the answer is not a link");
  else {
    await moveTo(frames, p, link.x, link.y, 6);
    await frame(frames, p, 40);
    const [doc] = await Promise.all([p.context().waitForEvent("page", { timeout: 8000 }), p.mouse.click(link.x, link.y)]);
    await doc.waitForLoadState();
    await sleep(1500);
    await frame(frames, doc, 110);
    if (!(await doc.evaluate(() => document.body.classList.contains("tree")))) await clickOn(frames, doc, "#treebtn", 30);
    await settle(frames, doc, 4, 90);
    const other = doc.locator("#tree >> text=queue.md").first();
    if (await other.count()) {
      const r = await other.boundingBox();
      await moveTo(frames, doc, Math.round(r.x + 30), Math.round(r.y + r.height / 2), 5);
      await doc.mouse.down(); await doc.mouse.up();
      await settle(frames, doc, 6, 160);
    } else problems.push("the tree does not list the folder's other file");
    await finger(doc, -1, -1);
    await note(doc);
  }
  await gif(b, frames, "files-desktop.gif", 3000);
  await p.context().close();

  // --- notes on a selection, in a conversation: select, say what is wanted
  // of it, again on another passage, and they go to the agent as one message
  p = await page(b, SMALLDESK);
  await p.goto(BASE + "/t?name=atlas");
  await sleep(4000);
  frames = [];
  await sweep(frames, p, "#hist .e.asst .md p", "The queue holds 64 entries");
  await clickOn(frames, p, '#cmtbar button[data-k="expand"]', 40);
  await clickOn(frames, p, "#cmtadd", 50);
  await sweep(frames, p, "#hist .e.asst .md p", "The two for a cold cache fail");
  await clickOn(frames, p, '#cmtbar button[data-k="ask"]', 30);
  await typeIn(frames, p, "#cmttext", "is the cache shared between tests?");
  await clickOn(frames, p, "#cmtadd", 70);
  await clickOn(frames, p, "#cmtsend", 40);
  await finger(p, -1, -1);
  await settle(frames, p, 5, 180);
  await note(p);
  await gif(b, frames, "notes-conversation.gif", 3000);
  await p.context().close();

  // --- and in a file: the same, sent to the session that works there
  p = await page(b, SMALLDESK);
  await p.goto(BASE + "/file?path=" + encodeURIComponent(process.env.DESIGN));
  await sleep(2000);
  // Who a note on this file goes to is the server's to say, from the
  // sessions running; the fixture's are stand-ins that are not.
  await p.evaluate(() => {
    SESSION = { default: "atlas", why: "works in this folder", here: ["atlas"] };
    if (typeof cmtPeers === "function") cmtPeers();
  });
  await sleep(800);
  frames = [];
  await frame(frames, p, 70);
  await sweep(frames, p, "main p", "keeps at most 64 entries");
  await clickOn(frames, p, '#cmtbar button[data-k="explain"]', 30);
  await typeIn(frames, p, "#cmttext", "why 64?");
  await clickOn(frames, p, "#cmtadd", 60);
  await sweep(frames, p, "main p", "marked failed and stays listed");
  await clickOn(frames, p, '#cmtbar button[data-k="fix"]', 30);
  await typeIn(frames, p, "#cmttext", "say who is told");
  await clickOn(frames, p, "#cmtadd", 80);
  await clickOn(frames, p, "#cmtsend", 40);
  await finger(p, -1, -1);
  await settle(frames, p, 5, 180);
  await note(p);
  await gif(b, frames, "notes-file.gif", 3000);
  await p.context().close();
  await b.close();

  // --- nothing of the machine this ran on (rule 4)
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  for (const w of FORBID) {
    const re = new RegExp("(^|[^A-Za-z0-9_-])" + esc(w) + "($|[^A-Za-z0-9_-])");
    if (seen.some((t) => re.test(t))) problems.push("a page showed \u201c" + w + "\u201d, which is this machine's");
  }
  for (const f of ["harnesses.png", "modes-desktop.gif", "swipe-phone.gif", "scroll-phone.gif", "files-desktop.gif",
                   "notes-conversation.gif", "notes-file.gif"])
    if (!fs.existsSync(path.join(OUT, f))) problems.push(f + " was not written");
  console.log("  checked " + seen.length + " pages against " + FORBID.length + " names of this machine");
  for (const x of problems) console.log("  PROBLEM  " + x);
  process.exit(problems.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
