// Records about a minute of the console handling disruptions.
//
//   node scripts/record-demo.mjs [console URL] [output directory]
//
// Expects a freshly started stack (plan version 0). Writes demo.webm and, in
// ../img, the README's stills. scripts/make_media.sh turns the video into an
// MP4 and a GIF.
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

await press("300×");
await press("play");
await wait(8000); // routine operations: satellites sweeping, observations firing

await press("urgent request"); // a new high-priority target appears
await wait(5000);

await busiest(); // fly to the busiest satellite in service, then lose it
await wait(2500);
await press("lose satellite");
await wait(6000);

await press("urgent request");
await wait(5000);
await busiest();
await press("derate to 50%");
await wait(5000);

await press("Audit trail");
await wait(4000);
await press("Plan change");
await wait(2500);
await press("outage, one orbit");
await wait(6000);

const video = page.video();
await context.close();
renameSync(await video.path(), join(out, "demo.webm"));

// Stills, sharper than the video, of the plan as the recording left it.
const img = join(out, "..", "img");
const still = await (await browser.newContext({ viewport: size, deviceScaleFactor: 1.5 })).newPage();
const shoot = (target, name) => target.screenshot({ path: join(img, name), timeout: 120_000 });
await still.goto(url);
await still.waitForSelector(".app");
await still.getByRole("button", { name: "play", exact: true }).click();
await still.waitForTimeout(8000);
// one live change, so the header has a data age to show
await still.getByRole("button", { name: "Urgent request", exact: true }).click();
await still.getByText("data age p95").waitFor({ timeout: 60_000 });
// the satellite lost for good: the disruption that moved the most
await still.locator(".feed-row", { hasText: "rest of the horizon" }).first().click();
await still.waitForTimeout(12_000); // let the imagery load and the passes come round
await shoot(still, "console.png");
await shoot(still.locator("aside"), "plan-change.png");
await still.getByRole("button", { name: "Audit trail" }).click();
await still.waitForTimeout(3000);
await shoot(still.locator("aside"), "audit-trail.png");
await browser.close();
console.log(`recorded ${join(out, "demo.webm")}`);
