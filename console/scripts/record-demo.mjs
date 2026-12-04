// Records about a minute of the console handling disruptions.
//
//   node scripts/record-demo.mjs [console URL] [output directory]
//
// Expects a freshly started stack (plan version 0). Writes demo.webm and two
// stills. scripts/make_media.sh turns the video into an MP4 and a GIF.
import { mkdirSync, renameSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const url = process.argv[2] ?? "http://localhost:5173/";
const out = process.argv[3] ?? "../docs/media";
mkdirSync(out, { recursive: true });

const size = { width: 1440, height: 900 };
const browser = await chromium.launch({
  // Software WebGL, so the globe renders without a display or GPU.
  args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
});
const context = await browser.newContext({ viewport: size, recordVideo: { dir: out, size } });
const page = await context.newPage();
const wait = (ms) => page.waitForTimeout(ms);
const press = (name) => page.getByRole("button", { name, exact: false }).first().click();
const busiest = () => page.locator("tbody tr.nominal").first().click();

await page.goto(url);
await page.waitForSelector(".app");
await wait(4000);

await press("300x");
await press("play");
await wait(8000); // routine operations: satellites sweeping, observations firing

await press("urgent request"); // a new high-priority target appears
await wait(5000);

await busiest(); // fly to the busiest satellite in service, then lose it
await wait(2500);
await press("lose satellite");
await wait(6000);
await page.screenshot({ path: join(out, "..", "img", "console.png") });

await press("urgent request");
await wait(5000);
await busiest();
await press("derate to 50%");
await wait(5000);

await press("Audit trail");
await wait(4000);
await page.screenshot({ path: join(out, "console-audit.png") });
await press("Plan change");
await wait(2500);
await press("outage, one orbit");
await wait(6000);

const video = page.video();
await context.close();
renameSync(await video.path(), join(out, "demo.webm"));
await browser.close();
console.log(`recorded ${join(out, "demo.webm")}`);
