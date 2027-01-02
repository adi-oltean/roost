// What the made-up instance's stand-in sessions are said to be doing
// (docs/screenshots.md): they are not running, so the dashboard's listing is
// the server's own with each card's state filled in here, and the line above
// a session's message box likewise. Shared by the README's pictures and the
// demo site, which show the same instance.
exports.STATE = {
  "atlas": { state: "claude", cc: "busy", href: "t?name=atlas", model: "opus",
             snip: "Working on the cold-cache case now: the test will warm the cache itself and then measure." },
  "term:atlas-cx": { state: "running", cc: "idle", snip: "Reviewed the retry schedule: no objections." },
  "orbit": { state: "claude", cc: "waiting", href: "t?name=orbit", model: "sonnet",
             snip: "May I add a notification for it? It needs the mail settings, which I should not change without asking." },
  "term:orbit-gk": { state: "running", cc: "busy", snip: "Reading the scheduler's tests." },
  "term:quill": { state: "running", cc: "watching",
                  snip: "Running it now over the 2,400 sample documents; it takes about twenty minutes." },
};
exports.ASK = {
  atlas: { kind: "claude", state: "working", command: null, text: "" },
  orbit: { kind: "claude", state: "waiting", command: null, text: "Claude Code is asking a question in the terminal" },
  quill: { kind: "codex", state: "working", watching: true, command: null, text: "" },
};
exports.PEERS = [{ kind: "claude", name: "atlas", session: "atlas", via: "dtach" },
                 { kind: "claude", name: "orbit", session: "orbit", via: "dtach" },
                 { kind: "codex", name: "quill", session: "quill", via: "dtach" }];
