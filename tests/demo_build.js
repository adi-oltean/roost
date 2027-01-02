// The demo site (docs/demo.md): the made-up instance of the README's
// pictures, recorded with a real browser and written out as files a static
// host can serve. Nothing runs behind it: the pages are the server's own,
// and what they ask for is answered from the recording by tests/demo_shim.js.
// Run by tests/demo_build.sh, on the instance tests/readme_shots.sh stands up.
const { chromium } = require(process.env.PW_PATH);
const fs = require("fs");
const path = require("path");
const { STATE, ASK, PEERS } = require("./readme_fixture.js");
const BASE = process.env.BASE, OUT = process.env.OUT, FIXHOME = process.env.FIXHOME;
const FORBID = (process.env.FORBID || "").split("\t").filter((w) => w.length > 3);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const problems = [];
// The scratch folder the instance lives in is said to be a home like any.
const HOME = "/home/demo";
const clean = (s) => s.split(FIXHOME).join(HOME).split(encodeURIComponent(FIXHOME)).join(encodeURIComponent(HOME));

const rec = {};                 // "api/status?x=1" -> { ct, body }
const files = {};               // "vendor/x.js" -> Buffer: what is served as itself
const pages = {};               // "t?name=atlas" -> html
const VOLATILE = new Set(["fresh", "_", "t", "ts"]);
const keyOf = (u) => {
  const x = new URL(u);
  const q = [...x.searchParams.entries()].filter(([k]) => !VOLATILE.has(k)).sort((a, b) => (a[0] + a[1] < b[0] + b[1] ? -1 : 1));
  return clean(x.pathname.slice(1) + (q.length ? "?" + q.map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&") : ""));
};

(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1200, height: 800 }, deviceScaleFactor: 1 });
  await ctx.route("**/api/peers", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(PEERS) }));
  await ctx.route("**/api/status", async (route) => {
    const rows = await (await route.fetch()).json();
    for (const row of rows) Object.assign(row, STATE[row.name] || {});
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(rows) });
  });
  await ctx.route("**/api/ask?**", async (route) => {
    const n = new URL(route.request().url()).searchParams.get("name");
    await route.fulfill({ status: 200, contentType: "application/json",
                          body: JSON.stringify(ASK[n] || { kind: "codex", state: "idle", command: null, text: "" }) });
  });
  ctx.on("response", async (r) => {
    const req = r.request();
    if (req.method() !== "GET" || !r.url().startsWith(BASE + "/") || r.status() !== 200) return;
    const u = new URL(r.url()), rel = u.pathname.slice(1);
    if (rel.startsWith("term/")) return;                 // the terminal is not recorded: see the stand-in page
    let body;
    try { body = await r.body(); } catch (e) { return; }
    const ct = (r.headers()["content-type"] || "").split(";")[0];
    if (req.resourceType() === "document" && req.frame() && !req.frame().parentFrame()) {
      pages[keyOf(r.url())] = body.toString();
    } else if (rel.startsWith("api/") || (u.search && !/\.[a-z0-9]+$/i.test(rel))) {
      rec[keyOf(r.url())] = { ct, body: /^(text\/|application\/json)/.test(ct) ? body.toString() : null, b64: /^(text\/|application\/json)/.test(ct) ? undefined : body.toString("base64") };
    } else {
      files[rel] = body;
    }
  });

  const p = await ctx.newPage();
  const go = async (url, ms) => { await p.goto(BASE + "/" + url); await sleep(ms || 4500); };
  // The dashboard, with its cog opened once so its answers are recorded.
  await go("", 1000);
  await p.waitForFunction(() => !!document.querySelector(".sess.green") && !!document.querySelector(".sess.purple"), null, { timeout: 40000 })
    .catch(() => problems.push("the dashboard never showed its cards' states"));
  await p.click("#cog"); await sleep(3000);
  await p.click("#new").catch(() => {}); await sleep(1500);
  // Each session's page. What an entry of the conversation looks like is
  // taken from the first, so the shim can show a message sent in the demo.
  let tpl = null;
  for (const n of ["atlas", "orbit", "quill", "atlas-cx", "orbit-gk", "ledger"]) {
    await go("t?name=" + n, 5000);
    if (!tpl) tpl = await p.evaluate(() => {
      const of = (sel) => {
        const e = [...document.querySelectorAll(sel)].pop();
        if (!e) return "";
        const c = e.cloneNode(true);
        c.querySelectorAll("button, .goaloffer").forEach((x) => x.remove());
        const md = c.querySelector(".md") || c;
        md.innerHTML = "<p>DEMOTEXT</p>";
        c.classList.remove("pending");
        return c.outerHTML;
      };
      return { user: of("#hist details.e.user"), asst: of("#hist details.e.asst") };
    });
  }
  if (!tpl || !tpl.user || !tpl.asst) problems.push("no entry of a conversation to copy for a message sent in the demo");
  // The file viewer: the tree, and each file of the made-up folder.
  const FILES = ["docs/design.md", "docs/queue.md", "client/upload.py", "tests/test_retry.py"];
  for (const f of FILES) await go("file?path=" + encodeURIComponent(FIXHOME + "/src/atlas/" + f), 2500);
  await p.evaluate(() => { try { localStorage.setItem("roost.tree", "1"); } catch (e) {} });
  await go("file?path=" + encodeURIComponent(FIXHOME + "/src/atlas/docs/design.md"), 2500);
  for (const dir of ["client", "tests", "docs"]) {
    const row = p.locator("#tree >> text=" + dir).first();
    if (await row.count()) { await row.click().catch(() => {}); await sleep(900); }
  }
  for (const f of ["queue.md", "upload.py", "test_retry.py", "design.md"]) {
    const row = p.locator("#tree >> text=" + f).first();
    if (await row.count()) { await row.click().catch(() => {}); await sleep(1200); }
  }
  await go("file?tree=1", 2500);
  await b.close();

  // --- written out
  fs.rmSync(OUT, { recursive: true, force: true });
  fs.mkdirSync(path.join(OUT, "pages"), { recursive: true });
  const shimTags = '<script src="demo-data.js"></script><script src="demo.js"></script>';
  const withShim = (html) => {
    // The server's policy is a header, and a static host sends none; its
    // nonces are left as they are. The shim goes first, before any script
    // of the page's asks for anything.
    const k = html.search(/<head[^>]*>/i);
    if (k < 0) { problems.push("a page with no head"); return html; }
    const at = k + html.slice(k).indexOf(">") + 1;
    return clean(html.slice(0, at) + shimTags + html.slice(at));
  };
  const slug = (k) => k.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(-90) || "index";
  const index = {};
  for (const [k, html] of Object.entries(pages)) {
    if (k === "") { fs.writeFileSync(path.join(OUT, "index.html"), withShim(html)); continue; }
    const f = "pages/" + slug(k) + ".html";
    index[k] = f;
    fs.writeFileSync(path.join(OUT, f), withShim(html));
  }
  if (!pages[""]) problems.push("the dashboard was not recorded");
  // A static host serves t.html for /t whatever the query: the page for the
  // session asked for is fetched and written in its place.
  const loader = (which, dflt) => `<!doctype html><meta charset="utf-8"><title>roost demo</title>
<body style="background:#111214;color:#aaa;font:14px system-ui;padding:1rem">loading the demo…
<script src="demo-data.js"></script><script>
(async () => {
  const q = new URLSearchParams(location.search), idx = window.DEMO.pages;
  const want = Object.keys(idx).filter((k) => k.split("?")[0] === ${JSON.stringify(which)});
  const norm = (s) => { try { return decodeURIComponent(s); } catch (e) { return s; } };
  const key = want.find((k) => { const kq = new URLSearchParams(k.split("?")[1] || "");
    return [...q.keys()].length > 0 && [...kq.entries()].every(([a, v]) => norm(q.get(a) || "") === norm(v)) && [...q.keys()].every((a) => kq.has(a)); })
    || want.find((k) => { const kq = new URLSearchParams(k.split("?")[1] || ""); return ["name", "path"].some((a) => q.get(a) && q.get(a) === kq.get(a)); })
    || ${JSON.stringify(dflt)};
  const html = await (await fetch(idx[key])).text();
  document.open(); document.write(html); document.close();
})();
</script>`;
  const firstOf = (which, pref) => Object.keys(index).find((k) => k.startsWith(pref)) || Object.keys(index).find((k) => k.split("?")[0] === which);
  fs.writeFileSync(path.join(OUT, "t.html"), loader("t", firstOf("t", "t?name=atlas")));
  fs.writeFileSync(path.join(OUT, "file.html"), loader("file", firstOf("file", "file?path=" + encodeURIComponent(HOME + "/src/atlas/docs/design.md"))));
  // The vendored libraries whole -- a page asks for a font only when it
  // draws a formula -- then whatever else was served as a file.
  fs.cpSync(path.join(__dirname, "..", "vendor"), path.join(OUT, "vendor"), { recursive: true });
  for (const [rel, body] of Object.entries(files)) {
    const f = path.join(OUT, rel);
    fs.mkdirSync(path.dirname(f), { recursive: true });
    fs.writeFileSync(f, body);
  }
  const data = { pages: index, rec: {}, tpl, home: HOME };
  for (const [k, v] of Object.entries(rec)) data.rec[k] = v.body !== null ? { ct: v.ct, body: clean(v.body) } : { ct: v.ct, b64: v.b64 };
  fs.writeFileSync(path.join(OUT, "demo-data.js"), "window.DEMO = " + JSON.stringify(data).replace(/</g, "\\u003c") + ";\n");
  fs.copyFileSync(path.join(__dirname, "demo_shim.js"), path.join(OUT, "demo.js"));
  fs.mkdirSync(path.join(OUT, "term"), { recursive: true });
  fs.copyFileSync(path.join(__dirname, "demo_term.html"), path.join(OUT, "term", "index.html"));
  fs.writeFileSync(path.join(OUT, ".nojekyll"), "");

  // --- nothing of the machine this was made on, in any file of it
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  let n = 0, bytes = 0;
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    const f = path.join(d, e.name);
    if (e.isDirectory()) { walk(f); continue; }
    n++; bytes += fs.statSync(f).size;
    if (!/\.(html|js|json|css|txt|md)$/.test(e.name) || f.includes(path.sep + "vendor" + path.sep)) continue;
    const text = fs.readFileSync(f, "utf8");
    for (const w of FORBID) if (new RegExp("(^|[^A-Za-z0-9_-])" + esc(w) + "($|[^A-Za-z0-9_-])").test(text))
      problems.push(path.relative(OUT, f) + " has \u201c" + w + "\u201d, which is this machine's");
    if (text.includes("/tmp/roost-test")) problems.push(path.relative(OUT, f) + " names the scratch folder it was made in");
  } };
  walk(OUT);
  console.log("  " + Object.keys(pages).length + " pages, " + Object.keys(rec).length + " recorded answers, " + Object.keys(files).length
              + " files served as themselves; " + n + " files, " + Math.round(bytes / 1024) + " KB in all");
  console.log("  checked against " + FORBID.length + " names of this machine");
  for (const x of problems) console.log("  PROBLEM  " + x);
  process.exit(problems.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
