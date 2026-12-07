import type { CanvasKit, Image, MallocObj, Surface } from "npm:canvaskit-wasm@0.40.0";
import limits from "../motion-limits.json" with { type: "json" };
import { createSceneDrawer, isAffineList } from "../scene/draw.ts";
import {
  type Box,
  EMOJI_FAMILY,
  type MatrixTrack,
  type SceneRenderReceipt,
  type SceneRenderRequest,
  type SceneTextReceipt,
  type Track,
} from "../scene/types.ts";
import { loadServerCanvasKit } from "./canvaskit-init.ts";

// Emscripten prints through console.log, and stdout carries raw frames only.
console.log = console.error;
console.info = console.error;
console.debug = console.error;

const started = performance.now();
const MAX_PIXELS = 2_073_600;
const MAX_FRAMES = limits.timeline_max_seconds * limits.motion_fps;
const MAX_ITEMS = 256;
const ITEM_KINDS = new Set(["rect", "circle", "line", "arrow", "path", "picture", "text"]);
const BACKGROUND_TYPES = new Set(["solid", "gradient", "picture", "field", "transparent"]);

function fail(message: string): never {
  console.error(message);
  Deno.exit(2);
}

const isFiniteNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const isFrame = (value: unknown, frames: number) => Number.isInteger(value) && (value as number) >= 0 && (value as number) < frames;
const isAffine = (value: unknown) => Array.isArray(value) && value.length === 6 && value.every(isFiniteNumber);

function checkTrack(track: Track, frames: number, where: string) {
  if (isFiniteNumber(track)) return;
  if (!Array.isArray(track) || track.length !== frames) fail(`track_length:${where}`);
  if (!track.every(isFiniteNumber)) fail(`invalid_track:${where}`);
}

function checkMatrix(track: MatrixTrack, frames: number, where: string) {
  if (!Array.isArray(track)) fail(`invalid_track:${where}`);
  if (!isAffineList(track)) {
    if (!isAffine(track)) fail(`invalid_track:${where}`);
    return;
  }
  if (track.length !== frames) fail(`track_length:${where}`);
  if (!track.every(isAffine)) fail(`invalid_track:${where}`);
}

function parseRequest(raw: unknown): SceneRenderRequest {
  const request = raw as SceneRenderRequest;
  if (!request || typeof request !== "object" || request.version !== 1) fail("unsupported_request_version");
  const { width, height, scale, duration_frames: frames } = request;
  if (
    !Number.isInteger(width) || !Number.isInteger(height) || width <= 0 || height <= 0 ||
    width * height > MAX_PIXELS || !isFiniteNumber(scale) || scale <= 0
  ) {
    fail("invalid_output_dimensions");
  }
  if (!Number.isInteger(frames) || frames < 1 || frames > MAX_FRAMES) fail("invalid_duration_frames");
  for (const field of ["stills", "fonts", "images", "items"] as const) {
    if (!Array.isArray(request[field])) fail(`invalid_request:${field}`);
  }
  if (request.items.length > MAX_ITEMS) fail("too_many_items");
  for (const still of request.stills) if (!isFrame(still.frame, frames)) fail(`invalid_still_frame:${still.frame}`);
  const families = new Set(request.fonts.map((font) => font.family));
  const assets = new Set(request.images.map((image) => image.asset_id));
  const background = request.background;
  if (!background || !BACKGROUND_TYPES.has(background.type)) fail(`unknown_background:${background?.type}`);
  if (background.type === "picture" && !assets.has(background.asset_id)) fail(`unknown_asset:${background.asset_id}`);
  for (const item of request.items) {
    if (!ITEM_KINDS.has(item.kind)) fail(`unknown_kind:${item.kind}`);
    checkTrack(item.opacity, frames, `${item.id}.opacity`);
    checkTrack(item.draw, frames, `${item.id}.draw`);
    checkMatrix(item.matrix, frames, `${item.id}.matrix`);
    if (item.kind === "picture" && !assets.has(item.asset_id)) fail(`unknown_asset:${item.asset_id}`);
    if (item.kind !== "text") continue;
    if (!families.has(item.font)) fail(`unknown_font:${item.font}`);
    if (Array.isArray(item.text) && item.text.length !== frames) fail(`track_length:${item.id}.text`);
    if (!isFrame(item.probe_frame, frames)) fail(`invalid_probe_frame:${item.id}`);
  }
  return request;
}

async function readOrFail(path: string, failure: string): Promise<Uint8Array> {
  try {
    return await Deno.readFile(path);
  } catch {
    fail(failure);
  }
}

// Decode once into a mipmapped raster so per-frame draws never re-decode
// a lazy image or alias when a large photo is drawn small.
function decodeRaster(CK: CanvasKit, bytes: Uint8Array): Image | null {
  const encoded = CK.MakeImageFromEncoded(bytes);
  if (!encoded) return null;
  const info = {
    width: encoded.width(),
    height: encoded.height(),
    colorType: CK.ColorType.RGBA_8888,
    alphaType: CK.AlphaType.Premul,
    colorSpace: CK.ColorSpace.SRGB,
  };
  const pixels = encoded.readPixels(0, 0, info);
  encoded.delete();
  if (!(pixels instanceof Uint8Array)) return null;
  const raster = CK.MakeImage(info, pixels, info.width * 4);
  if (!raster) return null;
  const mipmapped = raster.makeCopyWithDefaultMipmaps();
  raster.delete();
  return mipmapped;
}

function writeAll(bytes: Uint8Array) {
  let offset = 0;
  while (offset < bytes.length) offset += Deno.stdout.writeSync(bytes.subarray(offset));
}

function writeStill(CK: CanvasKit, surface: Surface, path: string) {
  const image = surface.makeImageSnapshot();
  const png = image.encodeToBytes(CK.ImageFormat.PNG, 100);
  image.delete();
  if (!png) throw new Error(`png_encode_failed:${path}`);
  Deno.writeFileSync(path, png);
}

function inkBox(pixels: MallocObj, width: number, height: number): Box | null {
  const bytes = pixels.toTypedArray() as Uint8Array;
  let x0 = width, y0 = height, x1 = -1, y1 = -1;
  for (let y = 0; y < height; y++) {
    const row = y * width * 4 + 3;
    for (let x = 0; x < width; x++) {
      if (bytes[row + x * 4] <= 32) continue;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      y1 = y;
    }
  }
  return x1 < 0 ? null : [x0, y0, x1 + 1, y1 + 1];
}

const SRGB_TO_LINEAR = Float64Array.from({ length: 256 }, (_, i) => {
  const c = i / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
});
const LUMA_BINS = 65536;

function backdropLuma(pixels: MallocObj, width: number, [x0, y0, x1, y1]: Box): [number, number, number] | null {
  const bytes = pixels.toTypedArray() as Uint8Array;
  const bins = new Uint32Array(LUMA_BINS);
  let count = 0;
  for (let y = y0; y < y1; y++) {
    for (let x = x0; x < x1; x++) {
      const i = (y * width + x) * 4;
      // The phone supplies the footage later. Clear pixels have no background
      // luminance here, even though their premultiplied RGB bytes are black.
      if (bytes[i + 3] === 0) continue;
      count++;
      const luma = 0.2126 * SRGB_TO_LINEAR[bytes[i]] + 0.7152 * SRGB_TO_LINEAR[bytes[i + 1]] +
        0.0722 * SRGB_TO_LINEAR[bytes[i + 2]];
      bins[Math.round(luma * (LUMA_BINS - 1))]++;
    }
  }
  if (count === 0) return null;
  const percentile = (p: number) => {
    const rank = Math.floor(p * (count - 1));
    let seen = 0;
    for (let bin = 0; bin < LUMA_BINS; bin++) {
      seen += bins[bin];
      if (seen > rank) return round(bin / (LUMA_BINS - 1), 5);
    }
    return 1;
  };
  return [percentile(0.1), percentile(0.5), percentile(0.9)];
}

function round(value: number, digits: number): number {
  const factor = 10 ** digits;
  return Math.round(value * factor) / factor;
}

const requestPath = Deno.args[0];
if (!requestPath) fail("usage: render-scene.ts REQUEST.json");
let raw: unknown;
try {
  raw = JSON.parse(await Deno.readTextFile(requestPath));
} catch (error) {
  fail(`invalid_request:${error instanceof Error ? error.message : error}`);
}
const request = parseRequest(raw);
const { width, height, duration_frames: durationFrames } = request;

const CK = (await loadServerCanvasKit()) as unknown as CanvasKit;
const fonts = CK.TypefaceFontProvider.Make();
for (const font of request.fonts) {
  fonts.registerFont(await readOrFail(font.path, `unreadable_font:${font.family}`), font.family);
}
if (request.emoji_font) {
  fonts.registerFont(await readOrFail(request.emoji_font, "unreadable_font:emoji"), EMOJI_FAMILY);
}
const images = new Map<string, Image>();
for (const asset of request.images) {
  const decoded = decodeRaster(CK, await readOrFail(asset.path, `unreadable_image:${asset.asset_id}`));
  if (!decoded) fail(`image_decode_failed:${asset.asset_id}`);
  images.set(asset.asset_id, decoded);
}

const pixels = CK.Malloc(Uint8Array, width * height * 4);
const surface = CK.MakeRasterDirectSurface(
  {
    width,
    height,
    colorType: CK.ColorType.RGBA_8888,
    alphaType: CK.AlphaType.Premul,
    colorSpace: CK.ColorSpace.SRGB,
  },
  pixels,
  width * 4,
);
if (!surface) fail("canvaskit_surface_failed");
const canvas = surface.getCanvas();
const drawer = createSceneDrawer(CK, request, { fonts, emoji: request.emoji_font !== null, images });

const stillPaths = new Map<number, string[]>();
for (const still of request.stills) stillPaths.set(still.frame, [...(stillPaths.get(still.frame) ?? []), still.path]);
const frames = request.stream
  ? Array.from({ length: durationFrames }, (_, frame) => frame)
  : [...stillPaths.keys()].sort((a, b) => a - b);

const renderStart = performance.now();
let drawMs = 0;
let framesWritten = 0;
for (const frame of frames) {
  const drawStart = performance.now();
  drawer.drawFrame(canvas, frame);
  surface.flush();
  drawMs += performance.now() - drawStart;
  for (const path of stillPaths.get(frame) ?? []) writeStill(CK, surface, path);
  if (request.stream) {
    writeAll(pixels.toTypedArray() as Uint8Array);
    framesWritten++;
  }
}
const renderEnd = performance.now();

const text: SceneTextReceipt[] = drawer.text.map((layout) => {
  drawer.drawFrame(canvas, layout.probe_frame, { onlyGlyphsOf: layout.id });
  surface.flush();
  const ink = inkBox(pixels, width, height);
  let luma: [number, number, number] | null = null;
  if (ink) {
    drawer.drawFrame(canvas, layout.probe_frame, { suppressGlyphsOf: layout.id });
    surface.flush();
    luma = backdropLuma(pixels, width, ink);
  }
  return {
    id: layout.id,
    fitted_size: round(layout.fitted_size, 3),
    lines: layout.lines,
    overflow: layout.overflow,
    unresolved: layout.unresolved,
    box: layout.box.map((value) => round(value, 3)) as Box,
    probe_frame: layout.probe_frame,
    ink,
    backdrop_luma: luma,
  };
});
const probeEnd = performance.now();

const receipt: SceneRenderReceipt = {
  version: 1,
  frames_written: framesWritten,
  init_ms: round(renderStart - started, 1),
  render_ms: round(renderEnd - renderStart, 1),
  probe_ms: round(probeEnd - renderEnd, 1),
  text,
};
Deno.writeTextFileSync(request.receipt_path, JSON.stringify(receipt));
console.error(JSON.stringify({
  frames_drawn: frames.length,
  draw_ms_per_frame: frames.length ? round(drawMs / frames.length, 2) : 0,
  write_ms_per_frame: frames.length ? round((renderEnd - renderStart - drawMs) / frames.length, 2) : 0,
}));

drawer.delete();
surface.delete();
CK.Free(pixels);
for (const image of images.values()) image.delete();
fonts.delete();
