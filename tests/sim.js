// The device half of the simulators; the network half is in fwd.py (NET=,
// NET_DROP=), below the browser, so it slows websockets too.
//
//   DEVICE=desktop  1280x800, mouse (the default)
//   DEVICE=phone    Pixel 7: 412x839 at dpr 2.6, touch, mobile UA, and the
//                   CPU slowed 4x -- the phone the dashboard is used from
//                   is an Android Chrome at 411 wide, and a fast desktop
//                   CPU hides the costs that make it janky there
//
// Use: const { newPage, DEVICE } = require("./sim.js");
//      const p = await newPage(browser);
const { devices } = require(process.env.PW_PATH);

const DEVICE = process.env.DEVICE || "desktop";
const PROFILES = {
  desktop: { ctx: { viewport: { width: 1280, height: 800 } }, cpu: 1 },
  phone: { ctx: { ...devices["Pixel 7"] }, cpu: 4 },
};
if (!PROFILES[DEVICE]) {
  console.error("DEVICE must be one of " + Object.keys(PROFILES).join(", "));
  process.exit(2);
}

// Waits written for a fast link fail on a slow one for the wrong reason.
// T(ms) stretches them by the network profile; it does not hide slowness
// the user would see, it only stops a check firing before the page could
// possibly have answered.
const NET = process.env.NET || "lan";
const SCALE = { lan: 1, low: 1.2, high: 3, airplane: 8 }[NET] || 1;
const T = (ms) => Math.round(ms * SCALE);

// extra: context options that win over the profile (a viewport for a shot)
// device: override DEVICE for this one page (the phone shots in shots.js)
async function newPage(browser, extra = {}, device = DEVICE) {
  const prof = PROFILES[device];
  const ctx = await browser.newContext({ ...prof.ctx, ...extra });
  const page = await ctx.newPage();
  if (prof.cpu > 1) {
    const cdp = await ctx.newCDPSession(page);
    await cdp.send("Emulation.setCPUThrottlingRate", { rate: prof.cpu });
  }
  return page;
}

// A finger drag on a touch page: Playwright has tap but no swipe, and the
// terminal's scroller is driven by touchstart/touchmove/touchend.
async function swipe(page, x, y0, y1, steps = 12) {
  const cdp = await page.context().newCDPSession(page);
  const pt = (y) => [{ x, y }];
  await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: pt(y0) });
  for (let i = 1; i <= steps; i++) {
    await cdp.send("Input.dispatchTouchEvent",
                   { type: "touchMove", touchPoints: pt(y0 + (y1 - y0) * i / steps) });
  }
  await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
}

module.exports = { newPage, swipe, T, DEVICE, NET };
