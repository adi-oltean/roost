// The demo site, used as a visitor would, from a plain file server
// (tests/demo_build.sh): nothing but files behind it.
const { chromium } = require(process.env.PW_PATH);
const BASE = process.env.BASE, SHOTS = process.env.SHOTS || "";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let bad = 0;
const check = (label, ok, detail) => {
  if (!ok) bad++;
  console.log(`  ${ok ? "ok   " : "FAIL "} ${label}${detail === undefined ? "" : " -- " + detail}`);
};

async function visit(b, device) {
  const phone = device === "phone";
  const ctx = await b.newContext(phone
    ? { viewport: { width: 412, height: 860 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true,
        userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36" }
    : { viewport: { width: 1200, height: 800 } });
  const errors = [], asked = [];
  const p = await ctx.newPage();
  p.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
  // Everything a page asks for is answered by the shim or is a file of the
  // site: a request that reaches the host for an api/ path is a hole in it.
  p.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.includes("/api/")) asked.push(u.pathname + u.search); });
  const shot = async (n) => { if (SHOTS) await p.screenshot({ path: SHOTS + "/demo-" + device + "-" + n + ".png" }); };

  await p.goto(BASE + "/");
  await p.waitForFunction(() => !!document.querySelector(".sess.green") && !!document.querySelector(".sess.purple"), null, { timeout: 15000 }).catch(() => {});
  await sleep(500);
  const cards = await p.evaluate(() => [...document.querySelectorAll(".sess")].map((c) => (c.querySelector(".name") || c).textContent.trim().split(/\s/)[0]
    + ":" + ["green", "purple", "blue", "pine", "slate"].filter((k) => c.classList.contains(k)).join("")));
  check(device + ": the dashboard shows the made-up sessions, each in its colour", cards.join(",").includes("@atlas:green") && cards.join(",").includes("@orbit:purple"), cards.join(","));
  check(device + ": it says it is a demo, and where roost is", await p.evaluate(() =>
    [...document.querySelectorAll("a")].some((a) => /demo/.test(a.textContent) && /nothing runs behind this page/.test(a.title) && /github\.com/.test(a.href))));
  await shot("dashboard");
  await p.click("#cog"); await sleep(1500);
  check(device + ": the cog opens, with the harnesses", await p.locator('#manage [data-agent="harnesses"] input').count() >= 3);
  await p.click("#cog");

  await p.goto(BASE + "/t?name=atlas");
  await p.waitForFunction(() => /cold-cache/.test((document.getElementById("hist") || {}).textContent || ""), null, { timeout: 15000 }).catch(() => {});
  check(device + ": a session opens on its conversation", /cold-cache/.test(await p.textContent("#hist")));
  check(device + ": with a code block, a table and a path that is a link",
        await p.evaluate(() => !!document.querySelector("#hist pre") && !!document.querySelector("#hist table") && !!document.querySelector("#hist a.fileref, #hist a.pathref")));
  check(device + ": and the formula library the page uses is there", await p.evaluate(() => typeof katex), "object");
  await shot("session");
  await p.fill("#saytext", "does the demo answer?");
  await p.click("#saysend");
  await p.waitForFunction(() => /made up and nothing runs behind this page/.test(document.getElementById("hist").textContent), null, { timeout: 15000 }).catch(() => {});
  const h = await p.textContent("#hist");
  check(device + ": a message sent shows in the conversation, and is answered by a line saying this is a demo",
        h.includes("does the demo answer?") && h.includes("nothing runs behind this page"));
  await p.click("#tterm"); await sleep(1500);
  const term = p.frameLocator("#term").locator("#scr");
  check(device + ": the terminal tab shows the stand-in screen, and says it is not a terminal",
        /stand-in agent/.test(await term.textContent().catch(() => "")) && /not a real terminal/.test(await term.textContent().catch(() => "")));
  if (!phone) {
    await term.click(); await sleep(200);
    await p.keyboard.type("run them", { delay: 30 }); await p.keyboard.press("Enter");
    for (let i = 0; i < 15 && !/6 passed/.test(await term.textContent()); i++) await sleep(200);
    check(device + ": a line typed there is answered", /6 passed/.test(await term.textContent()), (await term.textContent()).slice(-120));
  }
  await shot("terminal");
  await p.click("#thist"); await sleep(500);
  // The other sessions, and one the demo has no page for.
  for (const n of ["orbit", "quill"]) {
    await p.goto(BASE + "/t?name=" + n); await sleep(2500);
    check(device + ": @" + n + " opens too", (await p.textContent("#hist")).length > 200 && (await p.title()).includes(n), await p.title());
  }

  const design = await p.evaluate(() => window.DEMO.home + "/src/atlas/docs/design.md");
  await p.goto(BASE + "/file?path=" + encodeURIComponent(design)); await sleep(2000);
  check(device + ": a file opens in the viewer, rendered", /retry queue keeps at most 64/.test(await p.textContent("main")));
  if (!phone) {
    if (!(await p.isVisible("#tree"))) await p.click("#treebtn");
    await sleep(1200);
    const other = p.locator("#tree >> text=queue.md").first();
    check(device + ": with the tree of its folder", await other.count() > 0);
    if (await other.count()) { await other.click(); await sleep(1500); }
    check(device + ": and another file picked from the tree opens", /QUEUE_MAX/.test(await p.textContent("main")));
  }
  await shot("file");
  await p.goto(BASE + "/file?path=" + encodeURIComponent(design.replace("docs/design.md", "client/upload.py"))); await sleep(2500);
  check(device + ": a source file is shown coloured, by the library the viewer uses",
        await p.evaluate(() => document.querySelectorAll("main [class*=hljs-]").length) > 0);
  check(device + ": no page threw an error", errors.length === 0, errors.slice(0, 3).join(" | "));
  const leaked = asked.filter((a) => !/\/api\/$/.test(a));
  check(device + ": no request for the server's api reached the host", leaked.length === 0, leaked.slice(0, 4).join(" | "));
  await ctx.close();
}

(async () => {
  const b = await chromium.launch();
  await visit(b, "desktop");
  await visit(b, "phone");
  await b.close();
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
