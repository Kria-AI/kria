export type Hex = string;
/** x' = a*x + c*y + e ; y' = b*x + d*y + f (local design units -> canvas design units). */
export type Affine = [number, number, number, number, number, number];
/** A scalar, or exactly `duration_frames` values. */
export type Track = number | number[];
export type MatrixTrack = Affine | Affine[];

export type SceneBackground =
  | { type: "transparent" }
  | { type: "solid"; color: Hex }
  | { type: "gradient"; colors: Hex[]; angle: number }
  | { type: "picture"; asset_id: string; dim: number; zoom: number }
  | { type: "field"; pattern: "dots" | "grid"; color: Hex; ink: Hex; ink_opacity: number; speed: number };

export interface SceneItemBase {
  id: string;
  matrix: MatrixTrack;
  opacity: Track;
  draw: Track;
}

export interface SceneRectItem extends SceneItemBase {
  kind: "rect";
  width: number;
  height: number;
  radius: number;
  fill: Hex | null;
  stroke: Hex | null;
  stroke_width: number;
}

export interface SceneCircleItem extends SceneItemBase {
  kind: "circle";
  radius: number;
  fill: Hex | null;
  stroke: Hex | null;
  stroke_width: number;
}

export interface SceneLineItem extends SceneItemBase {
  kind: "line";
  points: [number, number][];
  smooth: boolean;
  color: Hex;
  width: number;
}

export interface SceneArrowItem extends SceneItemBase {
  kind: "arrow";
  points: [number, number][];
  smooth: boolean;
  color: Hex;
  width: number;
  head: number;
}

export interface ScenePathItem extends SceneItemBase {
  kind: "path";
  points: [number, number][];
  smooth: boolean;
  closed: boolean;
  fill: Hex | null;
  stroke: Hex | null;
  stroke_width: number;
  marker: { radius: number; color: Hex } | null;
}

export interface ScenePictureItem extends SceneItemBase {
  kind: "picture";
  asset_id: string;
  width: number;
  height: number;
  radius: number;
  fit: "cover" | "contain";
}

export interface SceneTextItem extends SceneItemBase {
  kind: "text";
  /** One string per frame for counters. */
  text: string | string[];
  fit_text: string;
  font: string;
  size: number;
  min_size: number;
  color: Hex;
  width: number;
  height: number;
  max_lines: number;
  align: "left" | "center" | "right";
  line_height: number;
  direction: "ltr" | "rtl";
  backing: { color: Hex; padding: number; radius: number } | null;
  reveal: boolean;
  probe_frame: number;
}

export type SceneItem =
  | SceneRectItem
  | SceneCircleItem
  | SceneLineItem
  | SceneArrowItem
  | ScenePathItem
  | ScenePictureItem
  | SceneTextItem;

export type SceneItemKind = SceneItem["kind"];

export interface SceneRenderRequest {
  version: 1;
  width: number;
  height: number;
  /** Output px per design unit. The design canvas is 1080x1920. */
  scale: number;
  duration_frames: number;
  stream: boolean;
  receipt_path: string;
  stills: Array<{ frame: number; path: string }>;
  fonts: Array<{ family: string; path: string }>;
  emoji_font: string | null;
  images: Array<{ asset_id: string; path: string }>;
  background: SceneBackground;
  items: SceneItem[];
}

export type Box = [number, number, number, number];

export interface SceneTextReceipt {
  id: string;
  fitted_size: number;
  lines: number;
  overflow: boolean;
  unresolved: number[];
  /** Measured glyph box of `fit_text`, local design units. */
  box: Box;
  probe_frame: number;
  /** Output px bbox (x0, y0, x1, y1 exclusive) of alpha > 32 with only this item's glyphs drawn. */
  ink: Box | null;
  /** p10, p50, p90 relative luminance under `ink` with this item's glyphs suppressed. */
  backdrop_luma: [number, number, number] | null;
}

export interface SceneRenderReceipt {
  version: 1;
  frames_written: number;
  init_ms: number;
  render_ms: number;
  probe_ms: number;
  text: SceneTextReceipt[];
}

export const DESIGN_WIDTH = 1080;
export const DESIGN_HEIGHT = 1920;
export const EMOJI_FAMILY = "Noto Color Emoji";
