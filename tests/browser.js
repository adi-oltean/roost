// Drives the disposable roost in a real browser: the header controls, the
// raw/rendered toggle, and whether the highlighter actually colours Lean and
// JSON. Run through tests/browser.sh, which sets BASE and DEMO.
const { chromium } = require(process.env.PW_PATH);
const { newPage, T, DEVICE, NET } = require("./sim.js");
const BASE = process.env.BASE, DEMO = process.env.DEMO;
let bad = 0;
const check = (label, got, want) => {
  const ok = want === undefined ? !!got : String(got) === String(want);
  if (!ok) bad++;
  console.log(`  ${ok ? "ok   " : "FAIL "} ${label}: ${got}`);
};

(async () => {
  const b = await chromium.launch();
  console.log(`  device=${DEVICE} net=${NET}`);
  const p = await newPage(b);
  const errs = [];
  p.on("pageerror", (e) => errs.push(e.message.slice(0, 120)));
  p.on("console", (m) => { if (m.type() === "error") errs.push(m.text().slice(0, 120)); });

  // --- dashboard header
  await p.goto(BASE + "/");
  await p.waitForTimeout(T(800));
  check("roost icon visible", await p.isVisible("#home"));
  check("files icon visible", await p.isVisible("#files"));
  check("icons are side by side (files at the end)",
        await p.evaluate(() => {
          const h = document.getElementById("home").getBoundingClientRect();
          const f = document.getElementById("files").getBoundingClientRect();
          return f.left > h.right;
        }));
  check("header text has no refresh instruction",
        !(await p.textContent("#hdr")).includes("tap here"));
  // Which build is running, read off the header: at the right, before the buttons.
  const bld = await p.evaluate(() => {
    const b = document.getElementById("build"), r = b.getBoundingClientRect();
    const n = document.getElementById("new").getBoundingClientRect(), h = document.getElementById("home").getBoundingClientRect();
    const hdr = document.getElementById("hdr").getBoundingClientRect();
    return { text: b.textContent.trim(), title: b.title, shown: r.width > 0 && r.height > 0,
             // Against the buttons, not adrift in the middle: on a phone it
             // and the three of them are more than half the header.
             before: r.right <= n.left + 1 && r.left >= h.right, right: n.left - r.right < 16 && r.right > hdr.left + hdr.width / 2,
             line: Math.abs((r.top + r.bottom) / 2 - (n.top + n.bottom) / 2) < 8, fits: document.documentElement.scrollWidth <= window.innerWidth };
  });
  check("the header shows the build number, and says that is what it is (" + bld.text + ")", bld.shown && /^build #[0-9][0-9-]*$/.test(bld.text));
  check("at the right, before the buttons, on their line, and the page no wider for it (" + JSON.stringify(bld) + ")",
        bld.before && bld.right && bld.line && bld.fits);
  check("with the commit it is behind it", bld.title.startsWith("roost " + bld.text));
  // the roost icon refreshes in place
  await p.evaluate(() => { window.__r = 0;
    const o = window.fetch; window.fetch = (...a) => { window.__r++; return o(...a); }; });
  await p.click("#home");
  await p.waitForTimeout(T(600));
  check("roost icon refreshed without leaving", await p.evaluate(() => window.__r) > 0);
  check("still on the dashboard", new URL(p.url()).pathname, "/");
  // Left alone, it keeps up: a change on the server shows within the
  // refresh period, with no tap. The server's answer is passed through with
  // one card more -- here there are none yet -- which is the change to look for.
  await p.route("**/api/status", async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    if (Array.isArray(j)) j.push({ name: "laterstate", label: "LATER-STATE", kind: "claude", state: "dead" },
      // In a turn, only looking in on a job it started: a colour of its own.
      { name: "term:watcher", label: "WATCHER", kind: "codex", state: "running", cc: "watching", dir: "/w/watch" },
      { name: "term:worker", label: "WORKER", kind: "codex", state: "running", cc: "busy", dir: "/w/work" },
      { name: "term:idler", label: "IDLER", kind: "codex", state: "running", cc: "idle", dir: "/w/idle" });
    await route.fulfill({ response: r, body: JSON.stringify(j) });
  });
  let later = false;
  for (let i = 0; i < 40 && !later; i++) {
    await p.waitForTimeout(500);
    later = await p.evaluate(() => document.body.innerText.includes("LATER-STATE"));
  }
  check("left open, it shows a change within 20 seconds, untouched", later);
  const tone = (n) => p.evaluate((n) => {
    const c = document.querySelector('#list .sess[data-name="' + n + '"]');
    return c ? ["green", "pine", "blue", "purple", "gray"].filter((k) => c.classList.contains(k)).join(",")
               + "/" + getComputedStyle(c).backgroundColor : "no card";
  }, n);
  const [watch, work, idle] = [await tone("term:watcher"), await tone("term:worker"), await tone("term:idler")];
  check("a session only looking in on a job is neither the working colour nor the idle one",
        watch.split("/")[0] + " " + work.split("/")[0] + " " + idle.split("/")[0], "pine green blue");
  check("and the three are three different colours on the page",
        new Set([watch, work, idle].map((t) => t.split("/")[1])).size, 3);
  await p.unroute("**/api/status");
  await p.click("#home");
  await p.waitForTimeout(T(600));

  // the files icon opens the tree, in a tab of its own
  const [tab] = await Promise.all([p.waitForEvent("popup"), p.click("#files")]);
  await tab.waitForTimeout(T(1500));
  check("files icon opened a new tab", tab !== p && tab.url().includes("file"));
  check("the tab shows the tree", await tab.isVisible("#tree"));
  check("dashboard still open behind it", new URL(p.url()).pathname, "/");
  // the same drawing in both places: the tree branch of the glyph
  const BRANCH = "M12.6 9.2v9.2";
  check("file view toggle draws the files glyph",
        await tab.evaluate((b) => {
          const svg = document.querySelector("#treebtn svg");
          return !!svg && svg.innerHTML.includes(b);
        }, BRANCH));
  check("dashboard icon draws the same glyph",
        await p.evaluate((b) => {
          const svg = document.querySelector("#files svg");
          return !!svg && svg.innerHTML.includes(b);
        }, BRANCH));
  await tab.close();

  // --- the picker
  await p.goto(BASE + "/");
  await p.waitForTimeout(T(600));
  await p.click("#new");
  await p.waitForTimeout(T(700));
  check("picker opens", await p.isVisible("#picker"));
  check("it says where it looked and what it found",
        (await p.textContent("#pwhere")).includes("repositor"));
  const rows = () => p.evaluate(() =>
    [...document.querySelectorAll("#plist .prow")].map((r) => r.textContent));
  check("repositories are marked", (await rows()).some((r) => r.includes("alpharepo")));
  check("the tree shows the folder a nested repo lives in",
        (await rows()).some((r) => r.includes("work")));
  check("and the repo under it", (await rows()).some((r) => r.includes("beta")));
  check("rows are indented by depth", await p.evaluate(() => {
    const r = [...document.querySelectorAll("#plist .prow")];
    const pad = (x) => parseFloat(x.style.paddingLeft);
    const work = r.find((x) => x.textContent.startsWith("\u25be" + "work")
                            || x.textContent.includes("work"));
    const beta = r.find((x) => x.textContent.includes("beta"));
    return work && beta ? pad(beta) > pad(work) : false;
  }));
  // a twisty closes its folder without choosing it
  await p.evaluate(() => {
    const r = [...document.querySelectorAll("#plist .prow")]
      .find((x) => x.textContent.includes("work"));
    r.querySelector(".tw").click();
  });
  await p.waitForTimeout(T(400));
  check("closing a folder hides what is under it",
        !(await rows()).some((r) => r.includes("beta")));
  await p.fill("#pq", "beta");
  await p.waitForTimeout(T(500));
  check("search opens the branch again", (await rows()).some((r) => r.includes("beta")));
  await p.evaluate(() => {
    const r = [...document.querySelectorAll("#plist .prow")]
      .find((x) => x.textContent.includes("beta"));
    r.click();
  });
  await p.waitForTimeout(T(400));
  check("choosing it names the card", await p.inputValue("#pname"), "beta");
  check("the chosen row is marked", await p.evaluate(
    () => !!document.querySelector("#plist .prow.sel")));
  check("the action names the agent and the folder",
        (await p.textContent("#pgo")).includes("Claude Code in beta"));
  await p.click("#pcodex");
  await p.waitForTimeout(T(200));
  check("choosing codex changes the action",
        (await p.textContent("#pgo")).includes("codex in beta"));
  await p.click("#pclaude");
  await p.waitForTimeout(T(200));
  check("and back again", (await p.textContent("#pgo")).includes("Claude Code in beta"));
  await p.click("#pgo");
  await p.waitForTimeout(T(2500));
  check("picker closed", await p.isHidden("#picker"));
  check("a card appeared", await p.evaluate(() =>
    [...document.querySelectorAll("#list .row")].some((r) => r.dataset.name === "beta")));
  const card = () => p.evaluate(() => {
    const r = [...document.querySelectorAll("#list .row")]
      .find((x) => x.dataset.name === "beta");
    if (!r) return null;
    return { chip: (r.querySelector(".kind") || {}).textContent || "",
             caption: (r.querySelector("small") || {}).textContent || "",
             says: (r.textContent.match(/Claude Code/g) || []).length,
             text: r.textContent.replace(/\s+/g, " ").trim().slice(0, 200) };
  });
  const c = await card();
  check("the chip names the agent", c && c.chip, "Claude Code");
  check("the caption does not repeat it", c && !c.caption.includes("Claude Code"));
  check("so the card says it once", c && c.says, 1);
  if (c && c.says !== 1) console.log("        card text: " + c.text);

  // --- how long each session waited on you: on its own card, not one total.
  // tests/say_e2e.py has the server measure a real wait.
  // A card just made has no page until its session is up: wait for one,
  // rather than read the status once and fail when the start is slow.
  let page = "";
  for (let i = 0; i < 16 && !page; i++) {
    page = await p.evaluate(async () => {
      const st = await (await fetch("api/status")).json();
      const s = st.find((x) => (x.href || "").includes("name="));
      return s ? s.href.split("name=")[1] : "";
    });
    if (!page) await p.waitForTimeout(500);
  }
  check("a card with a session page to badge (" + page + ")", !!page);
  await p.route("**/api/waited**", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify({ total: 4320, count: 2, by: { [page]: 3600, nobody: 720 }, recent: [], open: {} }) }));
  await p.evaluate(() => refreshWaited());
  await p.click("#home");
  await p.waitForTimeout(T(1500));
  const badges = await p.evaluate(() => [...document.querySelectorAll("#list .waited")].map((b) =>
    b.closest(".row").dataset.name + ": " + b.textContent));
  check("a card says how long its session waited on you (" + badges.join(", ") + ")",
        badges.length === 1 && badges[0].endsWith("waited 1h 0m"));
  check("and no total in the header", await p.evaluate(() => !document.getElementById("waited")));
  await p.unroute("**/api/waited**");

  // --- a tap on a card shows what it can do, on top of it; it opens nothing.
  // Stop and End ask first.
  const stops = [];
  await p.route("**/api/stop?**", (route) => {
    stops.push(new URL(route.request().url()).searchParams.get("name"));
    return route.fulfill({ status: 200, contentType: "application/json",
                           body: JSON.stringify({ result: "stopped" }) });
  });
  check("no start or stop beside the cards any more", await p.evaluate(() =>
    !document.querySelector("#list .row > .start, #list .row > .stop")));
  // Found by its name, not marked: the list redraws as states change.
  const live = await p.evaluate(async () => {
    const st = await (await fetch("api/status")).json();
    const s = st.find((x) => (x.kind === "codex" ? x.state === "running" : x.state !== "dead"));
    return s ? s.name : null;
  });
  const cardSel = (n) => '#list .sess[data-name="' + n + '"]';
  const anyCard = await p.evaluate(() => (document.querySelector("#list .sess") || {}).dataset.name);
  const pagesBefore = p.context().pages().length;
  const cardBox = () => p.evaluate((sel) => {
    const c = document.querySelector(sel).getBoundingClientRect(), a = document.querySelector(sel + " .acts");
    const t = document.querySelector(sel + " .top").getBoundingClientRect(), r = a ? a.getBoundingClientRect() : null;
    return { h: Math.round(c.height), inLine: !!r && r.top >= c.top && r.bottom <= t.bottom + 12, right: !!r && c.right - r.right < 24 };
  }, cardSel(anyCard));
  const shut = await cardBox();
  await p.click(cardSel(anyCard) + " .name");
  await p.waitForTimeout(T(400));
  const opened = await cardBox();
  if (DEVICE === "desktop") {
    // With a mouse the actions sit at the right of the first line: the card
    // is no taller for them, so nothing below it moves under the pointer.
    check("on a desktop a click does not make the card taller (" + shut.h + " -> " + opened.h + "px)", opened.h, shut.h);
    check("its actions are at the right of its first line", opened.inLine && opened.right);
  } else {
    check("on a phone they are a row of their own, as there is no room beside the name", opened.h > shut.h);
  }
  check("a tap shows the card's actions", await p.evaluate((sel) =>
    [...document.querySelectorAll(sel + " .acts > button")].map((b) => b.textContent.trim()).join(","),
    cardSel(anyCard)), "open,start,stop,fork,rename,end");
  check("and opens nothing", p.context().pages().length, pagesBefore);
  await p.click("#hdr", { position: { x: 5, y: 5 } });
  await p.waitForTimeout(T(200));
  check("a tap elsewhere puts them away", await p.evaluate(() => !document.querySelector("#list .acts")));
  if (live) {
    await p.click(cardSel(live) + " .name");
    await p.waitForTimeout(T(300));
    const stopSel = cardSel(live) + " .acts .stop";
    await p.click(stopSel);
    await p.waitForTimeout(T(200));
    check("the first tap on stop only asks", (await p.textContent(stopSel)).trim(), "stop?");
    check("and stops nothing", stops.length, 0);
    await p.click(stopSel);
    await p.waitForTimeout(T(500));
    check("the second tap stops that card", stops.join(","), live);
    // The same press with the server slow, then failing (docs/async.md,
    // rules 1 to 5), as every button of a card's bar now is: it says what
    // it is doing and pulses, the others are held, and a failure is said
    // beside it and gives the buttons back as they were.
    await p.unroute("**/api/stop?**");
    let letGo;
    const gate = new Promise((r) => { letGo = r; });
    await p.route("**/api/stop?**", async (route) => {
      await gate;
      await route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: "the session would not stop" }) });
    });
    await p.click("#hdr", { position: { x: 5, y: 5 } });
    await p.click(cardSel(live) + " .name");
    await p.waitForTimeout(T(300));
    const bar = () => p.evaluate((sel) => {
      const b = document.querySelector(sel), acts = b.closest(".acts");
      return b.textContent.trim() + "/" + b.disabled + "/" + b.classList.contains("busy") + " others held:"
        + [...acts.querySelectorAll("button")].filter((x) => x !== b).every((x) => x.disabled)
        + " note:" + ((acts.querySelector(".still") || {}).textContent || "");
    }, stopSel);
    const wasOff = await p.evaluate((sel) => [...document.querySelector(sel).closest(".acts").querySelectorAll("button")].map((x) => x.disabled).join(), stopSel);
    await p.click(stopSel);
    await p.click(stopSel);
    await p.waitForTimeout(T(400));
    // Past three seconds the wait is counted beside it, as it should be: on
    // the slow link this look comes that late, and that is not a failure.
    check("a pressed stop says so, is held and pulses, and the bar's other buttons are held",
          (await bar()).replace(/note:still working… \d+ s$/, "note:"), "stopping…/true/true others held:true note:");
    letGo();
    await p.waitForTimeout(T(700));
    check("a failure is said beside it, and the button is itself again", await bar(), "stop/false/false others held:false note:not stopped: the session would not stop");
    check("with every button as it was before the press", await p.evaluate((sel) =>
      [...document.querySelector(sel).closest(".acts").querySelectorAll("button")].map((x) => x.disabled).join(), stopSel), wasOff);
  } else {
    console.log("        (no running card here to stop)");
  }
  await p.unroute("**/api/stop?**");
  await p.click("#hdr", { position: { x: 5, y: 5 } });

  // --- forks share their folder's row; a pill flips to one, so does a swipe
  // on a phone; End takes a card off, and asks first.
  const rowOf = (n) => p.evaluate((n) => {
    const r = [...document.querySelectorAll("#list .row")].find((x) => JSON.parse(x.dataset.names || "[]").includes(n));
    return r ? { names: JSON.parse(r.dataset.names), shown: r.dataset.name,
                 peers: [...r.querySelectorAll(".peer")].map((b) => b.dataset.name) } : null;
  }, n);
  await p.click(cardSel("beta") + " .name");
  await p.waitForTimeout(T(300));
  await p.click(cardSel("beta") + " .acts .fork");
  await p.waitForTimeout(T(200));
  check("fork asks which agent", await p.evaluate(() =>
    [...document.querySelectorAll('#list .acts button.agent')].map((b) => b.textContent).join(",")), "Claude Code,codex");
  // Pressed, with the server slow (docs/async.md, rules 1 to 5): it says
  // what it is doing and pulses, the other agent's button cannot be pressed
  // meanwhile, and past three seconds the wait is counted beside it. It said
  // "…" with the other button live, and two forks came of two presses.
  {
    let letGo, forks = 0;
    const gate = new Promise((r) => { letGo = r; });
    await p.route("**/api/fork?**", async (route) => { forks++; await gate; await route.continue(); });
    await p.click('#list .acts button.agent[data-agent="claude"]');
    await p.waitForTimeout(T(400));
    const during = () => p.evaluate(() => {
      const b = document.querySelector('#list .acts button.agent[data-agent="claude"]'), o = document.querySelector('#list .acts button.agent[data-agent="codex"]');
      return b.textContent + "/" + b.disabled + "/" + b.classList.contains("busy") + "/" + getComputedStyle(b).animationName
        + " other:" + o.disabled + " note:" + ((document.querySelector("#list .acts .still") || {}).textContent || "");
    });
    // (the count of the wait beside it, which the slow link reaches, is as it should be)
    check("a pressed fork says so, is held, and pulses; the other agent's button is held too",
          (await during()).replace(/note:still working… \d+ s$/, "note:"), "forking…/true/true/actbusy other:true note:");
    await p.click('#list .acts button.agent[data-agent="codex"]', { force: true, timeout: 1000 }).catch(() => {});
    await p.waitForTimeout(3600);
    check("a second press in the meantime asks for nothing more", forks, 1);
    check("past three seconds the wait is counted beside it", /^still working… [3-9] s$/.test((await during()).split("note:")[1]));
    letGo();                 // the route stays: let go, it passes every later fork straight on
  }
  await p.waitForTimeout(T(3500));
  let row = await rowOf("beta");
  const forked = row && row.names.find((n) => n !== "beta");
  check("the fork joins beta's row (" + (row && row.names.join(",")) + ")", !!row && row.names.length === 2);
  check("shown, with beta as a pill beside it", row && row.shown === forked && row.peers.join(), "beta");
  await p.click('#list .peer[data-name="beta"]');
  await p.waitForTimeout(T(400));
  row = await rowOf("beta");
  check("a tap on the pill flips the row to beta", row && row.shown, "beta");
  if (DEVICE === "phone") {
    const r = await p.evaluate(() => {
      const c = document.querySelector('#list .sess[data-name="beta"]').getBoundingClientRect();
      return { x: Math.round(c.left + c.width * 0.75), y: Math.round(c.top + c.height / 2) };
    });
    const cdp = await p.context().newCDPSession(p);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: r.x, y: r.y }] });
    for (let i = 1; i <= 6; i++)
      await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: r.x - i * 25, y: r.y }] });
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await p.waitForTimeout(T(500));
    row = await rowOf("beta");
    check("a swipe left on the phone flips to the next one", row && row.shown, forked);
  }
  await p.reload();
  await p.waitForTimeout(T(1500));
  row = await rowOf("beta");
  check("the row remembers which one it showed", row && row.shown, DEVICE === "phone" ? forked : "beta");
  // Sideways, a pill moves along its row: dragged to the card's other side,
  // the row's order flips, and stays flipped. A finger holds it first.
  const order0 = row && row.names.join(",");
  const g = await p.evaluate(() => {
    const r = [...document.querySelectorAll("#list .row")].find((x) => JSON.parse(x.dataset.names || "[]").includes("beta"));
    const pill = r.querySelector(".peer").getBoundingClientRect(), card = r.querySelector(".sess").getBoundingClientRect();
    return { x: Math.round(pill.left + pill.width / 2), y: Math.round(pill.top + Math.min(pill.height / 2, 30)),
             to: Math.round(pill.left > card.left ? card.left + 10 : card.right - 10) };
  });
  if (DEVICE === "phone") {
    const cdp = await p.context().newCDPSession(p);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: g.x, y: g.y }] });
    await p.waitForTimeout(500);
    for (let i = 1; i <= 10; i++)
      await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: Math.round(g.x + (g.to - g.x) * i / 10), y: g.y }] });
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  } else {
    await p.mouse.move(g.x, g.y);
    await p.mouse.down();
    for (let i = 1; i <= 10; i++) await p.mouse.move(g.x + (g.to - g.x) * i / 10, g.y);
    await p.mouse.up();
  }
  await p.waitForTimeout(T(1200));
  row = await rowOf("beta");
  const flipped = order0 ? order0.split(",").reverse().join(",") : "";
  check("dragging a pill to the card's other side reorders the row (" + order0 + " -> " + (row && row.names.join(",")) + ")",
        row && row.names.join(","), flipped);
  await p.reload();
  await p.waitForTimeout(T(1500));
  row = await rowOf("beta");
  check("and the new order is kept", row && row.names.join(","), flipped);
  // The card itself, by its grip: sideways past the pill puts the order back.
  const gg = await p.evaluate(() => {
    const r = [...document.querySelectorAll("#list .row")].find((x) => JSON.parse(x.dataset.names || "[]").includes("beta"));
    const grip = r.querySelector(".sess .grip").getBoundingClientRect(), pill = r.querySelector(".peer").getBoundingClientRect();
    const card = r.querySelector(".sess").getBoundingClientRect();
    // Far enough that the card's middle crosses the pill's.
    const shift = pill.left > card.left ? (pill.right - card.left) + 20 : -(card.right - pill.left) - 20;
    return { x: Math.round(grip.left + grip.width / 2), y: Math.round(grip.top + grip.height / 2), shift: Math.round(shift) };
  });
  if (DEVICE === "phone") {
    const cdp = await p.context().newCDPSession(p);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: gg.x, y: gg.y }] });
    for (let i = 1; i <= 12; i++)
      await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: Math.round(gg.x + gg.shift * i / 12), y: gg.y }] });
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  } else {
    await p.mouse.move(gg.x, gg.y);
    await p.mouse.down();
    for (let i = 1; i <= 12; i++) await p.mouse.move(gg.x + gg.shift * i / 12, gg.y);
    await p.mouse.up();
  }
  await p.waitForTimeout(T(1200));
  row = await rowOf("beta");
  check("the card, dragged sideways by its grip past the pill, reorders the row too",
        row && row.names.join(","), order0);
  await p.reload();
  await p.waitForTimeout(T(1500));
  row = await rowOf("beta");
  check("and that order is kept", row && row.names.join(","), order0);
  // Up and down, the same grip still moves the whole row, the fork going
  // with it: to the top if it is not there, else to the bottom. A second row
  // first -- a card for alpha, not started -- or there is nowhere to go and
  // the check proves nothing.
  const madeAlpha = await p.evaluate(async () => {
    const st = await (await fetch("api/status")).json();
    const b = st.find((x) => x.name === "beta");
    if (!b || !b.dir) return "no dir for beta";
    const path = b.dir.replace(/work\/beta$/, "alpha");
    const j = await (await fetch("api/session?agent=claude&start=0&path=" + encodeURIComponent(path),
                                 { method: "POST" })).json();
    return j.error || j.name;
  });
  await p.reload();
  await p.waitForTimeout(T(1500));
  const gv = await p.evaluate(() => {
    const rows = [...document.querySelectorAll("#list .row")];
    const r = rows.find((x) => JSON.parse(x.dataset.names || "[]").includes("beta"));
    const grip = r.querySelector(".sess .grip").getBoundingClientRect();
    const first = rows.indexOf(r) === 0, last = rows[rows.length - 1].getBoundingClientRect();
    return { x: Math.round(grip.left + grip.width / 2), y: Math.round(grip.top + grip.height / 2),
             to: Math.round(first ? last.bottom - 4 : rows[0].getBoundingClientRect().top + 4),
             first, n: rows.length };
  });
  if (gv.n > 1) {
    if (DEVICE === "phone") {
      const cdp = await p.context().newCDPSession(p);
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: gv.x, y: gv.y }] });
      for (let i = 1; i <= 12; i++)
        await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: gv.x, y: Math.round(gv.y + (gv.to - gv.y) * i / 12) }] });
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    } else {
      await p.mouse.move(gv.x, gv.y);
      await p.mouse.down();
      for (let i = 1; i <= 12; i++) await p.mouse.move(gv.x, gv.y + (gv.to - gv.y) * i / 12);
      await p.mouse.up();
    }
    await p.waitForTimeout(T(1200));
    await p.reload();
    await p.waitForTimeout(T(1500));
  }
  check("the grip dragged " + (gv.first ? "down" : "up") + " moves the whole row to the "
        + (gv.first ? "bottom" : "top") + ", kept (" + gv.n + " rows; second card: " + madeAlpha + ")",
        gv.n > 1 && await p.evaluate((first) => {
    const rows = document.querySelectorAll("#list .row");
    const r = first ? rows[rows.length - 1] : rows[0];
    return r ? JSON.parse(r.dataset.names || "[]").join(",") : "";
  }, gv.first), order0);
  if (forked) {
    if (row.shown !== forked) { await p.click('#list .peer[data-name="' + forked + '"]'); await p.waitForTimeout(T(300)); }
    await p.click(cardSel(forked) + " .name");
    await p.waitForTimeout(T(300));
    const endSel = cardSel(forked) + " .acts .end";
    await p.click(endSel);
    await p.waitForTimeout(T(200));
    check("the first tap on end only asks", (await p.textContent(endSel)).trim(), "end?");
    await p.click(endSel);
    await p.waitForTimeout(T(2500));
    row = await rowOf("beta");
    check("the second takes the card off; beta is alone again", row && row.names.join(), "beta");
    check("and says its definition is kept", (await p.textContent("#msg")).includes("kept in ~/.roost/ended"));
  }

  // --- repositories on GitHub, from the configured sources
  await p.click("#new");
  await p.waitForTimeout(T(1500));
  const prow = (t) => p.evaluate((t) => {
    const r = [...document.querySelectorAll("#plist .prow")]
      .find((x) => x.querySelector(".nm").textContent === t);
    return r ? { tags: [...r.querySelectorAll(".tag")].map((x) => x.textContent),
                 sel: r.classList.contains("sel") } : null;
  }, t);
  const ghHead = () => p.textContent("#pwhere");
  check("two tabs: this machine, and GitHub", await p.isVisible("#ptabs")
        && (await p.textContent("#ptlocal")).includes("this machine")
        && (await p.textContent("#ptgh")).includes("GitHub"));
  check("it opens on this machine", await p.evaluate(() =>
    document.getElementById("ptlocal").classList.contains("on")));
  check("whose tab shows no GitHub repository", (await prow("acme/widget")) === null);
  check("and offers a new repository", await p.isVisible("#pnew"));
  const dots = await prow("mydots");
  check("a clone in the tree is marked public", !!dots && dots.tags.includes("public"));
  check("a private one in the tree is not", !(await prow("beta")).tags.includes("public"));
  await p.click("#ptgh");
  await p.waitForTimeout(T(300));
  check("the GitHub tab names the sources", (await ghHead()).includes("acme, me"));
  check("and counts what is not cloned here", (await ghHead()).includes("4 not cloned here"));
  check("and shows no folder tree", (await prow("beta")) === null && (await prow("work")) === null);
  check("nor the new-repository button", await p.isHidden("#pnew"));
  check("its button says what it will do", await p.textContent("#pgo"), "choose one to clone");
  const site = await prow("acme/site.io"), widget = await prow("acme/widget");
  check("it lists them", !!site && !!widget);
  check("a public repository is marked public", !!site && site.tags.includes("public"));
  check("a private one carries no mark", !!widget && widget.tags.length === 0);
  check("an archived one says so", ((await prow("acme/old")) || { tags: [] }).tags.includes("archived"));
  check("one already on disk is not offered again", (await prow("me/dots")) === null);
  await p.fill("#pq", "widget");
  await p.waitForTimeout(T(500));
  check("search finds it on GitHub", !!(await prow("acme/widget")));
  check("and only what matches", (await prow("acme/site.io")) === null);
  await p.fill("#pq", "");
  await p.waitForTimeout(T(400));
  await p.evaluate(() => [...document.querySelectorAll("#plist .prow")]
    .find((x) => x.querySelector(".nm").textContent === "acme/site.io").click());
  await p.waitForTimeout(T(300));
  check("choosing one names the card, as a card name may be", await p.inputValue("#pname"), "site-io");
  check("and the action says it will clone",
        await p.textContent("#pgo"), "clone acme/site.io, start Claude Code");
  await p.click("#pgo");
  await p.waitForTimeout(T(3000));
  check("picker closed after cloning", await p.isHidden("#picker"));
  check("the clone has a card", await p.evaluate(() =>
    [...document.querySelectorAll("#list .row")].some((r) => r.dataset.name === "site-io")));
  await p.click("#new");
  await p.waitForTimeout(T(1500));
  check("reopened, it is back on this machine", await p.evaluate(() =>
    document.getElementById("ptlocal").classList.contains("on")) && await p.isVisible("#pnew"));
  check("cloned, it is in the tree", !!(await prow("site.io")));
  check("and marked public there", ((await prow("site.io")) || { tags: [] }).tags.includes("public"));
  await p.click("#ptgh");
  await p.waitForTimeout(T(300));
  check("and no longer offered from GitHub", (await ghHead()).includes("3 not cloned here")
        && (await prow("acme/site.io")) === null);
  await p.click("#pclose");
  await p.waitForTimeout(T(300));

  // --- a new repository, from the same picker
  await p.click("#new");
  await p.waitForTimeout(T(700));
  check("template choice hidden until asked", await p.isHidden("#ptmpll"));
  await p.click("#pnew");
  await p.waitForTimeout(T(200));
  check("new mode shows the template choice", await p.isVisible("#ptmpll"));
  check("and clears the name", await p.inputValue("#pname"), "");
  check("asks for a name first", await p.textContent("#pgo"), "name the new repository");
  check("and will not go without one", await p.isDisabled("#pgo"));
  await p.fill("#pname", "newproj");
  await p.waitForTimeout(T(200));
  check("the root is the parent by default",
        (await p.textContent("#pgo")).includes("create newproj in src"));
  await p.evaluate(() => [...document.querySelectorAll("#plist .prow")]
    .find((x) => x.textContent.includes("work")).click());
  await p.waitForTimeout(T(300));
  check("a plain folder can be the parent",
        (await p.textContent("#pgo")).includes("create newproj in work"));
  check("choosing it keeps the name", await p.inputValue("#pname"), "newproj");
  await p.evaluate(() => [...document.querySelectorAll("#plist .prow")]
    .find((x) => x.textContent.includes("work")).click());
  await p.waitForTimeout(T(300));
  check("tapping it again goes back to the root",
        (await p.textContent("#pgo")).includes("in src"));
  await p.click("#pgo");
  await p.waitForTimeout(T(2500));
  check("picker closed after creating", await p.isHidden("#picker"));
  check("the new repository has a card", await p.evaluate(() =>
    [...document.querySelectorAll("#list .row")].some((r) => r.dataset.name === "newproj")));

  // --- management, behind the cog: installed versions, who is behind, and a
  // restart that asks first. The panel is first opened on the real server;
  // then its answers are given here, to show sessions behind and a run in
  // progress -- tests/manage_unit.py and tests/test.sh cover what the
  // server does with the request.
  check("a cog is the last thing in the header", await p.evaluate(() =>
    document.querySelector("#hdr").lastElementChild.id), "cog");
  // The panel is there the moment the cog is pressed, with what the page
  // has; what the server is asked for says it is loading, then that it
  // could not be had, and fills in when it comes. It was the one word
  // "checking…" until every answer was in -- for good, with a slow server.
  let mgHold = null, mgFails = 1;
  await p.route("**/api/manage**", async (route) => {
    if (mgFails-- > 0) { await new Promise((r) => setTimeout(r, 1200)); return route.abort(); }
    await new Promise((r) => { mgHold = r; });
    await route.continue();
  });
  await p.click("#cog");
  await p.waitForTimeout(300);
  const cogNow = () => p.evaluate(() => ({
    heads: [...document.querySelectorAll("#manage .ag h2")].map((h) => h.textContent).join(","),
    claude: (document.querySelector('#manage .ag[data-agent="claude"] .ver') || {}).textContent || "",
    switches: document.querySelectorAll('#manage [data-agent="harnesses"] input').length, device: !!document.getElementById("mgpre"),
    all: document.getElementById("manage").textContent }));
  let cn = await cogNow();
  check("the cog's panel is drawn at once, before the server has answered: the harnesses' switches and this device's (" + cn.heads + ")",
        cn.heads.startsWith("Claude Code,codex,Harnesses,This device") && cn.switches === 8 && cn.device && !cn.all.includes("checking"));
  check("and what is still being asked for says so", cn.claude, "loading\u2026");
  await p.waitForFunction(() => /could not load/.test((document.querySelector('#manage .ag[data-agent="claude"] .ver') || {}).textContent || ""),
                          null, { timeout: T(6000) }).catch(() => {});
  cn = await cogNow();
  check("an answer that does not come is said, with the rest still there", cn.claude === "could not load \u2014 retrying" && cn.switches === 8);
  for (let i = 0; i < 40 && !mgHold; i++) await p.waitForTimeout(250);
  check("and it is asked for again", !!mgHold);
  if (mgHold) mgHold();
  await p.waitForFunction(() => /installed/.test((document.querySelector('#manage .ag[data-agent="claude"] .ver') || {}).textContent || ""),
                          null, { timeout: T(8000) }).catch(() => {});
  check("late, it fills in", (await cogNow()).claude.startsWith("installed 9.9.9"));
  await p.unroute("**/api/manage**");
  await p.click("#cog");
  await p.click("#cog");
  await p.waitForTimeout(T(2500));
  check("it opens a panel: both agents, the harnesses, this device's own switch, then the server's health", await p.evaluate(() =>
    [...document.querySelectorAll("#manage .ag h2")].map((h) => h.textContent).join(",")), "Claude Code,codex,Harnesses,This device,Health");
  // Harnesses: the two there always were, on and fixed; the others switched
  // on here, and offered for a new session only once they are installed too.
  const hs = () => p.evaluate(() => [...document.querySelectorAll('#manage [data-agent="harnesses"] input')].map((c) =>
    c.dataset.harness + ":" + (c.checked ? "on" : "off") + (c.disabled ? ":fixed" : "")).join(","));
  check("the harnesses there are, with Claude Code and codex on and fixed", await hs(), "claude:on:fixed,codex:on:fixed,grok:off,gemini:off,pi:off,copilot:off,opencode:off,opencode2:off");
  check("one whose program is not on this machine says so", await p.evaluate(() =>
    [...document.querySelectorAll('#manage [data-agent="harnesses"] label')].find((l) => l.textContent.includes("Grok")).textContent.trim()),
    "Grok Build beta \u2014 not installed here");
  check("every harness but Claude Code and codex is marked beta", await p.evaluate(() =>
    [...document.querySelectorAll('#manage [data-agent="harnesses"] label')].map((l) =>
      l.querySelector("input").dataset.harness + (l.querySelector(".beta") ? ":beta" : "")).join(",")),
    "claude,codex,grok:beta,gemini:beta,pi:beta,copilot:beta,opencode:beta,opencode2:beta");
  await p.click('#manage input[data-harness="grok"]');
  await p.waitForFunction(() => { const c = document.querySelector('#manage input[data-harness="grok"]'); return c && c.checked && !c.disabled; },
                          null, { timeout: T(8000) }).catch(() => {});
  check("switched on, it stays on when the panel is drawn again", await hs(), "claude:on:fixed,codex:on:fixed,grok:on,gemini:off,pi:off,copilot:off,opencode:off,opencode2:off");
  check("but is not offered for a new session while its program is missing", await p.evaluate(() =>
    typeof HARNESSES !== "undefined" ? HARNESSES.map((h) => h.name).join(",") : "?"), "claude,codex");
  await p.click('#manage input[data-harness="grok"]');
  await p.waitForFunction(() => { const c = document.querySelector('#manage input[data-harness="grok"]'); return c && !c.checked && !c.disabled; },
                          null, { timeout: T(8000) }).catch(() => {});
  check("and off again", await hs(), "claude:on:fixed,codex:on:fixed,grok:off,gemini:off,pi:off,copilot:off,opencode:off,opencode2:off");
  check("health is one line, and each check with its number", await p.evaluate(() => {
    const b = document.getElementById("mghealth");
    return !!b && !!b.querySelector(".hstate").textContent && b.querySelectorAll(".rows div").length >= 6; }));
  check("with the version of each that is installed", await p.evaluate(() =>
    [...document.querySelectorAll("#manage .ver b")].map((b) => b.textContent).join(",")), "9.9.9,9.9.9");
  await p.click("#cog");
  check("and closes again", await p.isHidden("#manage"));
  const mgPosts = [];
  let mgJob = { agent: "", scope: "", running: false, rows: [], at: 0 };
  const mgState = () => ({
    claude: { installed: "2.1.354", sessions: [
      { name: "a", label: "a2", running: true, version: "2.1.333", doing: "idle", behind: true },
      { name: "b", label: "b2", running: true, version: "2.1.354", doing: "idle", behind: false },
      { name: "c", label: "c2", running: false, version: "", doing: "", behind: false }] },
    codex: { installed: "0.175.0", sessions: [
      { name: "term:x", label: "x", running: true, version: "", doing: "", behind: false }] },
    job: mgJob });
  await p.route("**/api/manage**", async (route) => {
    if (route.request().method() === "POST") {
      mgPosts.push(new URL(route.request().url()).search);
      mgJob = { agent: "claude", scope: "behind", running: true, rows: [{ name: "a2", result: "restarted, now on 2.1.354" }], at: 1 };
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "started" }) });
    } else await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(mgState()) });
  });
  await p.click("#cog");
  await p.waitForTimeout(T(800));
  const agText = (a) => p.evaluate((a) => document.querySelector('#manage .ag[data-agent="' + a + '"]').textContent, a);
  check("it counts who is running and who is on an older version",
        (await agText("claude")).includes("installed 2.1.354 · 2 running, 1 on an older version"));
  check("and names them, with the version they are on", (await agText("claude")).includes("older: @a2 (2.1.333)"));
  check("with nobody behind, there is nothing to restart for that", await p.evaluate(() =>
    document.querySelector('#manage .ag[data-agent="codex"] button[data-scope="behind"]').disabled
    && !document.querySelector('#manage .ag[data-agent="codex"] button[data-scope="all"]').disabled));
  const behindBtn = '#manage .ag[data-agent="claude"] button[data-scope="behind"]';
  await p.click(behindBtn);
  await p.waitForTimeout(T(200));
  check("the first tap on a restart only asks", ((await p.textContent(behindBtn)).trim().endsWith("?")) && mgPosts.length === 0);
  await p.click(behindBtn);
  await p.waitForTimeout(T(800));
  check("the second asks the server for it: that agent, those behind", mgPosts.join(), "?agent=claude&scope=behind");
  check("while it runs, the panel says what has been done so far, and that it is going on",
        (await agText("claude")).includes("@a2restarted, now on 2.1.354") && (await agText("claude")).includes("restarting…"));
  check("and offers no second restart meanwhile", await p.evaluate(() =>
    [...document.querySelectorAll("#manage .btns button")].every((b) => b.disabled)));
  mgJob = { agent: "claude", scope: "behind", running: false, at: 1,
            rows: [{ name: "a2", result: "restarted, now on 2.1.354" }, { name: "b2", result: "skipped: already on 2.1.354" }] };
  await p.waitForTimeout(T(3200));
  check("when it finishes, every session is answered for and the buttons are back",
        (await agText("claude")).includes("@b2skipped: already on 2.1.354") && !(await agText("claude")).includes("restarting…")
        && await p.evaluate(() => !document.querySelector('#manage .ag[data-agent="claude"] button[data-scope="all"]').disabled));
  await p.unroute("**/api/manage**");
  await p.click("#cog");

  // --- rename: a card under another name. Asked in place of the buttons;
  // refused, with the reason, while the session runs; taken once stopped.
  const hasCard = (n) => p.evaluate((n) => !!document.querySelector('#list .sess[data-name="' + n + '"]'), n);
  const openActs = async (n) => {
    await p.click("#hdr", { position: { x: 5, y: 5 } });
    await p.waitForTimeout(T(200));
    await p.click(cardSel(n) + " .name");
    await p.waitForTimeout(T(300));
  };
  await openActs("newproj");
  await p.click(cardSel("newproj") + " .acts .rename");
  await p.waitForTimeout(T(200));
  check("rename asks for the name, with the present one in the box, selected",
        await p.evaluate(() => {
          const i = document.querySelector("#list .acts input.newname");
          return !!i && i.value === "newproj" && document.activeElement === i
            && i.selectionStart === 0 && i.selectionEnd === i.value.length;
        }));
  await p.fill("#list .acts input.newname", "proj-two");
  await p.keyboard.press("Enter");
  await p.waitForTimeout(T(1200));
  // Said beside the box: in the line at the top of the page only, a refusal
  // read as a button that had done nothing.
  const why = async () => (await p.textContent("#list .acts .why")).trim();
  check("a running session is not renamed at once: the reason is beside the box",
        (await why()).includes("it is running") && await p.isVisible("#list .acts .why")
        && await hasCard("newproj") && !(await hasCard("proj-two")));
  check("and the button now asks whether to stop it for that",
        (await p.textContent("#list .acts button.agent")).trim(), "stop & rename");
  check("the box stays, with what was typed", await p.inputValue("#list .acts input.newname"), "proj-two");
  await p.click('#list .acts button[title="back"]');
  await p.waitForTimeout(T(200));
  check("back puts the card's actions back, and stops nothing", await p.evaluate((sel) =>
    [...document.querySelectorAll(sel + " .acts > button")].map((b) => b.textContent.trim()).join(","),
    cardSel("newproj")), "open,start,stop,fork,rename,end");
  await p.click(cardSel("newproj") + " .acts .rename");
  await p.waitForTimeout(T(200));
  await p.fill("#list .acts input.newname", "not a name!");
  await p.click("#list .acts button.agent");
  await p.waitForTimeout(T(1000));
  check("a name that is not letters, digits, - and _ is refused, beside the box",
        (await why()).includes("letters, digits") && await hasCard("newproj"));
  await p.fill("#list .acts input.newname", "beta");
  await p.click("#list .acts button.agent");
  await p.waitForTimeout(T(1000));
  check("as is another card's name", (await why()).includes("already a card called beta"));
  const placeBefore = await p.evaluate(() => [...document.querySelectorAll("#list .row")].findIndex((r) => r.dataset.name === "newproj"));
  await p.fill("#list .acts input.newname", "proj-two");
  await p.click("#list .acts button.agent");
  await p.waitForTimeout(T(1000));
  check("a good name, and it says the session is running", (await why()).includes("it is running"));
  check("with the box still holding the keyboard, for a second Enter", await p.evaluate(() =>
    document.activeElement === document.querySelector("#list .acts input.newname")));
  await p.keyboard.press("Enter");
  await p.waitForTimeout(T(6000));
  check("a second Enter stops it, renames it and starts it again",
        (await p.textContent("#msg")).includes("renamed to @proj-two") && (await p.textContent("#msg")).includes("started again")
        && await hasCard("proj-two") && !(await hasCard("newproj")));
  check("and keeps its place on the dashboard",
        await p.evaluate(() => [...document.querySelectorAll("#list .row")].findIndex((r) => r.dataset.name === "proj-two")),
        placeBefore);

  // --- a document's own pictures are shown: a README's were alt text and tags
  await p.screenshot({ path: DEMO + "/embedded-shot.png", type: "png" });
  require("fs").writeFileSync(DEMO + "/pictured.md",
    "# Pictured\n\n![the whole page](embedded-shot.png)\n\n<p>\n<img src=\"embedded-shot.png\" width=\"120\" alt=\"small one\">\n"
    + "<img src=\"embedded-shot.png\" width=\"120\" alt=\"small two\">\n</p>\n\n![elsewhere](https://example.invalid/x.png)\n");
  await p.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/pictured.md"));
  await p.waitForTimeout(T(1500));
  // On a phone the tree, if it was left open, is the whole screen: the
  // document is what is looked at here.
  await p.evaluate(() => document.body.classList.remove("tree"));
  // They load as they come into view; each is brought there, and waited for
  // no longer than a slow link needs.
  for (let i = 0; i < 3; i++) await p.evaluate((i) => { const im = document.querySelectorAll("main img")[i]; if (im) im.scrollIntoView(); }, i);
  await p.waitForFunction(() => { const im = [...document.querySelectorAll("main img")]; return im.length > 0 && im.every((i) => i.complete && i.naturalWidth > 0); },
                          null, { timeout: T(20000) }).catch(() => {});
  const pics = await p.evaluate(() => {
    const im = [...document.querySelectorAll("main img")];
    const r = im.map((i) => i.getBoundingClientRect());
    return { n: im.length, drawn: im.every((i) => i.naturalWidth > 0), fits: r.length > 0 && r[0].width <= document.querySelector("main").clientWidth,
             small: r.length > 2 ? Math.round(r[1].width) : 0, row: r.length > 2 && Math.abs(r[1].top - r[2].top) < 2,
             src: document.querySelector("main").textContent.includes("<img") };
  });
  check("a markdown file's pictures are drawn: three of them, none from elsewhere (" + JSON.stringify(pics) + ")", pics.n === 3 && pics.drawn);
  check("the wide one within the page, the small ones at their width, side by side (" + JSON.stringify(pics) + ")",
        pics.fits && pics.small === 120 && pics.row && !pics.src);

  // --- raw / rendered toggle on a json file
  await p.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/d.json"));
  await p.waitForTimeout(T(1200));
  check("tree beside the document", await p.isVisible("#tree"));
  const rawLink = 'header a[href*="raw=1"]';
  check("raw link present", await p.isVisible(rawLink));
  const before = p.url();
  await p.click(rawLink);
  await p.waitForTimeout(T(1200));
  check("same page, not a new document", p.url() !== before && await p.isVisible("#tree"));
  check("source shown in place", await p.evaluate(
    () => !!document.querySelector("main pre.src code")));
  check("json coloured", await p.evaluate(
    () => document.querySelectorAll("main .hljs-attr, main .hljs-string, main .hljs-number").length) > 0);
  check("link now goes back", (await p.textContent('header a[href*="file?path="]')).trim(), "rendered");
  await p.click('header a[href*="file?path="]');
  await p.waitForTimeout(T(1000));
  check("back to the rendered view", await p.evaluate(
    () => !document.querySelector("main pre.src code") && !!document.querySelector("main table, main pre")));
  await p.goBack();
  await p.waitForTimeout(T(1000));
  check("history keeps the source view", await p.evaluate(
    () => !!document.querySelector("main pre.src code")));
  await p.reload();
  await p.waitForTimeout(T(1200));
  check("reload keeps the source view and the tree", await p.evaluate(
    () => !!document.querySelector("main pre.src code") && !!document.getElementById("tree")));

  // --- the session view
  const sess = await newPage(b);
  const serr = [];
  sess.on("pageerror", (e) => serr.push(e.message.slice(0, 120)));
  sess.on("console", (m) => { if (m.type() === "error") serr.push(m.text().slice(0, 120)); });
  await sess.goto(BASE + "/t?name=demo");
  await sess.waitForTimeout(T(3000));
  // Wider than the reader column the width buttons are in the bar; on a
  // phone all three widths are the same, so they would only cost a line.
  check(DEVICE === "phone" ? "no width buttons on a phone" : "width buttons in the bar",
        await sess.evaluate(() => getComputedStyle(document.getElementById("modes")).display),
        DEVICE === "phone" ? "none" : "flex");
  check("no back arrow either",
        await sess.evaluate(() => !document.querySelector('header a[href="terminals"]')));
  check("the roost mark is there",
        await sess.evaluate(() => !!document.querySelector("header a.home")));
  check("its tabs still work",
        await sess.evaluate(() => !!document.getElementById("tterm")
                                  && !!document.getElementById("thist")));
  check("the terminal is in the page",
        await sess.evaluate(() => !!document.querySelector("iframe")));
  // Compared with "yes": without a wanted value any non-empty string passed,
  // and a page that threw a dozen times reported itself clean.
  check("script ran clean",
        serr.filter((e) => !e.includes("WebSocket")).join(" | ") || "yes", "yes");
  // the pattern that decides whether a path in the terminal is offered
  const hits = await sess.evaluate(() => {
    const m = (line) => {
      TERM_NAME.lastIndex = 0;
      const r = TERM_NAME.exec(line);
      return r ? r[0] : "";
    };
    return {
      lean: m("edited work/proj-a/src/cert/branch_lean/LoopSourceSyntax.lean"),
      md: m("Added DESIGN-NOTES.md (+91 -0)"),
      version: m("upgraded to 0.16.11 today"),
      decimal: m("the ratio was 1.5 in the end"),
    };
  });
  check("a .lean path is offered whole", hits.lean,
        "work/proj-a/src/cert/branch_lean/LoopSourceSyntax.lean");
  check("a bare document name still is", hits.md, "DESIGN-NOTES.md");
  check("a version number is not a path", hits.version, "");
  check("nor is a decimal", hits.decimal, "");

  // --- the message box on the history tab. The routes are answered here,
  // so this is the page's behaviour alone; tests/say_e2e.py covers what the
  // server then types.
  const said = [];
  await sess.route("**/api/say?**", async (route) => {
    said.push(JSON.parse(route.request().postData() || "{}"));
    const no = said.length === 3;
    await route.fulfill({ status: no ? 409 : 200, contentType: "application/json",
      body: JSON.stringify(no ? { error: "@demo is waiting on a question in the terminal" }
                              : { result: "sent" }) });
  });
  await sess.route("**/api/paste?**", (route) => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({ path: "/x/.roost/paste/p.png", bytes: 70 }) }));
  // What the server says was sent from the page earlier -- another device,
  // or before a reload -- and the agent has not recorded yet.
  await sess.route("**/api/said?**", (route) => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({ said: [{ t: 1700000000, name: "demo",
                                    text: "sent from the other phone", images: [] }] }) }));
  await sess.reload();
  await sess.waitForTimeout(T(1500));
  // The view options sit behind a cog: hidden, shown on a click, hidden again.
  check("the view options start hidden", await sess.isHidden("#opts"));
  check("behind a cog", await sess.isVisible("#cog"));
  await sess.click("#cog");
  await sess.waitForTimeout(T(200));
  check("a click shows detailed, tool calls and .md", await sess.isVisible("#detailed")
        && await sess.isVisible("#noise") && await sess.isVisible("#mdbox"));
  // Text size, behind the cog: A+ makes the conversation's text larger, and
  // it is remembered. A phone starts a step up.
  check("text size starts at " + (DEVICE === "phone" ? "110%" : "100%"),
        (await sess.textContent("#fsval")).trim(), DEVICE === "phone" ? "110%" : "100%");
  const mdSize = () => sess.evaluate(() => {
    const d = document.createElement("div");
    d.className = "e asst";
    d.innerHTML = '<div class="md"><p>probe</p></div>';
    document.getElementById("hist").appendChild(d);
    const px = parseFloat(getComputedStyle(d.querySelector("p")).fontSize);
    d.remove();
    return px;
  });
  const fs0 = await mdSize();
  await sess.click("#fsup");
  await sess.click("#fsup");
  await sess.waitForTimeout(T(200));
  const fs2 = await mdSize();
  check("A+ twice makes the text larger (" + fs0.toFixed(1) + " -> " + fs2.toFixed(1) + "px)", fs2 > fs0 * 1.15);
  await sess.reload();
  await sess.waitForTimeout(T(1500));
  check("and it is remembered", (await mdSize()).toFixed(1), fs2.toFixed(1));
  await sess.click("#cog");
  await sess.waitForTimeout(T(200));
  await sess.click("#fsdown");
  await sess.click("#fsdown");
  await sess.waitForTimeout(T(200));
  check("A- brings it back", (await mdSize()).toFixed(1), fs0.toFixed(1));
  await sess.click("#cog");
  await sess.waitForTimeout(T(200));
  check("a second click hides them again", await sess.isHidden("#opts"));
  await sess.click("#tterm");
  await sess.waitForTimeout(T(200));
  check("no cog on the terminal tab", await sess.isHidden("#cog"));
  check("nor the width buttons", await sess.isHidden("#modes"));
  await sess.click("#thist");
  await sess.waitForTimeout(T(300));
  // The document viewer's three widths, in the bar's top right.
  if (DEVICE !== "phone") {
  const modes = await sess.evaluate(() => {
    const m = document.getElementById("modes").getBoundingClientRect();
    const h = document.querySelector("header").getBoundingClientRect();
    return { n: document.querySelectorAll("#modes button svg").length,
             right: h.right - m.right, top: m.top - h.top,
             on: [...document.querySelectorAll("#modes button.on")].map((b) => b.id).join() };
  });
  check("three width buttons on the web tab", modes.n, 3);
  check("at the right of the bar (" + modes.right.toFixed(0) + "px in)", modes.right < 30);
  check("on its first line (" + modes.top.toFixed(0) + "px down)", modes.top < 20);
  check("reader width is the default", modes.on, "readbtn");
  await sess.click("#widebtn");
  await sess.waitForTimeout(T(200));
  check("wide takes the whole window", await sess.evaluate(() =>
    document.body.classList.contains("wide")
    && document.getElementById("widebtn").classList.contains("on")
    && localStorage.getItem("roost.width") === "wide"));
  await sess.click("#midbtn");
  await sess.waitForTimeout(T(200));
  check("mid is a page and a half", await sess.evaluate(() =>
    document.body.classList.contains("mid") && !document.body.classList.contains("wide")));
  await sess.click("#readbtn");
  await sess.waitForTimeout(T(200));
  check("and back to the reader column", await sess.evaluate(() =>
    !document.body.classList.contains("mid") && !document.body.classList.contains("wide")));
  // An answer sits in the same middle column as everything else: a plain
  // margin of 0 once outranked the centring and left it at the left edge.
  const col = await sess.evaluate(() => {
    const h = document.getElementById("hist");
    const d = document.createElement("details");
    d.className = "e asst"; d.open = true;
    d.innerHTML = '<summary></summary><div class="md"><p>' + "words ".repeat(200)
      + "</p><table><tr><th>stage</th><td>" + "a long cell ".repeat(30) + "</td></tr></table>"
      + "<table><tr><th>check</th><td>ok</td></tr></table></div>";
    h.appendChild(d);
    const u = document.createElement("details");
    u.className = "e user"; u.open = true;
    u.innerHTML = '<summary></summary><div class="md"><p>go</p></div>';
    h.appendChild(u);
    const ub = u.querySelector(".md").getBoundingClientRect();
    const r = d.getBoundingClientRect(), hr = h.getBoundingClientRect();
    const th = d.querySelector("th");
    // Its text's own lines: the cell itself is as tall as the long one beside it.
    const rg = document.createRange();
    rg.selectNodeContents(th);
    const md = d.querySelector(".md").getBoundingClientRect();
    const small = d.querySelectorAll("table")[1].getBoundingClientRect();
    const out = { left: r.left - hr.left, right: hr.right - r.right,
                  thLines: rg.getClientRects().length,
                  tl: small.left - md.left, tr: md.right - small.right,
                  bubble: r.right - ub.right };
    d.remove(); u.remove();
    return out;
  });
  check("an answer is centred in the column (" + col.left.toFixed(0) + "px | "
        + col.right.toFixed(0) + "px)", col.left > 40 && Math.abs(col.left - col.right) < 24);
  check("a table header keeps its word whole (" + col.thLines + " lines)", col.thLines, 1);
  check("my message ends where the answer does (" + col.bubble.toFixed(0) + "px off)",
        Math.abs(col.bubble) < 4);
  check("a narrow table is centred too (" + col.tl.toFixed(0) + "px | " + col.tr.toFixed(0) + "px)",
        col.tl > 40 && Math.abs(col.tl - col.tr) < 4);
  }
  await sess.click("#tterm");
  await sess.waitForTimeout(T(200));
  await sess.click("#thist");
  await sess.waitForTimeout(T(300));
  check("web is the first tab", await sess.evaluate(() =>
    [...document.querySelectorAll("header .tab")].map((b) => b.textContent.trim()).join(",")),
    "web,terminal");
  check("and the one a session opens on", await sess.isVisible("#saytext"));
  check("no copy or img buttons in the bar", await sess.evaluate(() =>
    !document.getElementById("copy") && !document.getElementById("shot")));
  await sess.click("#tterm");
  await sess.waitForTimeout(T(400));
  check("no message box on the terminal tab", await sess.isHidden("#say"));
  check("the terminal tab is in the address", new URL(sess.url()).searchParams.get("tab"), "term");
  await sess.click("#thist");
  await sess.waitForTimeout(T(800));
  check("a message box under the history", await sess.isVisible("#saytext"));
  check("an earlier message shows, queued, after a reload", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .user.pending")]
      .some((e) => e.textContent.includes("sent from the other phone"))));
  check("with nothing in the box the button offers to keep going",
        (await sess.textContent("#saysend")).trim() + "/" + (await sess.isDisabled("#saysend")), "Keep going/false");
  await sess.fill("#saytext", "first line");
  check("and is Send again once there is something to send", (await sess.textContent("#saysend")).trim(), "Send");
  if (DEVICE === "phone") {
    await sess.press("#saytext", "Enter");
    await sess.type("#saytext", "second line");
    check("Enter on a phone is a new line, not a send", said.length, 0);
    await sess.click("#saysend");
  } else {
    await sess.press("#saytext", "Shift+Enter");
    await sess.type("#saytext", "second line");
    check("Shift+Enter is a new line, not a send", said.length, 0);
    await sess.press("#saytext", "Enter");
  }
  await sess.waitForTimeout(T(600));
  check("the message went, both lines", JSON.stringify(said[0] && said[0].text),
        JSON.stringify("first line\nsecond line"));
  const boxText = () => sess.inputValue("#saytext");
  // A plain textarea: an editable div broke Android keyboard composition
  // and committed every half-typed word again ("i in inc inco ...").
  check("the box is a plain textarea", await sess.evaluate(() =>
    document.getElementById("saytext").tagName), "TEXTAREA");
  check("the box is cleared", await boxText(), "");
  check("what was sent shows in the history", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .user.pending")]
      .some((e) => e.textContent.includes("second line"))));
  check("on the right, marked queued", await sess.evaluate(() => {
    const e = document.querySelector("#hist .user.pending");
    const h = document.getElementById("hist").getBoundingClientRect();
    const r = e.getBoundingClientRect();
    const mid = h.left + h.width / 2;
    return r.right > mid && r.left > h.left + 8
      && getComputedStyle(e, "::before").content.includes("queued");
  }));
  check("the tab is called web", (await sess.textContent("#thist")).trim(), "web");
  // It stays while the agent has not recorded it, however much else the
  // transcript gains -- and goes once a user turn carries its text.
  check("still there after the history refreshes", await sess.evaluate(() => {
    showPending();
    return [...document.querySelectorAll("#hist .user.pending")]
      .some((e) => e.textContent.includes("second line"));
  }));
  // Settled against what the transcript recorded, with times. Set the
  // evidence directly: this test session has no transcript to fetch it from.
  const fates = await sess.evaluate(() => {
    const now = Date.now() / 1000;
    sayPending = [];
    const a = pendingOf({ text: "Investigate more loop parity", t: now - 100, images: [] });
    const b = pendingOf({ text: "Status", t: now - 90, images: [] });
    const c = pendingOf({ text: "still waiting", t: now - 5, images: [] });
    sayPending.push(a, b, c);
    userTurns = [{ t: now - 99, text: "Investigate more l\noop parity" },
                 { t: now - 60, text: "a later message that did get in" }];
    showPending();
    const shown = (x) => sayPending.includes(x);
    return { lineBreak: shown(a), lost: shown(b) && b.el.classList.contains("lost"),
             lostLabel: getComputedStyle(b.el, "::before").content,
             queued: shown(c) && !c.el.classList.contains("lost") };
  });
  check("recorded with a line break inside a word, it still clears", !fates.lineBreak);
  check("passed over by a later message, it says not received", fates.lost);
  check("with how to deal with it", fates.lostLabel.includes("not received"));
  check("one with nothing after it stays queued", fates.queued);
  await sess.evaluate(() => sayPending.find((p) => p.el.classList.contains("lost")).el.click());
  check("tapping a not-received one dismisses it", await sess.evaluate(() =>
    !sayPending.some((p) => p.el.classList.contains("lost"))));
  check("a slash command is not queued", await sess.evaluate(() =>
    !queueable({ text: "/status", images: [] }) && queueable({ text: "status", images: [] })));
  // A short message is not cleared by a longer one that contains it -- what
  // made "go" vanish the moment it was sent -- and two of the same are two
  // messages: the first record settles the first only, the second stays
  // queued until its own record arrives.
  const gos = await sess.evaluate(() => {
    const now = Date.now() / 1000;
    sayPending = []; spentTurns.clear();
    userTurns = [{ t: now - 20, text: "Investigate why the run stalled, then go on" }];
    const a = pendingOf({ text: "go", t: now - 10, images: [] });
    const b = pendingOf({ text: "go", t: now - 8, images: [] });
    sayPending.push(a, b);
    showPending();
    const before = [sayPending.includes(a), sayPending.includes(b)];
    userTurns.push({ t: now - 9, text: "go" });
    showPending();
    const one = [sayPending.includes(a), sayPending.includes(b)];
    showPending();
    const again = sayPending.includes(b);
    userTurns.push({ t: now - 7, text: "go" });
    showPending();
    return { before, one, again, two: sayPending.includes(b),
             dom: document.querySelectorAll("#hist .user.pending").length };
  });
  check("a short message is not cleared by a longer one containing it",
        JSON.stringify(gos.before), "[true,true]");
  check("the first record settles the first of two", JSON.stringify(gos.one), "[false,true]");
  check("and not the second, however often it is looked at", gos.again);
  check("the second goes on its own record", !gos.two && gos.dom === 0);
  // The same message sent twice, the first lost and the second taken at
  // once: the record is the second's, and the first says not received --
  // and still does after the second has gone. Oldest-first gave the record
  // to the lost one and left the one that arrived "queued" for good.
  const resent = await sess.evaluate(() => {
    const now = Date.now() / 1000;
    sayPending = []; spentTurns.clear();
    const s1 = pendingOf({ text: "the long request", t: now - 1000, images: [] });
    const s2 = pendingOf({ text: "the long request", t: now - 20, images: [] });
    sayPending.push(s1, s2);
    userTurns = [{ t: now - 19, text: "the long request" }];
    showPending();
    const first = { s1lost: sayPending.includes(s1) && s1.el.classList.contains("lost"), s2gone: !sayPending.includes(s2) };
    showPending();
    const again = sayPending.includes(s1) && s1.el.classList.contains("lost");
    // Two of the same queued behind a busy agent, recorded long after both
    // were sent: the record is the first's, and the second is still queued.
    sayPending = []; spentTurns.clear();
    // Times well clear of the earlier checks': a bubble dismissed there is
    // remembered by its second, and one landing on it here would vanish.
    const g1 = pendingOf({ text: "go on", t: now - 7200, images: [] });
    const g2 = pendingOf({ text: "go on", t: now - 7190, images: [] });
    sayPending.push(g1, g2);
    userTurns = [{ t: now - 7100, text: "go on" }];
    showPending();
    const busy = { g1gone: !sayPending.includes(g1), g2queued: sayPending.includes(g2) && !g2.el.classList.contains("lost") };
    sayPending = []; userTurns = []; spentTurns.clear(); showPending();
    return { first, again, busy };
  });
  check("sent twice, the first lost: the second settles and the first says not received",
        resent.first.s2gone && resent.first.s1lost);
  check("and keeps saying so on the next look", resent.again);
  check("two queued behind a busy agent: the first record settles the first, the second waits ("
        + JSON.stringify(resent.busy) + ")", resent.busy.g1gone && resent.busy.g2queued);
  await sess.evaluate(() => { sayPending = []; userTurns = []; spentTurns.clear(); showPending(); });
  // Shown before the server answers, which for codex waits out the pause
  // before the Enter: held here for two seconds, the bubble must be up at once.
  let release;
  await sess.route("**/api/say?**", async (route) => {
    said.push(JSON.parse(route.request().postData() || "{}"));
    await new Promise((r) => { release = r; });
    await route.fulfill({ status: 200, contentType: "application/json",
                          body: JSON.stringify({ result: "sent" }) });
  });
  const nSaid = said.length;
  await sess.fill("#saytext", "go");
  await sess.click("#saysend");
  await sess.waitForTimeout(T(150));
  const early = await sess.evaluate(() => {
    const e = [...document.querySelectorAll("#hist .user.pending")].filter((x) => x.textContent.trim() === "go");
    return { n: e.length, label: e[0] ? getComputedStyle(e[0], "::before").content : "",
             box: document.getElementById("saytext").value };
  });
  check("the bubble is up before the server answers", early.n, 1);
  check("marked sending", early.label.includes("sending"));
  check("and the box is free at once", early.box, "");
  await sess.fill("#saytext", "go");
  await sess.click("#saysend");
  await sess.waitForTimeout(T(150));
  check("a second message meanwhile shows too", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .user.pending")].filter((x) => x.textContent.trim() === "go").length), 2);
  check("and waits for the first to go before it is sent", said.length - nSaid, 1);
  release();
  await sess.waitForTimeout(T(300));
  check("then it is sent", said.length - nSaid, 2);
  release();
  await sess.waitForTimeout(T(300));
  check("both marked queued once the server has them", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .user.pending")].filter((x) => x.textContent.trim() === "go"
      && getComputedStyle(x, "::before").content.includes("queued")).length), 2);
  // Back to the answers the rest of this run expects; it counts said[1..2].
  said.splice(nSaid);
  await sess.unroute("**/api/say?**");
  await sess.route("**/api/say?**", async (route) => {
    said.push(JSON.parse(route.request().postData() || "{}"));
    const no = said.length === 3;
    await route.fulfill({ status: no ? 409 : 200, contentType: "application/json",
      body: JSON.stringify(no ? { error: "@demo is waiting on a question in the terminal" }
                              : { result: "sent" }) });
  });
  await sess.evaluate(() => { sayPending = []; userTurns = []; spentTurns.clear(); showPending(); });
  await sess.setInputFiles("#sayfile", { name: "p.png", mimeType: "image/png",
    buffer: Buffer.from("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082", "hex") });
  await sess.waitForTimeout(T(600));
  check("an attached picture shows as a chip", await sess.evaluate(() =>
    document.querySelectorAll("#sayimgs img").length), 1);
  check("a picture alone can be sent", !(await sess.isDisabled("#saysend")));
  await sess.click("#saysend");
  await sess.waitForTimeout(T(600));
  check("it goes with the message",
        said[1] && said[1].images && said[1].images[0], "/x/.roost/paste/p.png");
  check("and the chip goes", await sess.evaluate(() =>
    document.querySelectorAll("#sayimgs img").length), 0);
  // Any file, not only a picture: it was dropped without a word.
  let pasteUrl = "";
  await sess.route("**/api/paste?**", (route) => {
    pasteUrl = route.request().url();
    return route.fulfill({ status: 200, contentType: "application/json",
      body: JSON.stringify({ path: "/x/.roost/pasted/r.md", bytes: 9 }) });
  });
  await sess.setInputFiles("#sayfile", { name: "review-v22.md", mimeType: "text/markdown",
                                         buffer: Buffer.from("# review\n") });
  await sess.waitForTimeout(T(600));
  check("a document attaches, shown by its name", await sess.evaluate(() =>
    (document.querySelector("#sayimgs .fname") || {}).textContent), "review-v22.md");
  check("uploaded with its extension", new URL(pasteUrl || "http://x/").searchParams.get("ext"), "md");
  await sess.click("#sayimgs .chip button");
  // A PDF dropped on the box, and one pasted on the terminal tab: pictures
  // were the only kind either took, and a PDF went nowhere without a word.
  await sess.evaluate(() => {
    const dt = new DataTransfer();
    dt.items.add(new File([new Uint8Array([37, 80, 68, 70])], "review-v22.pdf", { type: "application/pdf" }));
    document.getElementById("say").dispatchEvent(new DragEvent("drop", { dataTransfer: dt, bubbles: true, cancelable: true }));
  });
  await sess.waitForTimeout(T(600));
  check("a PDF dropped on the box attaches, by name", await sess.evaluate(() =>
    (document.querySelector("#sayimgs .fname") || {}).textContent), "review-v22.pdf");
  await sess.click("#sayimgs .chip button");
  await sess.click("#tterm");
  await sess.waitForTimeout(T(300));
  pasteUrl = "";
  await sess.evaluate(() => {
    const dt = new DataTransfer();
    dt.items.add(new File([new Uint8Array([37, 80, 68, 70])], "review-v22.pdf", { type: "application/pdf" }));
    document.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  });
  await sess.waitForTimeout(T(600));
  const pu = new URL(pasteUrl || "http://x/");
  check("a PDF pasted on the terminal tab is uploaded, with its extension",
        pu.searchParams.get("ext") + "," + (pu.searchParams.get("type") || "typed"), "pdf,typed");
  await sess.click("#thist");
  await sess.waitForTimeout(T(300));
  await sess.unroute("**/api/paste?**");
  // An upload says how far it has got. Over the slow link, through the real
  // route, a 1.5 MB file takes seconds; the note must pass through a
  // percentage on the way, not sit on one unchanging "uploading…".
  if (NET === "high") {
    await sess.setInputFiles("#sayfile", { name: "big.pdf", mimeType: "application/pdf",
                                           buffer: Buffer.alloc(1536 * 1024, 65) });
    const seen = new Set();
    for (let i = 0; i < 80; i++) {
      const t = await sess.textContent("#saymsg");
      const m = /(\d+)% \(/.exec(t || "");
      if (m) seen.add(+m[1]);
      if (!/uploading/.test(t || "") && seen.size) break;
      await sess.waitForTimeout(250);
    }
    const mid = [...seen].filter((p) => p > 0 && p < 100);
    check("a slow upload shows its progress (" + [...seen].join(",") + "%)", mid.length > 0);
    check("with a bar that fills", await sess.evaluate(() =>
      getComputedStyle(document.getElementById("saymsg")).getPropertyValue("--p") !== "" ));
  }
  await sess.route("**/api/paste?**", (route) => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({ path: "/x/.roost/paste/p.png", bytes: 70 }) }));
  // A picture pasted into the box itself: a real paste event carrying a file.
  const pasted = await sess.evaluate(() => {
    const bin = atob("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgAAAAAgABVKJPXQAAAABJRU5ErkJggg==");
    const f = new File([Uint8Array.from(bin, (c) => c.charCodeAt(0))], "p.png", { type: "image/png" });
    const dt = new DataTransfer();
    dt.items.add(f);
    const t = document.getElementById("saytext");
    t.focus();
    const ev = new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true });
    t.dispatchEvent(ev);
    return ev.defaultPrevented;
  });
  await sess.waitForTimeout(T(600));
  check("a pasted picture is taken by the box", pasted);
  check("and shows as a chip", await sess.evaluate(() =>
    document.querySelectorAll("#sayimgs img").length), 1);
  check("the attach button shows the count", (await sess.textContent("#sayattach")).trim(), "1");
  // The empty box is one line, and the buttons beside it are its height,
  // edge for edge. Typed into, the box grows; the buttons do not, and stay
  // at its bottom.
  const sizes = () => sess.evaluate(() => {
    const t = document.getElementById("saytext"), cs = getComputedStyle(t);
    const r = t.getBoundingClientRect();
    const btns = ["sayattach", "saysend", "saypaste"].map((id) => document.getElementById(id))
      .filter((b) => b && !b.hidden).map((b) => b.getBoundingClientRect());
    return { box: r.height, top: r.top, bottom: r.bottom,
             lines: (t.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)) / parseFloat(cs.lineHeight),
             btn: btns.map((b) => b.height), btop: btns.map((b) => b.top), bbottom: btns.map((b) => b.bottom) };
  });
  const s0 = await sizes();
  check("the empty box is one line tall (" + s0.lines.toFixed(2) + ")", s0.lines > 0.9 && s0.lines < 1.4);
  check("and every button beside it is its height (box " + s0.box.toFixed(1) + "px, buttons "
        + s0.btn.map((h) => h.toFixed(1)).join("/") + ")",
        s0.btn.length >= 2 && s0.btn.every((h) => Math.abs(h - s0.box) <= 0.1));
  check("edge for edge", s0.btop.every((t) => Math.abs(t - s0.top) <= 1) && s0.bbottom.every((b) => Math.abs(b - s0.bottom) <= 1));
  await sess.fill("#saytext", "one\ntwo\nthree\nfour");
  await sess.waitForTimeout(T(200));
  const s4 = await sizes();
  check("four lines: the box grows (" + s0.box.toFixed(0) + " -> " + s4.box.toFixed(0) + "px)", s4.box > s0.box * 2.2);
  check("the buttons keep their height", s4.btn.every((h, i) => Math.abs(h - s0.btn[i]) <= 0.5));
  check("and sit at the box's bottom", s4.bbottom.every((b) => Math.abs(b - s4.bottom) <= 1));
  await sess.fill("#saytext", "");
  await sess.waitForTimeout(T(200));
  check("emptied, it goes back to one line, the buttons' height", Math.abs((await sizes()).box - s0.box) <= 0.1);
  // No status line under the box: "sent /goal resume" and the like are not
  // shown at all -- that line lifted the whole bar and dropped it again. A
  // refusal still shows, as a banner under the header, and moves nothing.
  const barAt = () => sess.evaluate(() => ({
    box: document.getElementById("saytext").getBoundingClientRect().top,
    bar: document.getElementById("say").getBoundingClientRect().top,
    hdr: document.querySelector("header").getBoundingClientRect().bottom,
    note: (() => { const e = document.getElementById("saymsg"), n = e.getBoundingClientRect();
                   return { h: n.height, top: n.top, css: getComputedStyle(e).top + " " + getComputedStyle(e).position,
                            hdrVar: getComputedStyle(e).getPropertyValue("--hdr") }; })() }));
  await sess.evaluate(() => sayNote(""));          // whatever an earlier check left
  const b0 = await barAt();
  await sess.evaluate(() => sayNote("sent /goal resume"));
  await sess.waitForTimeout(T(150));
  const b1 = await barAt();
  check("a 'sent' note is not shown at all", b1.note.h, 0);
  await sess.evaluate(() => sayNote("@demo is waiting on a question in the terminal", true));
  await sess.waitForTimeout(T(150));
  const b2 = await barAt();
  await sess.evaluate(() => sayNote(""));
  await sess.waitForTimeout(T(150));
  const b3 = await barAt();
  check("a refusal shows, just under the header (" + b2.note.top.toFixed(0) + "px; header ends " + b2.hdr.toFixed(0)
        + "; " + b2.note.css + "; --hdr " + b2.note.hdrVar + ")",
        b2.note.h > 10 && b2.note.top >= b2.hdr - 1 && b2.note.top < b2.hdr + 40);
  check("and nothing moves the box (" + [b0, b1, b2, b3].map((x) => x.box.toFixed(1)).join(" / ") + ")",
        [b1, b2, b3].every((x) => Math.abs(x.box - b0.box) < 0.5 && Math.abs(x.bar - b0.bar) < 0.5));
  // A refusal clears itself: it stayed until something else replaced it.
  await sess.evaluate(() => sayNote("@demo is waiting on a question in the terminal", true));
  await sess.waitForTimeout(12600);
  check("a refusal clears itself after a while", await sess.evaluate(() =>
    document.getElementById("saymsg").textContent), "");
  // At a larger text size (A+), all of it scales together.
  const fsWas = await sess.evaluate(() => {
    const was = document.documentElement.style.getPropertyValue("--fs");
    document.documentElement.style.setProperty("--fs", "1.5"); sayGrow(); return was;
  });
  const sBig = await sizes();
  check("at 150% text the box and buttons still match (" + sBig.box.toFixed(1) + "px, buttons "
        + sBig.btn.map((h) => h.toFixed(1)).join("/") + ")",
        sBig.box > s0.box * 1.3 && sBig.btn.every((h) => Math.abs(h - sBig.box) <= 0.1));
  await sess.evaluate((was) => { document.documentElement.style.setProperty("--fs", was || "1"); sayGrow(); }, fsWas);
  await sess.click("#sayimgs .chip button");
  await sess.waitForTimeout(T(200));
  check("removing it clears the count", (await sess.textContent("#sayattach")).trim(), "");
  // A picture that arrives only as HTML with the image inline.
  await sess.evaluate(() => {
    const t = document.getElementById("saytext");
    t.value = ""; t.focus();
    const dt = new DataTransfer();
    dt.setData("text/html", '<img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgAAAAAgABVKJPXQAAAABJRU5ErkJggg==">');
    t.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  });
  await sess.waitForTimeout(T(600));
  check("a picture pasted as HTML is attached", await sess.evaluate(() =>
    document.querySelectorAll("#sayimgs img").length), 1);
  await sess.click("#sayimgs .chip button");
  // A paste the page cannot read is left to the browser, not cancelled:
  // cancelling it was what threw a phone's picture away.
  const leftAlone = await sess.evaluate(() => {
    const t = document.getElementById("saytext");
    const ev = new ClipboardEvent("paste", { clipboardData: new DataTransfer(),
                                             bubbles: true, cancelable: true });
    t.dispatchEvent(ev);
    return !ev.defaultPrevented;
  });
  check("an unreadable paste is left to the browser", leftAlone);
  // The clipboard button, against a real clipboard holding a picture.
  await sess.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const wrote = await sess.evaluate(async () => {
    try {
      // Drawn rather than decoded from a literal: the clipboard re-encodes
      // what it is given and refused the hand-made 1x1 PNG.
      const c = document.createElement("canvas");
      c.width = 8; c.height = 8;
      c.getContext("2d").fillRect(0, 0, 8, 8);
      const blob = await new Promise((r) => c.toBlob(r, "image/png"));
      await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
      return "yes";
    } catch (e) { return String(e); }
  });
  if (wrote === "yes" && await sess.isVisible("#saypaste")) {
    await sess.click("#saypaste");
    await sess.waitForTimeout(T(800));
    check("the clipboard button attaches the clipboard's picture", await sess.evaluate(() =>
      document.querySelectorAll("#sayimgs img").length), 1);
    await sess.click("#sayimgs .chip button");
  } else {
    console.log("        (clipboard button not exercised: " + wrote
                + ", visible=" + await sess.isVisible("#saypaste") + ")");
  }
  await sess.fill("#saytext", "yes");
  await sess.click("#saysend");
  await sess.waitForTimeout(T(600));
  check("a refusal is shown", (await sess.textContent("#saymsg")).includes("waiting on a question"));
  check("and the text is kept to send again", await boxText(), "yes");

  // Forward to…: choosing a target sends, and says so. It used to capture a
  // chip and stop, with its result written to an element this page has not
  // got -- nothing visibly happened. tests/say_e2e.py forwards for real.
  const fwd = [];
  await sess.route("**/api/peers", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify([{ kind: "claude", name: "other2", session: "other2", via: "dtach" },
                          { kind: "claude", name: "gone2", session: "gone2", via: "dtach" }]) }));
  await sess.route("**/api/slot/**", (route) => {
    const u = new URL(route.request().url());
    fwd.push(u.pathname.replace(/^.*\/api\/slot\//, "") + ":" + (u.searchParams.get("to") || u.searchParams.get("id")));
    const bad = u.searchParams.get("to") === "gone2";
    const body = u.pathname.endsWith("/dump")
      ? (bad ? { error: "target: no agent is running in @gone2" } : { result: "held for @other2", slot: "42" })
      : { result: "sent to @other2" };
    return route.fulfill({ status: bad ? 400 : 200, contentType: "application/json", body: JSON.stringify(body) });
  });
  await sess.reload();
  await sess.waitForTimeout(T(2000));
  await sess.selectOption("#toslot", "other2");
  await sess.waitForTimeout(T(800));
  check("choosing a target forwards: captured, then put in its box", fwd.join(","), "dump:other2,draft:42");
  check("and says so", await sess.evaluate(() => (document.querySelector(".toast") || {}).textContent || ""),
        "in @other2's message box — open it there and press Send");
  await sess.selectOption("#toslot", "gone2");
  await sess.waitForTimeout(T(800));
  check("a forward that cannot go says why", await sess.evaluate(() =>
    ((document.querySelector(".toast") || {}).textContent || "").includes("no agent is running in @gone2")));
  await sess.unroute("**/api/slot/**");
  await sess.unroute("**/api/peers");
  // The list while the server is slow, and when it fails (docs/async.md,
  // rules 6 to 8): it was empty with nothing said, and a failure left it
  // empty for good.
  {
    let letGo, calls = 0, mode = "hold";
    const gate = new Promise((r) => { letGo = r; });
    await sess.route("**/api/peers", async (route) => {
      calls++;
      if (mode === "hold") await gate;
      if (mode === "fail") return route.fulfill({ status: 500, contentType: "application/json", body: "{}" });
      return route.fulfill({ status: 200, contentType: "application/json",
                             body: JSON.stringify([{ kind: "claude", name: "late2", session: "late2", via: "dtach" }]) });
    });
    const opts = () => sess.evaluate(() => [...document.querySelectorAll("#toslot option")].slice(1)
      .map((o) => o.textContent.trim() + (o.disabled ? " [not to be chosen]" : "")).join(" | "));
    await sess.reload();
    await sess.waitForTimeout(T(1500));
    check("while the sessions to forward to have not arrived, the list says it is loading", await opts(), "loading sessions… [not to be chosen]");
    mode = "fail"; letGo();
    await sess.waitForTimeout(T(800));
    check("when they cannot be loaded, it says so, and that it is trying again", await opts(), "could not load sessions — retrying [not to be chosen]");
    const before = calls;
    mode = "ok";
    await sess.waitForFunction(() => [...document.querySelectorAll("#toslot option")].some((o) => o.value === "late2"), null, { timeout: T(9000) }).catch(() => {});
    check("and it is asked again until it has them: then they are the list (" + (calls - before) + " more asked)", await opts(), "↪ @late2");
    await sess.unroute("**/api/peers");
  }

  // The other end: a forward waiting for this page fills its box, under
  // what was already typed, ready to send -- and only once.
  let drafts = 1, takes = 0;
  await sess.route("**/api/draft**", (route) => {
    const take = route.request().url().includes("/api/draft/take");
    if (take) takes++;
    const body = take ? { draft: drafts-- > 0 ? { text: "[forwarded by @src2] the answer", from: "src2" } : null }
                      : { waiting: drafts > 0 };
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
  });
  await sess.fill("#saytext", "my note");
  await sess.waitForTimeout(T(5500));
  check("a forward to this page fills its box, under what was there", await boxText(),
        "my note\n\n[forwarded by @src2] the answer");
  check("ready to send", !(await sess.isDisabled("#saysend")));
  await sess.waitForTimeout(T(4500));
  check("and fills it once", takes, 1);
  await sess.unroute("**/api/draft**");
  await sess.fill("#saytext", "");

  // Comments: select a passage, comment on it, again on another, and both
  // go to the agent as one message -- each passage quoted, its comment under
  // it. Beside the column on a desktop, above the box on a phone.
  await sess.evaluate(() => {
    const d = document.createElement("details");
    d.className = "e asst"; d.open = true; d.id = "cmtfixture";
    d.innerHTML = '<summary></summary><div class="md"><p id="cp1">The orbit decays because of drag.</p>'
      + '<p id="cp2">We pick 500 km for margin.</p></div>';
    document.getElementById("hist").appendChild(d);
    d.scrollIntoView({ block: "center" });
  });
  const select = async (pid) => {
    await sess.evaluate((pid) => {
      const r = document.createRange();
      r.selectNodeContents(document.getElementById(pid));
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    }, pid);
    await sess.waitForTimeout(T(500));
    return sess.isVisible("#cmtbar");
  };
  const act = async (k) => { await sess.click('#cmtbar button[data-k="' + k + '"]'); await sess.waitForTimeout(T(250)); };
  // Ask: a box for the question, quoting the passage.
  const offered = await select("cp1");
  check("selecting a passage offers the actions", offered);
  check("Ask, Explain, Expand, Fix and Mark", await sess.evaluate(() =>
    [...document.querySelectorAll("#cmtbar button")].filter((b) => !b.classList.contains("gone"))
      .map((b) => b.textContent.trim()).join(",")), "Ask,Explain,Expand,Fix,Mark ▾");
  if (offered) await act("ask");
  check("Ask opens a box quoting it", (await sess.textContent("#cmtq")).trim(), "The orbit decays because of drag.");
  await sess.fill("#cmttext", "why drag?");
  await sess.click("#cmtadd");
  await sess.waitForTimeout(T(200));
  // Explain: the box opens too, ready for a note -- and goes without one.
  if (await select("cp2")) await act("explain");
  check("Explain opens the note box, cursor in it", await sess.evaluate(() =>
    !document.getElementById("cmtnew").classList.contains("gone")
    && document.activeElement === document.getElementById("cmttext")));
  await sess.click("#cmtadd");
  await sess.waitForTimeout(T(200));
  check("and adds without a note", await sess.locator("#cmtlist .cmt").count(), 2);
  // Mark: incorrect / needs fixing, behind one more tap, with a note.
  if (await select("cp1")) { await act("mark"); await act("wrong"); }
  await sess.fill("#cmttext", "drag is negligible at 500 km");
  await sess.click("#cmtadd");
  await sess.waitForTimeout(T(200));
  check("Mark offers incorrect, and it is marked", await sess.locator("#cmtlist .cmt.k-wrong").count(), 1);
  check("all three waiting to go together", (await sess.textContent("#cmtsend")).trim(), "Send 3 notes");
  const where = await sess.evaluate(() => {
    const c = document.getElementById("cmts").getBoundingClientRect();
    const col = document.querySelector("#cmtfixture .md").getBoundingClientRect();
    const say = document.getElementById("say").getBoundingClientRect();
    return { side: document.getElementById("cmts").classList.contains("side"),
             clear: c.left >= col.right - 1, above: c.bottom <= say.top + 1 };
  });
  if (DEVICE === "phone") check("on a phone, above the message box", !where.side && where.above);
  else check("on a desktop, in the margin beside the column", where.side && where.clear);
  const nComments = said.length;
  await sess.click("#cmtsend");
  await sess.waitForTimeout(T(1500));
  const msg = (said[said.length - 1] || {}).text || "";
  check("sent as one message", said.length - nComments, 1);
  const worded = msg.includes("1. Question about: “The orbit decays because of drag.”\n   why drag?")
        && msg.includes("2. Explain this: “We pick 500 km for margin.”")
        && msg.includes("3. This is incorrect -- check it and correct it: “The orbit decays because of drag.”\n   drag is negligible at 500 km");
  check("each one says what is asked, of which passage" + (worded ? "" : " -- got " + JSON.stringify(msg)), worded);
  check("and the margin is cleared", await sess.locator("#cmtlist .cmt").count(), 0);
  check("the message shows as mine in the conversation", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .e.user.pending")].some((e) => e.textContent.includes("why drag?"))));
  await sess.evaluate(() => { const f = document.getElementById("cmtfixture"); if (f) f.remove(); });

  // A message the agent proposes for another session (docs/tell.md): a
  // block beginning "/tell @name" gets a button that sends it there, as
  // this session's, when its owner presses it -- and not before.
  await sess.evaluate(() => {
    const mk = (cls, id, inner) => { const d = document.createElement("details"); d.className = "e " + cls; d.open = true; d.id = id;
      d.innerHTML = '<summary></summary><div class="md">' + inner + "</div>"; document.getElementById("hist").appendChild(d); return d; };
    mk("asst", "tellfix", '<p>Done. The reviewer should look at it:</p><pre class="code">/tell @reviewer\nPlease review the retry change.\nIt is in client/upload.py.</pre>'
      + "<p>/tell @other one line for the other</p><p>and /tell @nobody in the middle of a sentence is not one</p>").scrollIntoView({ block: "center" });
    mk("user", "tellmine", '<pre class="code">/tell @reviewer\nmy own words are not an offer</pre>');
    tellOffers();
  });
  const tellBtns = () => sess.evaluate(() => [...document.querySelectorAll("#hist .telloffer")].map((w) =>
    (w.closest(".e").id) + ":" + w.querySelector("button").textContent + "/" + w.querySelector("button").disabled + "/"
    + w.querySelector("button").classList.contains("busy") + "/" + getComputedStyle(w.querySelector("button")).animationName
    + " note:" + w.querySelector(".gonote").textContent));
  check("a block that begins /tell @name in an answer gets a button to send it, and a line of its own does; nothing else",
        JSON.stringify(await tellBtns()), JSON.stringify(["tellfix:Send to @reviewer/false/false/none note:", "tellfix:Send to @other/false/false/none note:"]));
  const told = [];
  let tellGo, tellAnswer = { result: "sent" };
  const tellRoute = async (route) => {
    const u = new URL(route.request().url());
    told.push({ to: u.searchParams.get("name"), from: u.searchParams.get("from"), text: JSON.parse(route.request().postData() || "{}").text });
    await new Promise((r) => { tellGo = r; });
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(tellAnswer) });
  };
  await sess.route("**/api/say?**", tellRoute);
  const nSaidTell = said.length;
  await sess.click("#tellfix .telloffer button");
  await sess.waitForTimeout(400);
  check("nothing was sent until it was pressed; pressed, it says so, is held and pulses", (await tellBtns())[0], "tellfix:sending…/true/true/goalbusy note:");
  check("what goes is the block's message, whole, to the session named, as this one's",
        JSON.stringify(told), JSON.stringify([{ to: "reviewer", from: await sess.evaluate(() => NAME), text: "Please review the retry change.\nIt is in client/upload.py." }]));
  tellGo();
  await sess.waitForTimeout(T(500));
  check("sent, it says where, and offers to send again", (await tellBtns())[0], "tellfix:Send again to @reviewer/false/false/none note:sent to @reviewer");
  tellAnswer = { error: "@other is waiting on a question in the terminal: answer it there first, then send" };
  await sess.click("#tellfix p .telloffer button");
  for (let i = 0; i < 20 && told.length < 2; i++) await sess.waitForTimeout(100);
  tellGo();
  await sess.waitForTimeout(T(500));
  check("a refusal is said beside it, in the server's words, and the button is given back", (await tellBtns())[1],
        "tellfix:Send to @other/false/false/none note:not sent: @other is waiting on a question in the terminal: answer it there first, then send");
  check("and none of it went as a message to this session", said.length, nSaidTell);
  await sess.unroute("**/api/say?**", tellRoute);
  await sess.evaluate(() => { for (const id of ["tellfix", "tellmine"]) { const f = document.getElementById(id); if (f) f.remove(); } });

  // A passage, forwarded: the box a note is written in has a list of the
  // other sessions at its foot. Left alone, the note is this session's as
  // before; with one chosen, the passage goes there instead, as this
  // session's, when the notes are sent.
  const peersRoute = (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify([{ kind: "claude", name: "reviewer" }, { kind: "codex", name: "other" }, { kind: "claude", name: "demo" }]) });
  await sess.route("**/api/peers", peersRoute);
  await sess.evaluate(async () => {
    await loadPeers();
    const d = document.createElement("details");
    d.className = "e asst"; d.open = true; d.id = "cmtfixture";
    d.innerHTML = '<summary></summary><div class="md"><p id="cp1">The orbit decays because of drag.</p><p id="cp2">We pick 500 km for margin.</p></div>';
    document.getElementById("hist").appendChild(d);
    d.scrollIntoView({ block: "center" });
  });
  const fwdPosts = [];
  const fwdRoute = async (route) => {
    const u = new URL(route.request().url());
    fwdPosts.push({ to: u.searchParams.get("name"), from: u.searchParams.get("from"), text: JSON.parse(route.request().postData() || "{}").text });
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "sent" }) });
  };
  await sess.route("**/api/say?**", fwdRoute);
  if (await select("cp1")) await act("explain");
  check("the note box offers the other sessions at its foot, none chosen", await sess.evaluate(() => {
    const s = document.getElementById("cmtfwd");
    return [...s.options].map((o) => o.value).join(",") + "|" + s.value; }), ",reviewer,other|");
  await sess.selectOption("#cmtfwd", "reviewer");
  await sess.fill("#cmttext", "does this hold at 300 km?");
  await sess.click("#cmtadd");
  await sess.waitForTimeout(T(200));
  if (await select("cp2")) await act("ask");
  await sess.fill("#cmttext", "why 500?");
  await sess.click("#cmtadd");
  await sess.waitForTimeout(T(200));
  check("a note bound for another session says where", await sess.evaluate(() =>
    [...document.querySelectorAll("#cmtlist .cmt .tag")].map((t) => t.textContent).join("|")), "Explain \u2192 @reviewer|Ask");
  await sess.click("#cmtsend");
  await sess.waitForTimeout(T(1500));
  const here = await sess.evaluate(() => NAME);
  const toRev = fwdPosts.find((x) => x.to === "reviewer") || {}, toHere = fwdPosts.find((x) => x.to === here) || {};
  check("sent, the passage goes whole to the session chosen, as this one's, with the note",
        JSON.stringify([toRev.from, toRev.text]),
        JSON.stringify([here, "From the conversation in @" + here + ":\n\nExplain this: \u201cThe orbit decays because of drag.\u201d\n   does this hold at 300 km?"]));
  check("and the note with nothing chosen goes to this session as before, alone",
        [fwdPosts.length, toHere.from, (toHere.text || "").includes("why 500?"), (toHere.text || "").includes("300 km")].join(), "2,,true,false");
  check("both are gone from the margin", await sess.locator("#cmtlist .cmt").count(), 0);
  await sess.unroute("**/api/say?**", fwdRoute);
  await sess.unroute("**/api/peers", peersRoute);
  await sess.evaluate(() => { const f = document.getElementById("cmtfixture"); if (f) f.remove(); });

  // Up in an empty box brings back what was sent, to fix a typo and send
  // again; down comes forward, and past the newest empties the box.
  for (const t of ["the frist message", "the second one"]) {
    await sess.fill("#saytext", t);
    await sess.click("#saysend");
    await sess.waitForTimeout(T(900));
  }
  await sess.focus("#saytext");
  const key = async (k) => { await sess.keyboard.press(k); await sess.waitForTimeout(T(80)); return boxText(); };
  check("up in an empty box brings back the last message sent", await key("ArrowUp"), "the second one");
  check("up again, the one before it", await key("ArrowUp"), "the frist message");
  check("down comes forward again", await key("ArrowDown"), "the second one");
  check("and past the newest, the box is empty", await key("ArrowDown"), "");
  await sess.fill("#saytext", "a draft");
  check("up never replaces a draft", await key("ArrowUp"), "a draft");
  await sess.fill("#saytext", "");
  await key("ArrowUp");
  await sess.keyboard.type(" fixed");
  check("an edited recall is kept; up then moves no further", await key("ArrowUp"), "the second one fixed");
  await sess.fill("#saytext", "");

  // Send on an empty box says "Keep going": the commonest thing said to an
  // agent that has stopped, without typing it. Only the button -- Enter in
  // an empty box sends nothing.
  await sess.waitForTimeout(T(300));
  const nKeep = said.length;
  await sess.focus("#saytext");
  await sess.keyboard.press("Enter");
  await sess.waitForTimeout(T(600));
  check("Enter in an empty box sends nothing", said.length - nKeep, 0);
  await sess.fill("#saytext", "");
  check("the empty box's button says Keep going", (await sess.textContent("#saysend")).trim(), "Keep going");
  await sess.click("#saysend");
  await sess.waitForTimeout(T(1200));
  check("pressing it sends that, as one message", JSON.stringify(said.slice(nKeep).map((m) => m.text)), JSON.stringify(["Keep going"]));
  check("which shows as mine in the conversation", await sess.evaluate(() =>
    [...document.querySelectorAll("#hist .e.user.pending")].some((e) => e.textContent.includes("Keep going"))));
  check("the box stays empty, the button ready to say it again",
        (await boxText()) + "/" + (await sess.textContent("#saysend")).trim(), "/Keep going");
  await sess.focus("#saytext");
  check("and Up recalls what was typed, not that", await key("ArrowUp"), "the second one");
  await sess.fill("#saytext", "");

  // The status line and codex's question, above the box. Routes answered
  // here; tests/say_e2e.py covers what the server sends.
  let askReply = { kind: "codex", state: "waiting", text: "codex is asking to run a command",
                   command: "curl --url http://localhost:8310/api/ingest/upload" };
  const answers = [];
  await sess.route("**/api/ask?**", (route) => route.fulfill({
    status: 200, contentType: "application/json", body: JSON.stringify(askReply) }));
  await sess.route("**/api/answer?**", (route) => {
    answers.push(new URL(route.request().url()).searchParams.get("choice"));
    return route.fulfill({ status: 200, contentType: "application/json",
                           body: JSON.stringify({ result: "answered yes" }) });
  });
  await sess.click("#tterm");
  await sess.click("#thist");
  // Waited for, not slept on: over the slow link the poll's round trip
  // sometimes took longer than a fixed pause.
  await sess.waitForFunction(() => (document.getElementById("askstate").textContent || "").trim(),
                             null, { timeout: T(6000) }).catch(() => {});
  check("a waiting question shows above the box", (await sess.textContent("#askstate")).trim(),
        "codex is asking to run a command");
  check("with the command it wants to run", (await sess.textContent("#askcmd")).trim(),
        "curl --url http://localhost:8310/api/ingest/upload");
  check("over a question, an empty box does not offer to keep going: it would answer the question",
        (await sess.textContent("#saysend")).trim() + "/" + (await sess.isDisabled("#saysend")), "Send/true");
  check("and the answers its prompt takes", await sess.isVisible("#askyes")
        && await sess.isVisible("#askalways") && await sess.isVisible("#askno"));
  await sess.click("#askyes");
  await sess.waitForTimeout(T(400));
  check("Yes sends yes", answers.join(","), "yes");
  // A slow answer: the tapped button says so at once, and holds all three,
  // until the server replies -- "No" looked dead and was pressed again.
  await sess.unroute("**/api/answer?**");
  await sess.route("**/api/answer?**", async (route) => {
    answers.push(new URL(route.request().url()).searchParams.get("choice"));
    await new Promise((r) => setTimeout(r, 2500));
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "answered no" }) });
  });
  await sess.click("#askno");
  await sess.waitForTimeout(T(300));
  const mid = await sess.evaluate(() => ({ no: document.getElementById("askno").textContent,
    held: [...document.querySelectorAll("#askbtns button")].every((b) => b.disabled) }));
  check("a tapped answer says sending… at once (" + mid.no + ")", mid.no === "sending…" && mid.held);
  await sess.waitForTimeout(3000);
  check("and is itself again when the server has replied", await sess.evaluate(() =>
    document.getElementById("askno").textContent === "No" && !document.getElementById("askno").disabled));
  askReply = { kind: "codex", state: "idle", text: "", command: null };
  await sess.click("#tterm");
  await sess.click("#thist");
  await sess.waitForTimeout(T(800));
  check("idle says so", (await sess.textContent("#askstate")).trim(),
        "idle — waiting for your next message");
  check("and offers no answers", await sess.isHidden("#askbtns") && await sess.isHidden("#askcmd"));
  check("idle, the empty box offers to keep going again",
        (await sess.textContent("#saysend")).trim() + "/" + (await sess.isDisabled("#saysend")), "Keep going/false");
  // Working: it is going already. A plain Send, greyed until something is typed.
  askReply = { kind: "codex", state: "working", text: "", command: null };
  await sess.click("#tterm");
  await sess.click("#thist");
  await sess.waitForTimeout(T(800));
  check("while the session works, the empty box's button is Send, greyed",
        (await sess.textContent("#saysend")).trim() + "/" + (await sess.isDisabled("#saysend")), "Send/true");
  const nWork = said.length;
  await sess.evaluate(() => document.getElementById("say").requestSubmit());
  await sess.waitForTimeout(T(500));
  check("and nothing is sent for it", said.length - nWork, 0);
  await sess.fill("#saytext", "one more thing");
  check("typing makes it a live Send: a message can still be queued behind the work",
        (await sess.textContent("#saysend")).trim() + "/" + (await sess.isDisabled("#saysend")), "Send/false");
  await sess.fill("#saytext", "");
  check("and emptied, it is greyed again", await sess.isDisabled("#saysend"));
  askReply = { kind: "claude", state: "waiting", text: "Claude Code is asking a question in the terminal",
               command: null };
  await sess.click("#tterm");
  await sess.click("#thist");
  await sess.waitForTimeout(T(800));
  check("a Claude question points at the terminal", await sess.isVisible("#askterm")
        && await sess.isHidden("#askbtns"));
  await sess.unroute("**/api/ask?**");
  await sess.unroute("**/api/answer?**");

  // Pull the history up past its end and hold: refresh. A quick pull must
  // not; a held one shows "release to refresh" and reloads on release.
  if (DEVICE === "phone") {
    const cdp = await sess.context().newCDPSession(sess);
    const box = await sess.evaluate(() => {
      const r = document.getElementById("hist").getBoundingClientRect();
      return { x: Math.round(r.left + r.width / 2), y: Math.round(r.bottom - 40) };
    });
    const pt = (y) => [{ x: box.x, y }];
    const drag = async (hold) => {
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: pt(box.y) });
      for (let i = 1; i <= 8; i++)
        await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: pt(box.y - i * 25) });
      await sess.waitForTimeout(hold);
    };
    await sess.evaluate(() => { window.__notReloaded = 1; });
    // From the end, which is what "past its end" means: whatever ran before
    // may have left it a bubble's height short, and there a drag scrolls.
    await sess.evaluate(() => { const h = document.getElementById("hist"); h.scrollTop = h.scrollHeight; });
    await sess.waitForTimeout(T(300));
    const before = await sess.evaluate((b) => {
      const h = document.getElementById("hist"), at = document.elementFromPoint(b.x, b.y);
      return "end gap " + Math.round(h.scrollHeight - h.scrollTop - h.clientHeight)
        + ", under the finger " + (at ? at.tagName + "#" + at.id + "." + at.className : "nothing");
    }, box);
    await drag(200);
    const pulled = await sess.evaluate(() => document.getElementById("hist").style.transform);
    check("a pull stretches the history" + (pulled === "translateY(-68px)" ? "" : " (" + before + ")"),
          pulled, "translateY(-68px)");
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await sess.waitForTimeout(T(800));
    check("a quick pull does not refresh", await sess.evaluate(() => window.__notReloaded), 1);
    check("and springs back", await sess.evaluate(() =>
      document.getElementById("hist").style.transform), "");
    await drag(1600);
    check("held, it says release to refresh", (await sess.textContent("#pull")).trim(),
          "release to refresh");
    await Promise.all([
      sess.waitForNavigation({ timeout: T(8000) }).catch(() => null),
      cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] }),
    ]);
    await sess.waitForTimeout(T(1200));
    check("and released, the page reloads", await sess.evaluate(() =>
      window.__notReloaded === undefined));
    check("back on the history tab", await sess.isVisible("#saytext"));
  }

  // A deploy must reach an open tab: when the server's build differs from
  // the page's, the page reloads itself -- once, not in a loop.
  // Page loads, not navigations: opening on the web tab rewrites the
  // address with replaceState, which counts as a navigation of its own.
  let navs = 0;
  sess.on("load", () => { navs++; });
  await sess.route("**/api/ping**", (route) => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({ id: "same", build: "a-newer-build" }) }));
  await sess.evaluate(() => { window.__stale = 1; });
  await sess.waitForTimeout(T(9000));
  check("a page on an old build reloads itself", await sess.evaluate(() =>
    window.__stale === undefined));
  check("once, not over and over", navs, 1);
  check("and comes back on the tab it was on", await sess.isVisible("#saytext"));
  await sess.close();
  // A tab in the background has its timers frozen; looked at again, it must
  // reload onto a new build at once, not when its slowed timer next fires.
  // The page's clock is stopped here, so its 4-second check never runs.
  const bg = await newPage(b);
  await bg.clock.install();
  await bg.goto(BASE + "/t?name=demo");
  await bg.waitForTimeout(T(1500));
  // Stopped: an installed clock still runs at the wall's pace until paused.
  await bg.clock.pauseAt(Date.now() + 1000);
  await bg.evaluate(() => { window.__stale = 1; });
  await bg.route("**/api/ping**", (route) => route.fulfill({
    status: 200, contentType: "application/json",
    body: JSON.stringify({ id: "same", build: "built-while-away" }) }));
  await Promise.all([
    bg.waitForEvent("load", { timeout: T(12000) }).catch(() => null),
    // A wait first, as long as the 4-second check would have needed: it
    // must not be what reloads the page.
    bg.waitForTimeout(T(6000)).then(() =>
      bg.evaluate(() => document.dispatchEvent(new Event("visibilitychange")))),
  ]);
  await bg.waitForTimeout(T(800));
  check("a tab looked at again reloads onto a new build at once, timers frozen or not",
        await bg.evaluate(() => window.__stale === undefined));
  await bg.close();

  // --- lean
  await p.goto(BASE + "/file?path=" + encodeURIComponent(DEMO + "/p.lean"));
  await p.waitForTimeout(T(1200));
  const lean = await p.evaluate(() => ({
    kw: document.querySelectorAll("main .hljs-keyword").length,
    cm: document.querySelectorAll("main .hljs-comment").length,
    bi: document.querySelectorAll("main .hljs-built_in").length,
  }));
  check("lean keywords coloured", lean.kw > 0);
  check("lean comments coloured", lean.cm > 0);
  check("lean tactics coloured", lean.bi > 0);

  // --- notes on a file. Select a passage of a document, say what is wanted,
  // and send the notes to a session: by default the one the server names for
  // the file, or another picked from those running. The session list, the
  // file's session and the send are answered here, so this is the page alone;
  // tests/docsess_unit.py covers which session the server names, and
  // tests/say_e2e.py what a session is then typed.
  // On a page of its own: the refusal below is a 409, which the browser
  // logs as an error, and the first page's log is read at the end.
  const NOTE = DEMO + "/n.md";
  const fsaid = [];
  { const p = await newPage(b);
  await p.route("**/api/peers", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: JSON.stringify(["other", "writer", "mate"].map((n) => ({ kind: "codex", name: n, session: "", via: "dtach" }))) }));
  await p.route("**/api/doc?**", async (route) => {
    const r = await route.fetch();
    const j = await r.json();
    if (j.kind === "file") {
      j.session = j.path === NOTE ? { default: "writer", why: "wrote this file", here: ["mate", "writer"] }
                                  : { default: "", why: "", here: [] };
    }
    await route.fulfill({ response: r, json: j });
  });
  await p.route("**/api/say?**", async (route) => {
    fsaid.push({ name: new URL(route.request().url()).searchParams.get("name"),
                 body: JSON.parse(route.request().postData() || "{}") });
    const no = fsaid.length === 1;
    await route.fulfill({ status: no ? 409 : 200, contentType: "application/json",
      body: JSON.stringify(no ? { error: "@writer is waiting on a question in the terminal" }
                              : { result: "sent" }) });
  });
  await p.goto(BASE + "/file?path=" + encodeURIComponent(NOTE));
  await p.waitForTimeout(T(1200));
  await p.evaluate(() => { try { localStorage.setItem("roost.tree", "0"); } catch (e) {}
                           document.body.classList.remove("tree"); });
  check("the server says where a note on this file would go", await p.evaluate(() =>
    typeof SESSION === "object" && !!SESSION && typeof SESSION.default === "string" && Array.isArray(SESSION.here)));
  if (!(await p.locator("#cmtbar").count())) {
    check("the file viewer takes notes", false);
  } else {
    await p.evaluate((path) => loadDoc(path, false), NOTE);     // with the session answered above
    await p.waitForTimeout(T(1000));
    const fsel = async (text) => {
      await p.evaluate((text) => {
        const el = [...document.querySelectorAll("main p")].find((e) => e.textContent.includes(text));
        const r = document.createRange();
        r.selectNodeContents(el);
        const s = getSelection(); s.removeAllRanges(); s.addRange(r);
      }, text);
      await p.waitForTimeout(T(500));
      return p.isVisible("#cmtbar");
    };
    const fact = async (k) => { await p.click('#cmtbar button[data-k="' + k + '"]'); await p.waitForTimeout(T(250)); };
    const fnotes = () => p.locator("#cmtlist .cmt").count();
    const offeredF = await fsel("orbit decays");
    check("selecting a passage of a document offers the actions", offeredF);
    check("the same five as on a conversation", await p.evaluate(() =>
      [...document.querySelectorAll("#cmtbar button")].filter((b) => !b.classList.contains("gone"))
        .map((b) => b.textContent.trim()).join(",")), "Ask,Explain,Expand,Fix,Mark ▾");
    check(DEVICE === "phone" ? "across the foot on a phone" : "beside the passage on a desktop",
          await p.evaluate(() => document.getElementById("cmtbar").classList.contains("low")),
          DEVICE === "phone");
    if (offeredF) await fact("ask");
    check("Ask opens a box quoting the passage, cursor in it", await p.evaluate(() =>
      document.getElementById("cmtq").textContent.trim() === "The orbit decays because of drag."
      && document.activeElement === document.getElementById("cmttext")));
    await p.fill("#cmttext", "why drag?");
    await p.click("#cmtadd");
    await p.waitForTimeout(T(200));
    if (await fsel("500 km")) await fact("explain");
    await p.click("#cmtadd");
    await p.waitForTimeout(T(400));
    check("two notes waiting", (await p.textContent("#cmtsend")).trim(), "Send 2 notes");
    const place = await p.evaluate(() => {
      const c = document.getElementById("cmts").getBoundingClientRect();
      const m = document.querySelector("main").getBoundingClientRect();
      return { beside: c.left >= m.right - 1 && c.width > 200,
               foot: Math.abs(c.bottom - window.innerHeight) <= 1 && c.left <= 1,
               fixed: getComputedStyle(document.getElementById("cmts")).position === "fixed" };
    });
    if (DEVICE === "phone") check("on a phone, a sheet over the foot of the document", place.fixed && place.foot);
    else check("on a desktop, a column beside the document", !place.fixed && place.beside);
    check("offered to the session that wrote the file", await p.inputValue("#cmtto"), "writer");
    check("and says why", (await p.textContent("#cmtwhy")).trim(), "@writer wrote this file");
    check("the others running can be picked: its folder's first", await p.evaluate(() =>
      [...document.getElementById("cmtto").options].filter((o) => o.value).map((o) => o.value).join(",")),
      "writer,mate,other");
    await p.click("#cmtsend");
    await p.waitForTimeout(T(1200));
    check("refused, the notes stay", await fnotes(), 2);
    check("with the reason", (await p.textContent("#cmtmsg")).includes("waiting on a question"));
    await p.selectOption("#cmtto", "other");
    await p.waitForTimeout(T(200));
    check("another session picked: no claim about it", (await p.textContent("#cmtwhy")).trim(), "");
    await p.click("#cmtsend");
    await p.waitForTimeout(T(1200));
    const last = fsaid[fsaid.length - 1] || { body: {} };
    check("sent to the one picked", last.name, "other");
    const wantBody = "Notes on " + NOTE + " -- please deal with each:\n\n"
      + "1. Question about: “The orbit decays because of drag.”\n   why drag?\n\n"
      + "2. Explain this: “We pick 500 km for margin.”";
    check("as one message naming the file, each passage and what is asked"
          + (last.body.text === wantBody ? "" : " -- got " + JSON.stringify(last.body)),
          last.body.text === wantBody && Object.keys(last.body).join(",") === "text");
    check("sent, the notes are gone", await fnotes(), 0);
    check("and it says where they went, with a way there", await p.evaluate(() => {
      const m = document.getElementById("cmtmsg"), a = m.querySelector("a");
      return m.textContent.startsWith("sent to @other") && !!a && a.getAttribute("href") === "t?name=other";
    }));
    // Notes belong to their file: another document has its own, and none.
    if (await fsel("orbit decays")) await fact("fix");
    await p.click("#cmtadd");
    await p.waitForTimeout(T(300));
    await p.evaluate((path) => loadDoc(path, false), DEMO + "/d.json");
    await p.waitForTimeout(T(1000));
    check("another document does not show this one's notes", await fnotes(), 0);
    await p.evaluate(() => {
      const r = document.createRange();
      r.selectNodeContents(document.querySelector("main"));
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
    });
    await p.waitForTimeout(T(500));
    await fact("explain");
    await p.click("#cmtadd");
    await p.waitForTimeout(T(400));
    check("a file no session has: nothing chosen, nothing to send",
          await p.evaluate(() => document.getElementById("cmtto").value === ""
                                 && document.getElementById("cmtsend").disabled));
    await p.click("#cmtlist .cmt .x");
    await p.evaluate((path) => loadDoc(path, false), NOTE);
    await p.waitForTimeout(T(1000));
    check("back on the first, its note is still there", await fnotes(), 1);
    await p.click("#cmtlist .cmt .x");
    check("sends made: the refused one and the one that went", fsaid.length, 2);
  }
  await p.close(); }

  // --- a sweep across the conversation goes to the next row's session: the
  // one last used in that row. A phone's gesture; the rows are given here.
  if (DEVICE === "phone") {
    const sw = await newPage(b);
    const rows = [
      { name: "term:first", label: "first", href: "t?name=first", dir: "/a", kind: "codex", state: "running" },
      { name: "democc", label: "democc2", href: "t?name=democc2", dir: "/b", kind: "claude", state: "claude" },
      { name: "term:demo", label: "demo", href: "t?name=demo", dir: "/b", kind: "codex", state: "running" },
      { name: "gone", label: "gone2", href: "", dir: "/c", kind: "claude", state: "dead" },
      { name: "term:n1", label: "n1", href: "t?name=n1", dir: "/d", kind: "codex", state: "running" },
      { name: "n2", label: "n22", href: "t?name=n22", dir: "/d", kind: "claude", state: "claude" }];
    await sw.route("**/api/status", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(rows) }));
    const open = async () => {
      await sw.goto(BASE + "/t?name=demo");
      await sw.waitForTimeout(T(1500));
      await sw.evaluate(() => {
        localStorage.setItem("roost.rowcur", JSON.stringify({ "/d": "n2" }));
        const h = document.getElementById("hist");
        const d = document.createElement("div");
        d.id = "swfix"; d.style.cssText = "height:260px";
        d.innerHTML = '<p>some prose to sweep across</p><div id="swwide" style="overflow-x:auto;width:300px">'
          + '<div style="width:1200px;height:60px">a wide table</div></div>';
        h.prepend(d);
        h.scrollTop = 0;
      });
    };
    const sweep = async (sel, dx, dy) => {
      const r = await sw.evaluate((sel) => { const c = document.querySelector(sel).getBoundingClientRect();
        return { x: Math.round(c.left + c.width / 2), y: Math.round(c.top + 20) }; }, sel);
      const cdp = await sw.context().newCDPSession(sw);
      await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: r.x, y: r.y }] });
      for (let i = 1; i <= 6; i++)
        await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: r.x + i * dx / 6, y: r.y + i * dy / 6 }] });
      await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
      await sw.waitForTimeout(T(1500));
      return new URL(sw.url()).search;
    };
    await open();
    check("a scroll down the conversation goes nowhere", await sweep("#swfix p", 10, 150), "?name=demo");
    check("nor does a sweep inside something that scrolls sideways", await sweep("#swwide", -150, 4), "?name=demo");
    check("a sweep from right to left goes to the next row -- past one with no page -- and to the session last used there",
          await sweep("#swfix p", -150, 6), "?name=n22");
    check("and both rows remember: where it landed, and the one it left", await sw.evaluate(() =>
      JSON.stringify(JSON.parse(localStorage.getItem("roost.rowcur")))), JSON.stringify({ "/d": "n2", "/b": "term:demo" }));
    await open();
    check("a sweep from left to right goes to the row before", await sweep("#swfix p", 150, 6), "?name=first");
    await sw.evaluate(() => { const h = document.getElementById("hist"); const d = document.createElement("div");
      d.id = "swfix"; d.style.cssText = "height:260px"; d.innerHTML = "<p>prose</p>"; h.prepend(d); h.scrollTop = 0; });
    check("from the first row, the same sweep stays", await sweep("#swfix p", 150, 6), "?name=first");
    check("and says it is the first", (await sw.textContent("#meta")).trim(), "this is the first row");
    await sw.close();
  }

  // Empty and untouched, the box is one line tall and as tall as Send,
  // whichever tab the page was opened on: sized while hidden, it was 2px
  // until typed into.
  // Last, because a page opened on the terminal tab takes the terminal from
  // the one above, which then shows its paused cover over everything.
  for (const tab of ["", "&tab=term"]) {
    const fresh = await newPage(b, DEVICE === "desktop" ? { viewport: { width: 1165, height: 600 } } : {});
    await fresh.goto(BASE + "/t?name=demo" + tab);
    await fresh.waitForTimeout(T(1200));
    if (tab) { await fresh.click("#thist"); await fresh.waitForTimeout(T(400)); }
    const f = await fresh.evaluate(() => {
      const t = document.getElementById("saytext");
      const cs = getComputedStyle(t);
      return { lines: (t.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom))
                      / parseFloat(cs.lineHeight),
               box: t.getBoundingClientRect().height,
               send: document.getElementById("saysend").getBoundingClientRect().height };
    });
    check("an empty box opened on " + (tab ? "the terminal tab" : "the web tab")
          + " is one line, as tall as Send (" + f.lines.toFixed(2) + " lines, "
          + f.box.toFixed(1) + " vs " + f.send.toFixed(1) + "px)",
          f.lines > 0.9 && f.lines < 1.4 && Math.abs(f.box - f.send) <= 0.1);
    await fresh.close();
  }
  // A harness whose conversation roost cannot read yet (Copilot CLI; Grok Build, Pi and
  // Gemini CLI until it could): its page has nothing to settle a sent
  // message against. It said "queued" under a message Grok had long
  // answered, and the session looked stuck.
  {
    const gk = await newPage(b);
    await gk.goto(BASE + "/");
    const made = await gk.evaluate(async () => {
      await fetch("api/harnesses?name=copilot&on=1", { method: "POST" });
      const st = await (await fetch("api/status")).json();
      const d = (st.find((x) => x.dir && /\/src\//.test(x.dir)) || {}).dir || "";
      const j = await (await fetch("api/session?agent=copilot&start=0&name=gkpage&path=" + encodeURIComponent(d),
                                   { method: "POST" })).json();
      return j.error || j.name;
    });
    check("a Copilot card can be made once Copilot is switched on", made, "term:gkpage");
    await gk.goto(BASE + "/t?name=gkpage");
    await gk.waitForFunction(() => document.querySelector("#hist em.notx"), null, { timeout: T(8000) }).catch(() => {});
    check("its web view says the conversation is not shown, and where it is", await gk.evaluate(() =>
      (document.querySelector("#hist em.notx") || {}).textContent || ""),
      "the web view does not show this harness\u2019s conversation yet: use the terminal tab. Messages sent from here still reach it.");
    const typed = await gk.evaluate(() => {
      const p = pendingOf({ text: "Hello", t: Date.now() / 1000 - 120, images: [] });
      sayPending.push(p);
      showPending();
      const label = getComputedStyle(p.el, "::before").content;
      p.el.click();
      return { label, gone: !sayPending.includes(p) };
    });
    check("a message sent to it is not left saying queued: it was typed in (" + typed.label + ")",
          typed.label.includes("typed into its terminal") && !typed.label.includes("queued"));
    check("and can be tapped away", typed.gone);
    await gk.evaluate(() => fetch("api/harnesses?name=copilot&on=0", { method: "POST" }));
    await gk.close();
  }
  console.log(errs.length ? "  page errors: " + errs.join(" | ") : "  no page errors");
  await b.close();
  process.exit(bad ? 1 : 0);
})();
