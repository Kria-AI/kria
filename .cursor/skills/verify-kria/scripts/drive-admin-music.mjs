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
const user = process.env.VERIFY_KRIA_ADMIN_USER ?? "";
const password = process.env.VERIFY_KRIA_ADMIN_PASSWORD ?? "";
const token = process.env.VERIFY_KRIA_ADMIN_TOKEN ?? "";

if (!base || !evidenceRoot) {
  console.error("VERIFY_KRIA_BASE_URL and VERIFY_KRIA_EVIDENCE are required");
  process.exit(2);
}
if (!user || !password || !token) {
  console.error(
    "unmet precondition: VERIFY_KRIA_ADMIN_USER, VERIFY_KRIA_ADMIN_PASSWORD, and VERIFY_KRIA_ADMIN_TOKEN",
  );
  process.exit(2);
}

const dir = path.join(evidenceRoot, "admin-music");
await mkdir(dir, { recursive: true });
const notes = [];
const note = (line) => {
  notes.push(line);
  console.log(line);
};

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  httpCredentials: { username: user, password },
  recordVideo: { dir, size: { width: 1440, height: 900 } },
});
const page = await context.newPage();

try {
  const response = await page.goto(`${base}/admin/music`, {
    waitUntil: "domcontentloaded",
    timeout: 60_000,
  });
  note(`http=${response ? response.status() : "none"}`);
  if (!response || response.status() !== 200) {
    throw new Error(`admin music did not return 200 (got ${response ? response.status() : "none"})`);
  }

  await page.getByRole("heading", { name: "Kria Admin" }).waitFor({ timeout: 30_000 });
  await page.getByPlaceholder("Admin token").fill(token);
  await page.screenshot({ path: path.join(dir, "auth-gate.png") });
  await page.getByRole("button", { name: "Sign In" }).click();

  await page.getByRole("heading", { name: "Music Tracks" }).waitFor({ timeout: 30_000 });
  await page.getByText("Loading…").waitFor({ state: "hidden", timeout: 30_000 }).catch(() => {});
  const failed = page.getByText(/Failed to load tracks|Backend unavailable|Admin API not configured|Invalid admin token/);
  if (await failed.count()) {
    throw new Error(`music list failed: ${(await failed.first().textContent()) ?? "unknown"}`);
  }
  const empty = page.getByText("No tracks yet.");
  const trackLink = page.locator('a[href^="/admin/music/"]');
  const emptyVisible = await empty.isVisible().catch(() => false);
  const trackCount = await trackLink.count();
  if (!emptyVisible && trackCount === 0) {
    throw new Error("music list never reached an empty state or a track link");
  }
  note(emptyVisible ? "list=empty" : `list=tracks count=${trackCount}`);
  await writeFile(path.join(dir, "list.aria.txt"), await page.locator("body").ariaSnapshot());
  await page.screenshot({ path: path.join(dir, "list.png") });

  await page.getByRole("button", { name: "From URL" }).click();
  await page.getByPlaceholder("YouTube or SoundCloud URL").waitFor({ timeout: 15_000 });
  await page.screenshot({ path: path.join(dir, "from-url.png") });
  note("from_url=visible");
  note("verdict=passed");
  note("beat_analysis=not-exercised");
} catch (error) {
  note("verdict=failed");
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
    await rename(await video.path(), path.join(dir, "admin-music.webm"));
    note("video=admin-music.webm");
  }
  await writeFile(path.join(dir, "drive.log"), `${notes.join("\n")}\n`);
}
