// The swipe between sessions, on a phone: the conversation follows the
// finger, the session coming in is shown from the copy kept ready, and what
// is kept is bounded -- five sessions, an hour each -- and can be turned off.
// Run through tests/swipe.sh (tests/browser.sh's disposable instance).
//
// The server's conversations are answered here: the fixture's sessions have
// none, and a check needs to say when an answer arrives -- "drawn before the
// server answered" is the point of keeping a copy.
const { chromium } = require(process.env.PW_PATH);
const { newPage, T, DEVICE, NET } = require("./sim.js");
const BASE = process.env.BASE;
let bad = 0;
const check = (label, got, want) => {
  const ok = want === undefined ? !!got : String(got) === String(want);
  if (!ok) bad++;
  console.log(`  ${ok ? "ok   " : "FAIL "} ${label}: ${got}`);
};
const MIN = 60 * 1000;
const ROWS = [
  { name: "term:first", label: "first", href: "t?name=first", dir: "/a", kind: "codex", state: "running" },
  { name: "democc", label: "democc2", href: "t?name=democc2", dir: "/b", kind: "claude", state: "claude" },
  { name: "term:demo", label: "demo", href: "t?name=demo", dir: "/b", kind: "codex", state: "running" },
  { name: "gone", label: "gone2", href: "", dir: "/c", kind: "claude", state: "dead" },
  { name: "term:n1", label: "n1", href: "t?name=n1", dir: "/d", kind: "codex", state: "running" },
  { name: "n2", label: "n22", href: "t?name=n22", dir: "/d", kind: "claude", state: "claude" }];

// A page with the server's conversations answered here. seen: {name: minutes
// ago}; store: sessionStorage to start with. Both written once, before the
// first page's script, not again on the pages a swipe opens.
async function open(b, { seen = {}, rowcur = {}, store = {} } = {}) {
  const p = await newPage(b);
  const w = { p, rev: {}, hits: [], held: null, errs: [] };
  p.on("pageerror", (e) => w.errs.push(e.message.slice(0, 160)));
  await p.addInitScript(([seen, rowcur, store]) => {
    if (localStorage.getItem("swtest")) return;
    localStorage.setItem("swtest", "1");
    const at = {};
    for (const k of Object.keys(seen)) at[k] = Date.now() - seen[k] * 60000;
    localStorage.setItem("roost.seen", JSON.stringify(at));
    localStorage.setItem("roost.rowcur", JSON.stringify(rowcur));
    for (const k of Object.keys(store)) sessionStorage.setItem(k, store[k]);
  }, [seen, rowcur, store]);
  const json = (route, body) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  await p.route("**/api/status", (route) => json(route, ROWS));
  await p.route("**/api/transcript?**", (route) => {
    const name = new URL(route.request().url()).searchParams.get("name");
    w.hits.push("where:" + name);
    return json(route, { file: "/conv/" + name });
  });
  await p.route("**/api/codex?**", async (route) => {
    const q = new URL(route.request().url()).searchParams;
    const name = (q.get("file") || "").split("/").pop(), rev = w.rev[name] || 1;
    // A long conversation, answered as the server does: the last `items`
    // of it, or everything from `from` on, and how many are older still.
    if (w.long && w.long[name]) {
      const total = w.long[name] + rev - 1;
      if (q.get("count")) { w.hits.push("count:" + name); return json(route, { total }); }
      w.hits.push("items:" + name);
      if (w.held && w.held.name === name) await w.held.gate;
      const from = q.get("from") !== null ? Math.max(0, +q.get("from")) : Math.max(0, total - (+q.get("items") || 30));
      let html = "";
      for (let i = from; i < total; i++)
        html += '<details class="e asst" data-k="asst" open><summary><span class="who">assistant</span></summary>'
          + '<div class="md"><p>entry ' + i + " of " + name + ": the orbit decays because of drag, and we pick 500 km "
          + "for margin, which is a sentence long enough to wrap over a few lines on a phone.</p></div></details>";
      w.hits.push("answered:" + name);
      // What the server puts in front of every answer for a large
      // transcript, whichever part of it was asked for.
      if (w.notice) html = '<div class="e out"><pre>Showing the end of a large transcript.</pre></div>' + html;
      return json(route, { html, total, from, more: from });
    }
    if (q.get("count")) { w.hits.push("count:" + name); return json(route, { total: 3 + rev }); }
    w.hits.push("items:" + name);
    if (w.held && w.held.name === name) await w.held.gate;
    const now = w.rev[name] || 1;
    const one = (t) => '<details class="e asst" data-k="asst" open><summary><span class="who">assistant</span></summary>'
      + '<div class="md"><p>' + t + "</p></div></details>";
    w.hits.push("answered:" + name);
    return json(route, { html: one("earlier in " + name) + one("conversation of " + name + " rev " + now),
                         total: 3 + now, from: 0, more: 0 });
  });
  w.cdp = await p.context().newCDPSession(p);
  w.kept = () => p.evaluate(() => Object.keys(sessionStorage).filter((k) => k.startsWith("roost.snap."))
    .map((k) => k.slice(11)).sort().join(","));
  w.until = async (fn, arg, ms = 9000) => p.waitForFunction(fn, arg, { timeout: T(ms) }).then(() => true, () => false);
  w.count = (h) => w.hits.filter((x) => x === h).length;
  // The finger: down, across in steps, and -- separately -- up.
  w.down = async (dx, steps = 6) => {
    const y = await p.evaluate(() => Math.round(document.getElementById("hist").getBoundingClientRect().top + 120));
    const x0 = dx < 0 ? 340 : 70;
    await w.cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: x0, y }] });
    for (let i = 1; i <= steps; i++)
      await w.cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: x0 + dx * i / steps, y: y + i }] });
    // The browser hands a move to the page with the next frame: looked at
    // sooner, the page is still one step behind the finger.
    await p.waitForTimeout(150);
  };
  w.up = () => w.cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  w.look = () => p.evaluate(() => {
    const h = document.getElementById("hist"), s = document.getElementById("swpane");
    const x = (el) => Math.round(new DOMMatrix(getComputedStyle(el).transform).m41);
    return { hist: x(h), on: !!s && s.classList.contains("on"),
             left: s ? Math.round(s.getBoundingClientRect().left) : null,
             text: s ? s.textContent.trim() : "", kept: s ? s.dataset.kept : "",
             width: window.innerWidth };
  });
  w.name = () => new URL(p.url()).searchParams.get("name");
  w.ready = () => w.until(() => !!sessionStorage.getItem("roost.rows"));
  return w;
}

(async () => {
  const b = await chromium.launch();
  console.log(`  device=${DEVICE} net=${NET}`);
  if (DEVICE !== "phone") { console.log("  the swipe is a phone's: run as phone"); process.exit(2); }

  // --- a session seen lately: kept ready, under the finger, there at once
  {
    const w = await open(b, { seen: { n22: 10 }, rowcur: { "/d": "n2" } });
    await w.p.goto(BASE + "/t?name=demo");
    check("a session seen within the hour is loaded behind the page",
          await w.until(() => !!sessionStorage.getItem("roost.snap.n22")));
    await w.ready();
    // A short drag, let go: it follows, then slides back, and nothing opens.
    await w.down(-40, 4);
    let at = await w.look();
    check("from its first pixels the conversation is under the finger", at.hist, -40);
    check("and the next session's is beside it", at.on + "/" + at.left, "true/" + (at.width - 40));
    await w.p.waitForTimeout(400);                     // not a flick
    await w.up();
    await w.p.waitForTimeout(500);
    at = await w.look();
    check("let go short of it, it slides back and stays", w.name() + "/" + at.hist + "/" + at.on, "demo/0/false");
    // The whole way.
    await w.down(-150);
    at = await w.look();
    check("further, both have moved with it", at.hist + "/" + at.left, "-150/" + (at.width - 150));
    check("what comes in is the session's conversation, from the copy kept",
          at.kept + "/" + at.text.includes("conversation of n22 rev 1"), "1/true");
    check("nothing has opened while the finger is down", w.name(), "demo");
    // From here the server does not answer for n22 until told to.
    let release;
    w.held = { name: "n22", gate: new Promise((r) => { release = r; }) };
    w.rev.n22 = 2;
    const before = w.count("answered:n22");
    await w.up();
    check("let go, it opens the session", await w.until(() => new URL(location).searchParams.get("name") === "n22", null, 4000));
    await w.until(() => document.getElementById("hist").textContent.includes("conversation of"), null, 3000);
    check("with its conversation up before the server has answered for it",
          (await w.p.evaluate(() => document.getElementById("hist").textContent.includes("conversation of n22 rev 1")))
          + "/" + (w.count("answered:n22") - before), "true/0");
    check("in place, not half way across", (await w.look()).hist, 0);
    release();
    check("then the page loads as it always did, and what is new replaces it",
          await w.until(() => document.getElementById("hist").textContent.includes("conversation of n22 rev 2")));
    check("the session left is now one of those kept ready",
          await w.until(() => !!sessionStorage.getItem("roost.snap.demo")));
    check("no page errors" + (w.errs.length ? " -- " + w.errs.join(" | ") : ""), w.errs.length, 0);
    await w.p.context().close();
  }

  // --- arriving: a long conversation is where it ends, and is not redrawn
  {
    const w = await open(b, { seen: { n22: 10 }, rowcur: { "/d": "n2" } });
    w.long = { n22: 400, demo: 400 };
    // A large transcript, as most are on the live machine: its answers all
    // begin with the same notice, so the longer one that follows a first
    // screenful does not end with what is up. It was replaced whole for
    // that -- a session that had said nothing, redrawn on every swipe to it.
    w.notice = true;
    // Every time the conversation is put up anew, and where it is scrolled
    // to, from the page's first script on.
    await w.p.addInitScript(() => {
      window.__draws = 0; window.__tops = [];
      document.addEventListener("DOMContentLoaded", () => {
        const h = document.getElementById("hist");
        if (!h) return;
        // An entry taken off the page is a redraw: what was being read is
        // gone and put back. Entries only added are not.
        new MutationObserver((ms) => {
          if (ms.some((m) => [...m.removedNodes].some((n) => n.nodeType === 1 && n.matches("details.e")))) window.__draws++;
        }).observe(h, { childList: true });
        // Where it is after each frame has been painted -- not on a timer,
        // which can look between a change of size and the page's answer to
        // it in the same frame, and report a place the conversation was
        // never shown at (31px short, once in seven runs on a slow link).
        const frame = () => requestAnimationFrame(() => {
          setTimeout(() => { window.__tops.push(Math.round(h.scrollHeight - h.scrollTop - h.clientHeight)); }, 0);
          frame();
        });
        frame();
      });
    });
    await w.p.goto(BASE + "/t?name=demo");
    await w.until(() => !!sessionStorage.getItem("roost.snap.n22"));
    await w.ready();
    await w.p.waitForTimeout(T(1500));
    await w.down(-150);
    await w.up();
    await w.until(() => new URL(location).searchParams.get("name") === "n22", null, 4000);
    await w.p.waitForTimeout(T(5000));
    const st = await w.p.evaluate(() => {
      const h = document.getElementById("hist");
      return { off: Math.round(h.scrollHeight - h.scrollTop - h.clientHeight), draws: window.__draws,
               worst: Math.max(...window.__tops), last: h.lastElementChild ? h.lastElementChild.textContent.slice(0, 12) : "",
               n: h.querySelectorAll("details.e").length };
    });
    console.log("  (arrival: " + JSON.stringify(st) + ")");
    {
      const c = await open(b);
      c.long = { n22: 400 };
      await c.p.goto(BASE + "/t?name=n22");
      await c.p.waitForTimeout(T(5000));
      const plain = await c.p.evaluate(() => {
        const h = document.getElementById("hist");
        return { off: Math.round(h.scrollHeight - h.scrollTop - h.clientHeight), n: h.querySelectorAll("details.e").length };
      });
      console.log("  (plain load: " + JSON.stringify(plain) + ")");
      // It ended 31px short: the line above the box appears after the
      // conversation, and takes that much off the bottom of it.
      check("a page opened plainly is at the very end of its conversation too", plain.off, 0);
      await c.p.context().close();
    }
    check("arrived, the conversation is at its end", st.off, 0);
    check("and was never anywhere else on the way", st.worst, 0);
    check("what the kept copy showed is never taken down and redrawn", st.draws, 0);
    check("while the older part of the conversation has come in above it", st.n, 180);
    check("under the one notice a large transcript carries", await w.p.evaluate(() =>
      document.querySelectorAll("#hist > div.e.out").length + "/" + document.getElementById("hist").firstElementChild.className), "1/e out");
    // And it is a working page: scrolled by its reader it stays where put,
    // and what the session says next appears at the end without a redraw.
    await w.p.evaluate(() => { const h = document.getElementById("hist");
      h.dispatchEvent(new MouseEvent("mousedown")); h.scrollTop = h.scrollHeight - h.clientHeight - 900; });
    await w.p.waitForTimeout(T(1200));
    check("scrolled up by its reader, it stays there", await w.p.evaluate(() => {
      const h = document.getElementById("hist"); return Math.round(h.scrollHeight - h.scrollTop - h.clientHeight); }), 900);
    await w.p.evaluate(() => { const h = document.getElementById("hist"); h.scrollTop = h.scrollHeight; });
    w.rev.n22 = 2;
    check("what the session says next is added at the end",
          await w.until(() => document.getElementById("hist").textContent.includes("entry 400 of n22"), null, 9000));
    check("without redrawing what was there", await w.p.evaluate(() => window.__draws), 0);
    check("no page errors" + (w.errs.length ? " -- " + w.errs.join(" | ") : ""), w.errs.length, 0);
    await w.p.context().close();
  }

  // --- arriving at a session at work: it has moved on since its copy was
  // kept, and what is still the same is not taken down. This is the case a
  // person meets: the sessions swiped between are the ones working.
  {
    const w = await open(b, { seen: { n22: 10 }, rowcur: { "/d": "n2" } });
    w.long = { n22: 400, demo: 400 };
    await w.p.addInitScript(() => {
      // The entries the page first shows, by what they say: each must
      // still be the very same element later, or it was redrawn. Watched
      // from before the page's own script, not from when the document has
      // loaded: on a slow link the server has answered by then, and "first"
      // was the conversation already brought up to date.
      window.__first = null; window.__blank = 0;
      new MutationObserver(() => {
        const h = document.getElementById("hist");
        if (!h) return;
        const es = [...h.querySelectorAll(":scope > details.e")];
        if (!es.length) { if (window.__first) window.__blank++; return; }
        if (!window.__first) window.__first = es.map((e) => [e.textContent.slice(0, 40), e]);
      }).observe(document, { childList: true, subtree: true });
    });
    await w.p.goto(BASE + "/t?name=demo");
    await w.until(() => !!sessionStorage.getItem("roost.snap.n22"));
    await w.ready();
    await w.p.waitForTimeout(T(1500));
    w.rev.n22 = 4;                      // three entries on, while it was not being looked at
    await w.down(-150);
    await w.up();
    await w.until(() => new URL(location).searchParams.get("name") === "n22", null, 4000);
    check("(it opens on the copy kept, which ends three entries back)",
          await w.until(() => !!window.__first && window.__first.length === 30 && /entry 399 of/.test(window.__first[29][0]), null, 4000));
    check("the three it has said since arrive", await w.until(() => document.getElementById("hist").textContent.includes("entry 402 of n22")));
    await w.p.waitForTimeout(T(3000));
    const st = await w.p.evaluate(() => {
      const h = document.getElementById("hist");
      const same = window.__first.filter(([t, e]) => e.isConnected && e.parentNode === h).length;
      const es = [...h.querySelectorAll(":scope > details.e")].map((e) => +(/entry (\d+) of/.exec(e.textContent) || [])[1]);
      return { same, blank: window.__blank, inOrder: es.every((v, i) => !i || v === es[i - 1] + 1), last: es[es.length - 1],
               off: Math.round(h.scrollHeight - h.scrollTop - h.clientHeight) };
    });
    console.log("  (a session that moved on: " + JSON.stringify(st) + ")");
    check("and what was up and is still part of it is the same elements, not put up again", st.same >= 27);
    check("the conversation was never taken down on the way", st.blank, 0);
    check("it reads in order, to its newest entry, at its end", st.inOrder + "/" + st.last + "/" + st.off, "true/402/0");
    check("no page errors" + (w.errs.length ? " -- " + w.errs.join(" | ") : ""), w.errs.length, 0);
    await w.p.context().close();
  }

  // --- a session not seen: nothing kept, the empty page it used to be
  {
    const w = await open(b);
    await w.p.goto(BASE + "/t?name=demo");
    await w.ready();
    await w.p.waitForTimeout(T(2500));
    check("a session not seen is not loaded ahead", w.hits.filter((h) => /:(n1|n22|first)$/.test(h)).length, 0);
    await w.down(-150);
    const at = await w.look();
    check("swept to, an empty page comes in under the finger, with its name", at.kept + "/" + at.text, "/@n1 \u2026");
    check("moving as far as the finger", at.hist + "/" + at.left, "-150/" + (at.width - 150));
    let release;
    w.held = { name: "n1", gate: new Promise((r) => { release = r; }) };
    await w.up();
    check("let go, it opens that session", await w.until(() => new URL(location).searchParams.get("name") === "n1", null, 4000));
    await w.until(() => !!document.getElementById("hist"), null, 3000);
    await w.p.waitForTimeout(T(1200));
    check("empty until the server answers", await w.p.evaluate(() =>
      document.getElementById("hist").textContent.includes("conversation of")), false);
    release();
    check("and filled when it does", await w.until(() =>
      document.getElementById("hist").textContent.includes("conversation of n1 rev 1")));
    // Back the other way, from the copy the page just left behind.
    await w.ready();
    await w.until(() => !!sessionStorage.getItem("roost.snap.demo"));
    await w.down(150);
    const back = await w.look();
    check("a sweep the other way brings the row before in from the left",
          back.hist + "/" + back.left + "/" + back.text.includes("conversation of demo"), "150/" + (150 - at.width) + "/true");
    // Pushed off to the right, the conversation used to make the page wider,
    // and a phone zooms out to fit a wider page.
    check("and the page is no wider for it", back.width, at.width);
    await w.up();
    check("and opens it", await w.until(() => new URL(location).searchParams.get("name") === "demo", null, 4000));
    check("no page errors" + (w.errs.length ? " -- " + w.errs.join(" | ") : ""), w.errs.length, 0);
    await w.p.context().close();
  }

  // --- bounded: five sessions, an hour each; kept up; and off at the cog
  {
    const junk = JSON.stringify({ file: "/conv/old", html: "<p>stale</p>", total: 1, flags: "m-" });
    const w = await open(b, { seen: { s1: 1, s2: 2, s3: 3, s4: 4, s5: 5, s6: 6, old: 61 },
                              store: { "roost.snap.old": junk, "roost.snap.s6": junk } });
    await w.p.goto(BASE + "/t?name=demo");
    await w.until(() => !!sessionStorage.getItem("roost.snap.s5"));
    await w.p.waitForTimeout(T(1500));
    const asked = [...new Set(w.hits.filter((h) => h.startsWith("where:") && h !== "where:demo"))].sort().join(",");
    check("the five seen most lately are loaded, and no more", asked, "where:s1,where:s2,where:s3,where:s4,where:s5");
    check("one seen over an hour ago is dropped, and one pushed out by newer ones", await w.kept(), "demo,s1,s2,s3,s4,s5");
    // Kept up: a conversation that has grown is fetched again, one that has not is only asked.
    const items = { s1: w.count("items:s1"), s2: w.count("items:s2") }, counts = w.count("count:s2");
    w.rev.s1 = 2;
    await w.p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    check("a kept conversation that has grown is brought up to date",
          await w.until(() => (sessionStorage.getItem("roost.snap.s1") || "").includes("conversation of s1 rev 2")));
    await w.until(() => false, null, 800);
    check("one that has not is asked its length and no more",
          (w.count("items:s1") - items.s1) + "/" + (w.count("items:s2") - items.s2) + "/" + (w.count("count:s2") > counts), "1/0/true");
    // Its hour up while the page is open.
    check("(s3 is kept until then)", await w.p.evaluate(() => !!sessionStorage.getItem("roost.snap.s3")));
    await w.p.evaluate(() => {
      const seen = JSON.parse(localStorage.getItem("roost.seen"));
      seen.s3 = Date.now() - 61 * 60000;
      localStorage.setItem("roost.seen", JSON.stringify(seen));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    check("a session's hour over, its copy goes", await w.until(() => !sessionStorage.getItem("roost.snap.s3")));

    // Off, at the dashboard's cog.
    await w.p.goto(BASE + "/");
    await w.p.click("#cog");
    check("the cog has the switch, on", await w.until(() => { const c = document.getElementById("mgpre"); return !!c && c.checked; }));
    await w.p.click("#mgpre");
    check("turned off there, what the tab kept is gone at once",
          (await w.p.evaluate(() => localStorage.getItem("roost.pre"))) + "/" + (await w.kept()), "0/");
    w.hits.length = 0;
    await w.p.goto(BASE + "/t?name=demo");
    await w.ready();
    await w.p.waitForTimeout(T(3000));
    check("off: nothing is loaded ahead", w.hits.filter((h) => !/:demo$/.test(h)).join(","), "");
    check("off: nothing is kept", await w.kept(), "");
    await w.down(-150);
    const at = await w.look();
    check("off: a sweep still follows the finger, to an empty page", at.hist + "/" + at.kept + "/" + at.text, "-150//@n1 \u2026");
    await w.up();
    check("off: and still opens the session", await w.until(() => new URL(location).searchParams.get("name") === "n1", null, 4000));
    await w.p.goto(BASE + "/");
    await w.p.click("#cog");
    check("the switch is still off after a reload", await w.until(() => { const c = document.getElementById("mgpre"); return !!c && !c.checked; }));
    await w.p.click("#mgpre");
    check("turned on again", await w.p.evaluate(() => localStorage.getItem("roost.pre")), null);
    await w.p.goto(BASE + "/t?name=demo");
    check("on again: the sessions seen lately are loaded behind the page once more",
          await w.until(() => !!sessionStorage.getItem("roost.snap.s1")));
    check("no page errors" + (w.errs.length ? " -- " + w.errs.join(" | ") : ""), w.errs.length, 0);
    await w.p.context().close();
  }

  await b.close();
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
