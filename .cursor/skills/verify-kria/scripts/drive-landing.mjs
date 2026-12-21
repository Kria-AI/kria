import { createRequire } from "node:module";
import { mkdir, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";

const webRoot = process.env.VERIFY_KRIA_WEB_ROOT;
if (!webRoot) {
  console.error("VERIFY_KRIA_WEB_ROOT is required");
  process.exit(2);
}
const require = createRequire(pathToFileURL(path.join(webRoot, "package.json")));
const { chromium } = require("@playwright/test");

const base = process.env.VERIFY_KRIA_BASE_URL;
const evidenceRoot = process.env.VERIFY_KRIA_EVIDENCE;
if (!base || !evidenceRoot) {
  console.error("VERIFY_KRIA_BASE_URL and VERIFY_KRIA_EVIDENCE are required");
  process.exit(2);
}

const dir = path.join(evidenceRoot, "landing");
await mkdir(dir, { recursive: true });

const notes = [];
const note = (line) => {
  notes.push(line);
  console.log(line);
};

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  recordVideo: { dir, size: { width: 1440, height: 900 } },
});
const page = await context.newPage();
await page.emulateMedia({ reducedMotion: "no-preference" });

try {
  await page.goto(`${base}/`, { waitUntil: "domcontentloaded", timeout: 60_000 });
  const heading = page.getByRole("heading", {
    level: 1,
    name: "Kria turns the moments in your camera roll into finished short-form videos.",
  });
  await heading.waitFor({ state: "attached", timeout: 60_000 });
  note("heading=attached");

  const play = page.getByRole("button", { name: "Play hero reel" });
  const pause = page.getByRole("button", { name: "Pause hero reel" });
  // The first paused+Play frame is transient: muted autoplay flips it to
  // Pause a moment later. Accept Pause only once the element is actually
  // playing, and accept Play only after autoplay has given up (data-static).
  await page.waitForFunction(() => {
    const video = document.querySelector("video");
    const button = document.querySelector(
      'button[aria-label="Play hero reel"], button[aria-label="Pause hero reel"]',
    );
    const root = document.querySelector("[data-static]");
    if (!video || !button || video.readyState < 2) return false;
    const showingPause = button.getAttribute("aria-label") === "Pause hero reel";
    if (showingPause && !video.paused) return true;
    return root?.getAttribute("data-static") === "true" && !showingPause && video.paused;
  }, null, { timeout: 20_000 });

  if (await pause.isVisible()) {
    note("settled=playing");
    await writeFile(path.join(dir, "before-pause.aria.txt"), await page.locator("body").ariaSnapshot());
    await page.screenshot({ path: path.join(dir, "before-pause.png") });
    await pause.click();
    await play.waitFor({ state: "visible", timeout: 15_000 });
    const paused = await page.locator("video").first().evaluate((node) => node.paused);
    note(`hero_paused=${paused}`);
    if (!paused) throw new Error("Pause hero reel left the hero video playing");
    await writeFile(path.join(dir, "after-pause.aria.txt"), await page.locator("body").ariaSnapshot());
    await page.screenshot({ path: path.join(dir, "after-pause.png") });
    note("captured=after-pause");

    await play.click();
    await pause.waitFor({ state: "visible", timeout: 15_000 });
    const playing = await page.locator("video").first().evaluate((node) => !node.paused);
    note(`hero_playing=${playing}`);
    if (!playing) throw new Error("Play hero reel did not start the hero video");
    await writeFile(path.join(dir, "after-play.aria.txt"), await page.locator("body").ariaSnapshot());
    await page.screenshot({ path: path.join(dir, "after-play.png") });
    note("captured=after-play");
  } else {
    note("settled=paused");
    await play.waitFor({ state: "visible", timeout: 15_000 });
    await writeFile(path.join(dir, "before-play.aria.txt"), await page.locator("body").ariaSnapshot());
    await page.screenshot({ path: path.join(dir, "before-play.png") });
    await play.click();
    await pause.waitFor({ state: "visible", timeout: 15_000 });
    const playing = await page.locator("video").first().evaluate((node) => !node.paused);
    note(`hero_playing=${playing}`);
    if (!playing) throw new Error("Play hero reel did not start the hero video");
    await writeFile(path.join(dir, "after-play.aria.txt"), await page.locator("body").ariaSnapshot());
    await page.screenshot({ path: path.join(dir, "after-play.png") });
    note("captured=after-play");

    await pause.click();
    await play.waitFor({ state: "visible", timeout: 15_000 });
    const paused = await page.locator("video").first().evaluate((node) => node.paused);
    note(`hero_paused=${paused}`);
    if (!paused) throw new Error("Pause hero reel left the hero video playing");
    await page.screenshot({ path: path.join(dir, "after-pause.png") });
    note("captured=after-pause");
  }

  await page.goto(`${base}/privacy`, { waitUntil: "domcontentloaded", timeout: 60_000 });
  await page.getByRole("heading", { name: "Privacy Policy" }).waitFor({ timeout: 30_000 });
  await page.screenshot({ path: path.join(dir, "privacy.png") });
  note("privacy=visible");

  await page.goto(`${base}/terms`, { waitUntil: "domcontentloaded", timeout: 60_000 });
  await page.getByRole("heading", { name: "Terms of Service" }).waitFor({ timeout: 30_000 });
  await page.screenshot({ path: path.join(dir, "terms.png") });
  note("terms=visible");

  await page.goto(`${base}/support`, { waitUntil: "domcontentloaded", timeout: 60_000 });
  await page.getByRole("heading", { name: "Kria iPhone support" }).waitFor({ timeout: 30_000 });
  await page.screenshot({ path: path.join(dir, "support.png") });
  note("support=visible");

  note("verdict=passed");
} catch (error) {
  note(`verdict=failed`);
  note(`error=${error instanceof Error ? error.message : String(error)}`);
  try {
    await page.screenshot({ path: path.join(dir, "failure.png") });
  } catch {
    note("failure_screenshot=unavailable");
  }
  await writeFile(path.join(dir, "drive.log"), `${notes.join("\n")}\n`);
  throw error;
} finally {
  const video = page.video();
  await context.close();
  await browser.close();
  if (video) {
    const saved = await video.path();
    await rename(saved, path.join(dir, "landing.webm"));
    note("video=landing.webm");
  }
  await writeFile(path.join(dir, "drive.log"), `${notes.join("\n")}\n`);
}
