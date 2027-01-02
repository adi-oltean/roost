// The demo site's stand-in for the server (docs/demo.md). The pages are
// roost's own; what they ask the server for is answered here from what a
// real instance answered when the site was made (demo-data.js). Nothing is
// sent anywhere: a message typed into a session shows as sent, and is
// answered by a line saying that this is a demo.
(function () {
  const D = window.DEMO || { rec: {}, pages: {} };
  const real = window.fetch.bind(window);
  const ROOT = new URL(".", location.href).pathname;
  const VOLATILE = new Set(["fresh", "_", "t", "ts"]);
  const NOTE = "this is a demo \u2014 nothing runs behind this page";
  const json = (obj, status) => new Response(JSON.stringify(obj), { status: status || 200, headers: { "content-type": "application/json" } });
  const keyOf = (x) => {
    const q = [...x.searchParams.entries()].filter(([k]) => !VOLATILE.has(k)).sort((a, b) => (a[0] + a[1] < b[0] + b[1] ? -1 : 1));
    return x.pathname.slice(ROOT.length) + (q.length ? "?" + q.map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&") : "");
  };
  // The nearest recorded answer: the same request; else the same route for
  // the same session or file; else the same route.
  // What says which thing a request is about: two requests that agree on
  // all of these are the same question, whatever else they carry (where in
  // a conversation to read from, how much).
  const ABOUT = ["file", "name", "path", "owner", "dir", "count", "conv", "hours"];
  const find = (x) => {
    const k = keyOf(x), rel = k.split("?")[0];
    if (D.rec[k]) return D.rec[k];
    const hit = Object.keys(D.rec).find((r) => {
      if (r.split("?")[0] !== rel) return false;
      const q = new URLSearchParams(r.split("?")[1] || "");
      return ABOUT.every((a) => q.get(a) === x.searchParams.get(a));
    });
    return hit ? D.rec[hit] : null;
  };
  // The session this page is, when the request is for its own conversation:
  // that is asked for by its file, not its name.
  const mine = (x) => {
    try { if (typeof FILE !== "undefined" && typeof NAME !== "undefined" && x.searchParams.get("file") === FILE) return NAME; } catch (e) {}
    return x.searchParams.get("name") || "";
  };
  // What was sent in this visit, by session: shown in its conversation, each
  // with the demo's one answer after a moment.
  const SAID_KEY = "roost.demo.said";
  const said = () => { try { return JSON.parse(sessionStorage.getItem(SAID_KEY) || "{}"); } catch (e) { return {}; } };
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const extra = (name) => {
    const list = (said()[name] || []), t = D.tpl || {};
    let html = "", n = 0;
    for (const m of list) {
      html += (t.user || "").replace("<p>DEMOTEXT</p>", "<p>" + esc(m.text).replace(/\n/g, "<br>") + "</p>"); n++;
      if (Date.now() - m.at > 2500) {
        html += (t.asst || "").replace("<p>DEMOTEXT</p>", "<p>This is a demo: the sessions here are made up and nothing runs behind this page, "
          + "so your message went nowhere. On your own roost, @" + esc(name) + " would be answering it now.</p>"); n++;
      }
    }
    return { html: html, n: n };
  };
  window.fetch = async function (input, init) {
    let x;
    try { x = new URL(typeof input === "string" ? input : input.url, location.href); } catch (e) { return real(input, init); }
    const rel = x.pathname.slice(ROOT.length);
    if (x.origin !== location.origin || !x.pathname.startsWith(ROOT)) return real(input, init);
    const method = ((init && init.method) || (typeof input !== "string" && input.method) || "GET").toUpperCase();
    if (method !== "GET") {
      if (rel === "api/say") {
        let text = "";
        try { text = JSON.parse(init.body).text || ""; } catch (e) {}
        const to = x.searchParams.get("name") || "", all = said();
        (all[to] = all[to] || []).push({ text: text, at: Date.now() });
        try { sessionStorage.setItem(SAID_KEY, JSON.stringify(all)); } catch (e) {}
        return json({ result: "sent" });
      }
      if (rel === "api/draft/take") return json({ draft: null });
      if (/^api\/(reorder|favorite|seen|paste)/.test(rel)) return json({ result: "ok" });
      return json({ error: NOTE }, 409);
    }
    const r = find(x);
    if (!r) {
      if (rel.startsWith("api/")) return json({});
      return real(input, init);
    }
    if (r.b64) {
      const bin = atob(r.b64);
      return new Response(Uint8Array.from(bin, (c) => c.charCodeAt(0)), { status: 200, headers: { "content-type": r.ct } });
    }
    let body = r.body;
    if (rel === "api/transcript" || rel === "api/codex") {
      const more = extra(mine(x));
      if (more.n) try {
        const j = JSON.parse(body);
        if (typeof j.html === "string") j.html += more.html;
        if (typeof j.total === "number") j.total += more.n;
        if (typeof j.counted === "number") j.counted += more.n;
        body = JSON.stringify(j);
      } catch (e) {}
    }
    return new Response(body, { status: 200, headers: { "content-type": r.ct || "application/json" } });
  };
  // Said once, small, and out of the way: what this is, and where roost is.
  addEventListener("DOMContentLoaded", () => {
    if (window.top !== window) return;
    const b = document.createElement("a");
    b.href = "https://github.com/adi-oltean/roost";
    b.target = "_blank"; b.rel = "noreferrer";
    b.textContent = "demo \u00b7 made-up sessions, nothing runs here \u00b7 get roost \u2197";
    b.title = "a demo of roost: the sessions are made up and nothing runs behind this page";
    b.style.cssText = "position:fixed;z-index:2147483000;left:50%;top:1px;transform:translateX(-50%);font:600 11px system-ui,sans-serif;"
      + "padding:2px 10px;border-radius:9px;background:rgba(40,60,110,.95);color:#dbe6ff;text-decoration:none;white-space:nowrap";
    document.body.appendChild(b);
    // It is over the header's controls on a narrow screen: said in full for
    // a few seconds on the first page of a visit, then a word at the edge.
    const small = () => {
      b.textContent = "demo \u2197";
      b.style.left = "auto"; b.style.right = "2px"; b.style.top = "auto"; b.style.bottom = "2px"; b.style.transform = "none"; b.style.opacity = ".75";
      b.style.fontSize = "10px"; b.style.padding = "1px 7px";
    };
    let seen = false;
    try { seen = !!sessionStorage.getItem("roost.demo.seen"); sessionStorage.setItem("roost.demo.seen", "1"); } catch (e) {}
    if (seen) small(); else setTimeout(small, 6000);
  });
})();
