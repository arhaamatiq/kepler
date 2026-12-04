// Records the console handling a short run of disruptions.
//
//   node scripts/record-demo.mjs [console URL] [output directory]
//
// Expects a freshly started stack (plan version 0). Writes demo.webm, a
// still (console.png) and numbered frames for a GIF.
import { mkdirSync, renameSync, rmSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const url = process.argv[2] ?? "http://localhost:5173/";
const out = process.argv[3] ?? "../docs/media";
const frames = join(out, "frames");
rmSync(frames, { recursive: true, force: true });
mkdirSync(frames, { recursive: true });

const size = { width: 1440, height: 900 };
const browser = await chromium.launch({
  // Software WebGL, so the globe renders without a display or GPU.
  args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
});
const context = await browser.newContext({ viewport: size, recordVideo: { dir: out, size } });
const page = await context.newPage();

let frame = 0;
let capturing = false;
async function hold(ms) {
  // While capturing, a frame every 250 ms; otherwise just wait.
  const until = Date.now() + ms;
  while (Date.now() < until) {
    if (capturing) await page.screenshot({ path: join(frames, `${String(frame++).padStart(4, "0")}.png`) });
    await page.waitForTimeout(capturing ? 150 : 250);
  }
}
const press = (name) => page.getByRole("button", { name, exact: false }).first().click();

await page.goto(url);
await page.waitForSelector(".app");
await hold(4000);

await press("300x");
await press("play");
await hold(7000); // routine operations: satellites sweeping, observations firing

capturing = true;
await hold(1500);
await press("urgent request"); // a new high-priority target appears
await hold(4500);

// Lose the busiest satellite in service.
await page.locator("tbody tr.nominal").first().click();
await hold(1200);
await press("lose satellite");
await hold(5000);
capturing = false;

await press("urgent request");
await hold(4000);
await page.locator("tbody tr.nominal").first().click();
await press("derate to 50%");
await hold(4000);
await press("Audit trail");
await hold(4000);
await page.screenshot({ path: join(out, "console-audit.png") });
await press("Plan change");
await hold(2500);
await page.screenshot({ path: join(out, "console.png") });
await hold(6000);

const video = page.video();
await context.close();
renameSync(await video.path(), join(out, "demo.webm"));
await browser.close();
console.log(`recorded ${join(out, "demo.webm")} and ${frame} GIF frames`);
