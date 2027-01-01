// An open web view must show a reply written after it loaded. tests/hist_live.sh
// sets up the server and the two transcripts this appends to.
const { chromium } = require(process.env.PW_PATH);
const fs = require("fs");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const add = (f, rows) => fs.appendFileSync(f, rows.map((r) => JSON.stringify(r) + "\n").join(""));

(async () => {
  const b = await chromium.launch();
  let ok = true;
  for (const kind of ["claude", "codex"]) {
    const p = await b.newPage({ viewport: { width: 1200, height: 800 } });
    await p.goto(process.env.BASE + "/t?name=" + (kind === "claude" ? "cc2" : "cx"));
    await sleep(3000);
    const shown = () => p.evaluate(() => document.getElementById("hist").innerText);
    const first = (await shown()).includes("first answer");
    const f = kind === "claude" ? process.env.CLAUDE_T : process.env.CODEX_T;
    const cwd = process.env.CCWD;
    // The tail the way it really grows: a call, its output, then the reply.
    if (kind === "claude") {
      add(f, [{ type: "assistant", timestamp: "2026-10-09T10:01:00Z", cwd, uuid: "a2",
                message: { role: "assistant", content: [{ type: "tool_use", id: "t1", name: "Bash", input: { command: "true" } }] } },
              { type: "user", timestamp: "2026-10-09T10:01:01Z", cwd, uuid: "u2",
                message: { role: "user", content: [{ type: "tool_result", tool_use_id: "t1", content: "done" }] } },
              { type: "attachment", timestamp: "2026-10-09T10:01:01Z", cwd, attachment: { type: "total_tokens_reminder" } }]);
    } else {
      add(f, [{ type: "response_item", timestamp: "2026-10-09T10:01:00Z", payload: { type: "function_call", name: "exec", arguments: "{}", call_id: "c1" } },
              { type: "response_item", timestamp: "2026-10-09T10:01:01Z", payload: { type: "function_call_output", call_id: "c1", output: "done" } }]);
    }
    await sleep(4000);
    // Text selected to comment on stays selected while a reply arrives:
    // the view waits to redraw until it is let go.
    await p.evaluate(() => {
      const d = [...document.querySelectorAll("#hist details.e")].find((e) => e.innerText.includes("first answer"));
      const r = document.createRange(); r.selectNodeContents(d.querySelector(".md") || d);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    });
    // Written three minutes ago, so the hover below has a known answer.
    const at = new Date(Date.now() - 3 * 60000 - 20000).toISOString();
    if (kind === "claude") {
      add(f, [{ type: "assistant", timestamp: at, cwd, uuid: "a3",
                message: { role: "assistant", content: [{ type: "text", text: "THE LAST REPLY" }] } },
              { type: "system", timestamp: at, cwd, subtype: "turn_duration" },
              { type: "system", timestamp: at, cwd, subtype: "stop_hook_summary" }]);
    } else {
      add(f, [{ type: "response_item", timestamp: at, payload: { type: "message", role: "assistant",
                content: [{ type: "output_text", text: "THE LAST REPLY" }] } },
              { type: "event_msg", timestamp: at, payload: { type: "task_complete" } }]);
    }
    await sleep(7000);
    const keptSelection = await p.evaluate(() => getSelection().toString().includes("first answer"));
    await p.evaluate(() => getSelection().removeAllRanges());
    let seen = false;
    for (let i = 0; i < 30 && !seen; i++) { await sleep(500); seen = (await shown()).includes("THE LAST REPLY"); }
    // Hovering an entry says when it was written and how long ago: the reply
    // three minutes back, and the first message, days back.
    const hover = async (text) => {
      const box = await p.evaluate((text) => {
        const d = [...document.querySelectorAll("#hist details.e")].find((e) => e.innerText.includes(text));
        if (!d) return null;
        d.scrollIntoView({ block: "center" });
        const r = d.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 12) };
      }, text);
      if (!box) return "(no entry)";
      await p.mouse.move(box.x, box.y);
      await sleep(200);
      return p.evaluate((text) => {
        const d = [...document.querySelectorAll("#hist details.e")].find((e) => e.innerText.includes(text));
        return d.title || "";
      }, text);
    };
    const lastTitle = seen ? await hover("THE LAST REPLY") : "";
    const firstTitle = await hover("first answer");
    const stamped = /\(3 minutes ago\)$/.test(lastTitle) && /\(\d+ days? ago\)$/.test(firstTitle);
    // codex: a /goal leaves only an event in the transcript. The page shows
    // it -- in the bar above the box, and as a marker in the conversation.
    let goal = { bar: "n/a", mark: true };
    if (kind === "codex") {
      // A goal the agent proposes has a Set goal button beside it, and one
      // click sends exactly that text (docs/goals.md, rules 7-10).
      const offer = {};
      add(f, [{ type: "response_item", timestamp: new Date().toISOString(), payload: { type: "message", role: "assistant",
                content: [{ type: "output_text", text: "I'd tighten it to this:\n\n```text\n/goal REACH-ORBIT and hold it\n"
                  + "with a second line\n```\n\nYou can stop it with `/goal pause` later." }] } },
              { type: "response_item", timestamp: new Date().toISOString(), payload: { type: "message", role: "user",
                content: [{ type: "input_text", text: "what about `/goal NOT-FROM-THE-AGENT`?" }] } }]);
      const offered = [];
      await p.route("**/api/say?**", async (route) => {
        offered.push(JSON.parse(route.request().postData() || "{}").text);
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "sent" }) });
      });
      for (let i = 0; i < 20; i++) {
        await sleep(500);
        await p.evaluate(() => tick(true));
        if (await p.locator("#hist .goaloffer button").count()) break;
      }
      offer.buttons = await p.evaluate(() => [...document.querySelectorAll("#hist .goaloffer")].map((w) =>
        (w.previousElementSibling ? w.previousElementSibling.tagName : w.parentElement.tagName)
        + (w.closest(".user") ? ":user" : ":agent")).join(","));
      await p.click("#hist .goaloffer button");
      for (let i = 0; i < 20 && !offered.length; i++) await sleep(250);
      await sleep(300);
      offer.sent = offered.slice();
      offer.note = await p.evaluate(() => document.querySelector("#hist .goaloffer .gonote").textContent);
      // A codex whose /goal switches persistent mode, and it is off: the
      // mode first, and the words only once the record says it is on.
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(), payload: { type: "thread_settings_applied",
                thread_settings: { model: "m", reasoning_effort: "xhigh" } } }]);
      await sleep(1200);
      offered.length = 0;
      await p.click("#hist .goaloffer button");
      for (let i = 0; i < 24 && !offered.length; i++) await sleep(250);
      await sleep(2500);
      offer.modeFirst = offered.slice();
      offer.during = await p.evaluate(() => { const b = document.querySelector("#hist .goaloffer button");
        return b.textContent + "/" + b.disabled + "/" + b.classList.contains("busy"); });
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(), payload: { type: "thread_settings_applied",
                thread_settings: { model: "m", reasoning_effort: "persistent" } } }]);
      for (let i = 0; i < 40 && offered.length < 2; i++) await sleep(250);
      await sleep(400);
      offer.thenWords = offered.slice();
      await p.unroute("**/api/say?**");
      // The mode off again, for what follows.
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(), payload: { type: "thread_settings_applied",
                thread_settings: { model: "m", reasoning_effort: "xhigh" } } }]);
      await sleep(1200);
      // First, as codex 0.180 has it: "/goal <words>" is taken as a message
      // and no goal comes of it. The bar says so -- it said nothing, and the
      // page looked as if no goal had ever been asked for.
      add(f, [{ type: "response_item", timestamp: new Date().toISOString(), payload: { type: "message", role: "user",
                content: [{ type: "input_text", text: "/goal PROVE-THE-PLANNER and freeze it" }] } }]);
      await sleep(1500);
      await p.evaluate(() => refreshGoal());
      await sleep(800);
      const lost = await p.evaluate(() => {
        const o = document.getElementById("goalobj");
        return { text: o.textContent, shown: o.getBoundingClientRect().width > 0, set: document.getElementById("goalset").textContent };
      });
      // Persistent mode switched on -- in the terminal, here -- is what that
      // codex has for a goal: the page says it is on, with the task.
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(), payload: { type: "thread_settings_applied",
                thread_settings: { model: "m", reasoning_effort: "persistent" } } }]);
      await sleep(1500);
      await p.evaluate(() => refreshGoal());
      await sleep(800);
      lost.per = await p.evaluate(() => ({
        st: document.getElementById("goalst").textContent, text: document.getElementById("goalobj").textContent,
        red: document.getElementById("goalobj").classList.contains("lost"),
        setGone: document.getElementById("goalset").classList.contains("gone") }));
      // All of it on a tap; and the tag is a button: working, it stops the
      // turn -- on a second tap -- with an Escape the server sends.
      await p.click("#goalobj");
      lost.full = await p.evaluate(() => { const f = document.getElementById("goalfull");
        return f.classList.contains("gone") ? "" : f.textContent; });
      await p.click("#goalobj");
      lost.fullShut = await p.evaluate(() => document.getElementById("goalfull").classList.contains("gone"));
      const stops = [];
      await p.route("**/api/interrupt?**", async (route) => {
        stops.push(route.request().method());
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "stopped" }) });
      });
      await p.evaluate(() => { ASK_STATE = "working"; goalPerDraw(); });
      lost.working = await p.evaluate(() => document.getElementById("goalst").textContent + "/" + document.getElementById("goalst").disabled);
      await p.click("#goalst");
      lost.armed = await p.evaluate(() => document.getElementById("goalst").textContent);
      lost.afterOne = stops.length;
      await p.click("#goalst");
      await sleep(400);
      lost.afterTwo = stops.join(",");
      await p.evaluate(() => { ASK_STATE = "idle"; document.getElementById("goalst").classList.remove("busy"); goalPerDraw(); });
      lost.idle = await p.evaluate(() => document.getElementById("goalst").textContent);
      await p.unroute("**/api/interrupt?**");
      await sleep(3000);
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(),
                payload: { type: "thread_goal_updated", goal: { objective: "SHIP-THE-PLANNER.md", status: "active" } } }]);
      for (let i = 0; i < 50; i++) {
        await sleep(500);
        goal = await p.evaluate(() => ({
          bar: document.getElementById("goalbar").classList.contains("gone") ? "" : document.getElementById("goalobj").textContent,
          mark: [...document.querySelectorAll("#hist .e.mark.goal")].some((e) => e.textContent.includes("SHIP-THE-PLANNER.md")) }));
        if (goal.bar === "SHIP-THE-PLANNER.md" && goal.mark) break;
        if (i === 10) await p.evaluate(() => refreshGoal());   // the bar polls every 20s
      }
      goal.lost = lost;
      goal.offer = offer;
      // One line: what it is doing at the left, the goal at the right --
      // on a desktop and at a phone's width.
      const row = () => p.evaluate(() => {
        const r = (id) => document.getElementById(id).getBoundingClientRect();
        const s = r("askstate"), g = r("goalbar"), w = r("statusrow");
        return { state: document.getElementById("askstate").textContent,
                 oneLine: Math.abs((s.top + s.bottom) / 2 - (g.top + g.bottom) / 2) < 6 && s.height < 30 && g.height < 34,
                 left: Math.abs(s.left - w.left) <= 2, right: Math.abs(g.right - w.right) <= 2, apart: s.right <= g.left };
      });
      goal.row = await row();
      await p.setViewportSize({ width: 411, height: 800 });
      await sleep(400);
      goal.rowPhone = await row();
      await p.setViewportSize({ width: 1200, height: 800 });
      // The state is a button: active, a tap sends /goal pause; paused, it
      // sends /goal resume. The sends are caught here -- say_e2e.py covers
      // what the server types for a message from the page.
      const sent = [];
      await p.route("**/api/say?**", async (route) => {
        sent.push(JSON.parse(route.request().postData() || "{}").text);
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "sent" }) });
      });
      goal.activeBtn = await p.evaluate(() => document.getElementById("goalst").textContent);
      await p.click("#goalst");
      await sleep(400);
      goal.pauseSent = sent.slice();
      // From the tap until codex records it, the button says so.
      goal.pausing = await p.evaluate(() => {
        const b = document.getElementById("goalst");
        return b.textContent + (b.classList.contains("busy") ? " [busy]" : "") + (b.disabled ? " [disabled]" : "");
      });
      // Paused, with an objective long enough to be cut: the status still
      // shows, whole, ahead of it -- it was the part the ellipsis took.
      add(f, [{ type: "event_msg", timestamp: new Date().toISOString(),
                payload: { type: "thread_goal_updated", goal: {
                  objective: "NEXT-GOAL-ADAPTIVE-AUTONOMY-WITH-A-NAME-LONG-ENOUGH-TO-BE-CUT-v1.md", status: "paused" } } }]);
      await sleep(1500);
      await p.evaluate(() => refreshGoal());
      await sleep(600);
      const paused = () => p.evaluate(() => {
        const st = document.getElementById("goalst"), ob = document.getElementById("goalobj");
        const s = st.getBoundingClientRect(), o = ob.getBoundingClientRect(), w = document.getElementById("statusrow").getBoundingClientRect();
        return { text: st.textContent, shown: !st.classList.contains("gone") && s.width > 0,
                 whole: st.scrollWidth <= st.clientWidth + 1, before: s.right <= o.left + 1, inside: s.left >= w.left && s.right <= w.right };
      });
      goal.paused = await paused();
      await p.setViewportSize({ width: 411, height: 800 });
      await sleep(400);
      goal.pausedPhone = await paused();
      await p.click("#goalst");
      await sleep(400);
      goal.resumeSent = sent.slice(goal.pauseSent.length);
      goal.resuming = await p.evaluate(() => document.getElementById("goalst").textContent);
      // Codex never records this one: after 30s the button shows the state
      // again and says the command has not been taken.
      await sleep(32000);
      const gave = () => p.evaluate(() => ({
        btn: document.getElementById("goalst").textContent,
        note: document.getElementById("goalmsg").classList.contains("gone") ? "" : document.getElementById("goalmsg").textContent,
        banner: document.getElementById("saymsg").textContent }));
      goal.gaveUp = await gave();
      await sleep(8500);
      goal.cleared = await gave();
      await p.setViewportSize({ width: 1200, height: 800 });
      await p.unroute("**/api/say?**");
    }
    // Claude Code's own goal (docs/goals.md): set, judged, cleared -- each a
    // goal_status record in its transcript -- shown on the same line. It has
    // no pause: the button on an active goal clears it, on a second tap.
    const cg = {};
    if (kind === "claude") {
      const gs = (att) => ({ type: "attachment", timestamp: new Date().toISOString(), cwd, attachment: Object.assign({ type: "goal_status" }, att) });
      const bar = async () => {
        await sleep(1200);
        await p.evaluate(() => refreshGoal());
        await sleep(600);
        return p.evaluate(() => {
          const st = document.getElementById("goalst"), ob = document.getElementById("goalobj");
          return (document.getElementById("goalbar").classList.contains("gone") ? "hidden" : "shown") + "|"
            + (st.classList.contains("gone") ? "" : st.textContent) + (st.disabled ? "" : "*") + "|"
            + (ob.classList.contains("none") || document.getElementById("goalbar").classList.contains("nogoal") ? "" : ob.textContent) + "|"
            + document.getElementById("goalset").textContent;
        });
      };
      cg.none = await bar();
      add(f, [gs({ met: false, sentinel: true, condition: "KEEP-THE-TESTS-GREEN until the release is cut" })]);
      cg.active = await bar();
      add(f, [gs({ met: false, condition: "KEEP-THE-TESTS-GREEN until the release is cut", reason: "two tests still fail" })]);
      cg.judged = await bar();
      await p.click("#goalobj");
      cg.full = await p.evaluate(() => { const g = document.getElementById("goalfull"); return g.classList.contains("gone") ? "" : g.textContent; });
      await p.click("#goalobj");
      const sent = [];
      await p.route("**/api/say?**", async (route) => {
        sent.push(JSON.parse(route.request().postData() || "{}").text);
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ result: "sent" }) });
      });
      await p.click("#goalst");
      await sleep(300);
      cg.armed = (await p.evaluate(() => document.getElementById("goalst").textContent)) + "/" + sent.length;
      await p.click("#goalst");
      await sleep(500);
      cg.clearSent = sent.slice();
      cg.clearing = await p.evaluate(() => document.getElementById("goalst").textContent);
      add(f, [gs({ met: true, sentinel: true, condition: "KEEP-THE-TESTS-GREEN until the release is cut" })]);
      for (let i = 0; i < 20; i++) { await sleep(500); if (await p.evaluate(() => document.getElementById("goalst").classList.contains("gone"))) break; }
      cg.cleared = await bar();
      add(f, [gs({ met: false, sentinel: true, condition: "SHIP-IT" }), gs({ met: true, condition: "SHIP-IT", reason: "it shipped" })]);
      cg.achieved = await bar();
      // A goal the agent proposes carries its Set goal button here too.
      add(f, [{ type: "assistant", timestamp: new Date().toISOString(), cwd, uuid: "a9",
                message: { role: "assistant", content: [{ type: "text", text: "Try this:\n\n```text\n/goal REACH-ORBIT and hold it\n```" }] } }]);
      sent.length = 0;
      for (let i = 0; i < 20; i++) {
        await sleep(500);
        await p.evaluate(() => tick(true));
        if (await p.locator("#hist .goaloffer button").count()) break;
      }
      cg.offered = await p.locator("#hist .goaloffer button").count();
      if (cg.offered) { await p.click("#hist .goaloffer button"); for (let i = 0; i < 20 && !sent.length; i++) await sleep(250); }
      cg.offerSent = sent.slice();
      // Sent, and not yet in the session's record: the button is still at
      // it, pulsing -- it went straight back to "Set goal", and the press
      // looked like one that had done nothing. Recorded, it says so.
      await sleep(2500);
      const offer = () => p.evaluate(() => {
        const b = document.querySelector("#hist .goaloffer button");
        return b.textContent + "/" + b.disabled + "/" + b.classList.contains("busy") + "/" + getComputedStyle(b).animationName
          + " note:" + document.querySelector("#hist .goaloffer .gonote").textContent;
      });
      cg.setting = await offer();
      add(f, [gs({ met: false, sentinel: true, condition: "REACH-ORBIT and hold it" })]);
      for (let i = 0; i < 16; i++) { await sleep(500); if (!(await offer()).startsWith("setting")) break; }
      cg.set = await offer();
      await p.unroute("**/api/say?**");
    }
    console.log(JSON.stringify({ kind, firstShown: first, keptSelection, lastReplyShownWithoutReload: seen, lastTitle, firstTitle, goal, cg }));
    ok = ok && first && keptSelection && seen && stamped
         && (kind !== "claude" || (cg.none === "shown|||set goal"
             && cg.active === "shown|active ✕*|KEEP-THE-TESTS-GREEN until the release is cut|change"
             && cg.judged === cg.active && cg.full === "KEEP-THE-TESTS-GREEN until the release is cut\n\nits last check: two tests still fail"
             && cg.armed === "clear it?/0" && JSON.stringify(cg.clearSent) === '["/goal clear"]' && cg.clearing === "clearing…"
             && cg.cleared === "shown|||set goal" && cg.achieved === "shown|achieved|SHIP-IT|change"
             && cg.offered === 1 && JSON.stringify(cg.offerSent) === '["/goal REACH-ORBIT and hold it"]'
             && cg.setting === "setting…/true/true/goalbusy note:"
             && cg.set === "Set goal/false/false/none note:set — it is the goal now"))
         && (kind !== "codex" || (goal.bar === "SHIP-THE-PLANNER.md" && goal.mark
             && [goal.row, goal.rowPhone].every((r) => r && r.state && r.oneLine && r.left && r.right && r.apart)
             && [goal.paused, goal.pausedPhone].every((s) => s && s.text === "paused ▶" && s.shown && s.whole && s.before && s.inside)
             && goal.activeBtn === "active ⏸"
             && goal.offer && goal.offer.buttons === "PRE:agent"
             && JSON.stringify(goal.offer.sent) === JSON.stringify(["/goal REACH-ORBIT and hold it\nwith a second line"])
             && /^sent/.test(goal.offer.note)
             && JSON.stringify(goal.offer.modeFirst) === '["/goal"]' && goal.offer.during === "setting…/true/true"
             && JSON.stringify(goal.offer.thenWords) === JSON.stringify(["/goal", "/goal REACH-ORBIT and hold it\nwith a second line"])
             && goal.lost && goal.lost.set === "turn on persistent mode"
             && goal.lost.per && /^persistent [⏸▶]$/.test(goal.lost.per.st) && goal.lost.per.text === "PROVE-THE-PLANNER and freeze it"
             && goal.lost.full === "PROVE-THE-PLANNER and freeze it" && goal.lost.fullShut
             && goal.lost.working === "persistent ⏸/false" && goal.lost.armed === "stop it?" && goal.lost.afterOne === 0
             && goal.lost.afterTwo === "POST" && goal.lost.idle === "persistent ▶"
             && !goal.lost.per.red && goal.lost.per.setGone
             && goal.lost.shown && /^no goal set — codex took “\/goal PROVE-THE-PLANNER and freeze it” as a plain message$/.test(goal.lost.text)
             && JSON.stringify(goal.pauseSent) === '["/goal pause"]'
             && JSON.stringify(goal.resumeSent) === '["/goal resume"]'
             && goal.pausing === "pausing… [busy] [disabled]" && goal.resuming === "resuming…"
             && goal.gaveUp.btn === "paused ▶" && /not taken yet/.test(goal.gaveUp.note) && goal.gaveUp.banner === ""
             && goal.cleared.note === ""));
    await p.close();
  }
  // codex asking the person (request_user_input_async): shown in the web
  // view with its options; a tap on one under each question puts both in
  // the box, to send as one message. It was a hidden tool call.
  {
    const p = await b.newPage({ viewport: { width: 1200, height: 800 } });
    await p.goto(process.env.BASE + "/t?name=cx");
    await sleep(2500);
    add(process.env.CODEX_T, [{ type: "response_item", timestamp: new Date().toISOString(), payload: {
      type: "function_call", name: "request_user_input_async", call_id: "q1",
      arguments: JSON.stringify({ questions: [
        { title: "Which use case first?", options: ["Imagery alert", "Vehicle response"] },
        { title: "Measured inputs?", options: ["Assume for now", "Measured available"] }] }) } }]);
    let asked = null;
    for (let i = 0; i < 30 && !asked; i++) {
      await sleep(500);
      asked = await p.evaluate(() => {
        const e = document.querySelector("#hist .e.ask");
        return e ? { qs: e.querySelectorAll(".q").length, opts: e.querySelectorAll(".qopt").length } : null;
      });
    }
    if (asked) {
      await p.click('#hist .qopt[data-opt="Vehicle response"]');
      await p.click('#hist .qopt[data-opt="Assume for now"]');
      await sleep(200);
    }
    const box = await p.evaluate(() => document.getElementById("saytext").value);
    const q = { asked, box };
    console.log(JSON.stringify({ questions: q }));
    ok = ok && asked && asked.qs === 2 && asked.opts === 4
         && box === "Which use case first?\n→ Vehicle response\n\nMeasured inputs?\n→ Assume for now";
    await p.close();
  }
  // A page opened before its session has a transcript -- a codex makes its
  // file on the first message -- picks it up when it appears, without a
  // reload. It said "no transcript" for good, and messages sent from it
  // stayed "queued".
  {
    const p = await b.newPage({ viewport: { width: 1200, height: 800 } });
    await p.goto(process.env.BASE + "/t?name=cy");
    await sleep(2500);
    const before = await p.evaluate(() => document.getElementById("hist").innerText);
    add(process.env.LATE_T, [
      { type: "session_meta", timestamp: new Date().toISOString(), payload: { cwd: process.env.YCWD } },
      { type: "response_item", timestamp: new Date().toISOString(), payload: { type: "message", role: "user",
        content: [{ type: "input_text", text: "the first message" }] } },
      { type: "response_item", timestamp: new Date().toISOString(), payload: { type: "message", role: "assistant",
        content: [{ type: "output_text", text: "A LATE ANSWER" }] } }]);
    let shown = false;
    for (let i = 0; i < 40 && !shown; i++) {
      await sleep(500);
      shown = await p.evaluate(() => document.getElementById("hist").innerText.includes("A LATE ANSWER"));
    }
    const header = await p.evaluate(() => document.body.innerText.includes("no transcript found"));
    const late = { before: before.includes("no transcript"), shown, headerCleared: !header };
    console.log(JSON.stringify({ late }));
    ok = ok && late.before && late.shown && late.headerCleared;
    await p.close();
  }
  await b.close();
  process.exit(ok ? 0 : 1);
})();
