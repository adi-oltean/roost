// Screenshots of the new header and the source view, for a visual check.
const { chromium } = require(process.env.PW_PATH);
const { newPage, T, DEVICE } = require("./sim.js");
const BASE = process.env.BASE, DEMO = process.env.DEMO, OUT = process.env.OUT;
(async () => {
  const b = await chromium.launch();
  // desktop
  const p = await newPage(b, DEVICE === "desktop" ? { viewport: { width: 1100, height: 520 } } : {});
  await p.goto(BASE + "/"); await p.waitForTimeout(T(900));
  await p.screenshot({ path: OUT + "/dash.png" });
  await p.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/p.lean") + "&tree=1");
  await p.waitForTimeout(T(1200));
  await p.screenshot({ path: OUT + "/lean.png" });
  await p.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/d.json") + "&view=source&tree=1");
  await p.waitForTimeout(T(1200));
  await p.screenshot({ path: OUT + "/json-source.png" });
  // Records keyed by name: the shape that used to render as "{N keys}".
  // Full page, because the notes are below the table and the point is that
  // they are there rather than crushed into columns.
  const tall = await newPage(b, DEVICE === "desktop" ? { viewport: { width: 1100, height: 900 } } : {});
  await tall.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/nested.json") + "&tree=1");
  await tall.waitForTimeout(T(1200));
  await tall.screenshot({ path: OUT + "/json-nested.png", fullPage: true });
  await tall.close();
  // The terminal bar. The iframe will not load without ttyd, which is fine
  // -- the bar is what is being looked at, and it renders regardless.
  await p.goto(BASE + "/t?name=analysis");
  await p.waitForTimeout(T(1000));
  await p.screenshot({ path: OUT + "/termbar.png", clip: { x: 0, y: 0, width: 1100, height: 90 } });
  // the picker, open on the root
  await p.goto(BASE + "/"); await p.waitForTimeout(T(700));
  await p.click("#new"); await p.waitForTimeout(T(900));
  await p.screenshot({ path: OUT + "/picker.png" });
  // and on a phone, where it comes up from the bottom edge
  const ph = await newPage(b, {}, "phone");
  await ph.goto(BASE + "/"); await ph.waitForTimeout(T(700));
  await ph.click("#new"); await ph.waitForTimeout(T(900));
  await ph.screenshot({ path: OUT + "/picker-phone.png" });
  await ph.click("#ptgh"); await ph.waitForTimeout(T(900));
  await ph.screenshot({ path: OUT + "/picker-phone-github.png" });
  await ph.close();

  // phone, where the hint drops out and only the two icons remain
  const m = await newPage(b, {}, "phone");
  await m.goto(BASE + "/"); await m.waitForTimeout(T(900));
  await m.screenshot({ path: OUT + "/dash-phone.png" });
  // The history tab's message box, with a draft of two lines in it.
  for (const [dev, file] of [["phone", "say-phone.png"], ["desktop", "say.png"]]) {
    const s = await newPage(b, dev === "desktop" ? { viewport: { width: 1100, height: 520 } } : {}, dev);
    await s.route("**/api/ask?**", (route) => route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({ kind: "codex", state: "waiting", text: "codex is asking to run a command",
        command: "curl --url http://localhost:8310/api/ingest/upload --silent --form file=@build/global-brackets-v1.pdf" }) }));
    await s.goto(BASE + "/t?name=analysis&tab=hist"); await s.waitForTimeout(T(1200));
    // Empty first: one line, the buttons beside it the same height.
    await s.screenshot({ path: OUT + "/" + file.replace(".png", "-empty.png") });
    await s.fill("#saytext", "is the cache rebuilt yet?\nif not, start it and tell me when");
    await s.waitForTimeout(T(200));
    await s.screenshot({ path: OUT + "/" + file });
    await s.click("#cog"); await s.waitForTimeout(T(200));
    await s.screenshot({ path: OUT + "/" + file.replace(".png", "-cog.png"),
                         clip: { x: 0, y: 0, width: dev === "desktop" ? 1100 : 412, height: 140 } });
    await s.close();
  }
  // Notes on a document: a passage selected with the actions offered, then
  // one note added and another being written. A sheet on a phone, a column
  // on a desktop.
  for (const [dev, file] of [["phone", "notes-doc-phone"], ["desktop", "notes-doc"]]) {
    const n = await newPage(b, dev === "desktop" ? { viewport: { width: 1300, height: 700 } } : {}, dev);
    await n.route("**/api/peers", (route) => route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify([{ kind: "codex", name: "analysis", session: "", via: "dtach" }]) }));
    await n.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/t.md"));
    await n.waitForTimeout(T(1200));
    const pick = (i) => n.evaluate((i) => {
      const el = document.querySelectorAll("main p, main li, main td")[i];
      const r = document.createRange();
      r.selectNodeContents(el);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    }, i);
    await pick(0); await n.waitForTimeout(T(600));
    await n.screenshot({ path: OUT + "/" + file + "-bar.png" });
    await n.click('#cmtbar button[data-k="ask"]'); await n.waitForTimeout(T(300));
    await n.fill("#cmttext", "is this still true after the last run?");
    await n.click("#cmtadd"); await n.waitForTimeout(T(300));
    await pick(1); await n.waitForTimeout(T(600));
    await n.click('#cmtbar button[data-k="explain"]'); await n.waitForTimeout(T(400));
    await n.screenshot({ path: OUT + "/" + file + ".png" });
    await n.close();
  }
  // Prose and tables at each width, in the document viewer and the web view:
  // a table sits in the same column as the text around it.
  for (const w of ["read", "mid", "wide"]) {
    const t = await newPage(b, { viewport: { width: 1600, height: 900 } }, "desktop");
    await t.addInitScript((w) => { try { localStorage.setItem("roost.width", w); } catch (e) {} }, w);
    await t.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/t.md"));
    await t.waitForTimeout(T(1000));
    await t.screenshot({ path: OUT + "/tables-doc-" + w + ".png" });
    await t.goto(BASE + "/t?name=analysis");
    await t.waitForTimeout(T(1500));
    await t.screenshot({ path: OUT + "/tables-web-" + w + ".png" });
    await t.close();
  }
  if (require("fs").existsSync(DEMO + "/real.md")) for (const w of ["read", "mid", "wide"]) {
    const t = await newPage(b, { viewport: { width: 1063, height: 723 } }, "desktop");
    await t.addInitScript((w) => { try { localStorage.setItem("roost.width", w); } catch (e) {} }, w);
    await t.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/real.md"));
    await t.waitForTimeout(T(1200));
    await t.evaluate(() => {
      const h = [...document.querySelectorAll("main h2, main h3")].find((x) => /churn/i.test(x.textContent));
      if (h) h.scrollIntoView();
    });
    await t.waitForTimeout(T(300));
    await t.evaluate(() => {
      const l = [...document.querySelectorAll("main table a")].find((a) => /github/.test(a.href));
      if (l) l.scrollIntoView({ block: "center" });
    });
    await t.screenshot({ path: OUT + "/real-table-" + w + ".png" });
    const cell = await t.evaluate(() => {
      const td = document.querySelector("main table td");
      const cs = getComputedStyle(td), tb = td.closest("table");
      return { tdW: td.offsetWidth, tdScroll: td.scrollWidth, maxW: cs.maxWidth, ws: cs.whiteSpace,
               wrap: cs.overflowWrap, tableW: tb.offsetWidth, tableScroll: tb.scrollWidth,
               disp: getComputedStyle(tb).display, layout: getComputedStyle(tb).tableLayout };
    });
    console.log("REAL " + w, JSON.stringify(cell));
    await t.close();
  }
  await b.close();
  console.log("shots in " + OUT);
})();
