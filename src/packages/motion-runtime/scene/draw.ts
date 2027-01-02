import type {
  Canvas,
  CanvasKit,
  Color,
  ContourMeasure,
  Image,
  Paint,
  Paragraph,
  Path,
  Rect,
  TypefaceFontProvider,
} from "npm:canvaskit-wasm@0.40.0";
import {
  type Affine,
  type Box,
  EMOJI_FAMILY,
  type Hex,
  type MatrixTrack,
  type SceneBackground,
  type SceneItem,
  type SceneRenderRequest,
  type SceneTextItem,
  type Track,
} from "./types.ts";

export interface SceneResources {
  fonts: TypefaceFontProvider;
  emoji: boolean;
  images: ReadonlyMap<string, Image>;
}

export interface DrawOptions {
  /** Draw only this text item's glyphs on a transparent canvas: opacity 1, no backing, no reveal clip. */
  onlyGlyphsOf?: string;
  /** Draw the full composite without this text item's glyphs; its backing stays. */
  suppressGlyphsOf?: string;
}

export interface TextLayout {
  id: string;
  fitted_size: number;
  lines: number;
  overflow: boolean;
  unresolved: number[];
  box: Box;
  probe_frame: number;
}

export interface SceneDrawer {
  readonly text: readonly TextLayout[];
  drawFrame(canvas: Canvas, frame: number, options?: DrawOptions): void;
  delete(): void;
}

type GlyphMode = "all" | "only" | "none";

interface Painter {
  paint(canvas: Canvas, frame: number, opacity: number, draw: number, glyphs: GlyphMode): void;
}

interface Disposable {
  delete(): void;
}

const REVEAL_FAR = 1e5;
const KAPPA_CONIC = Math.SQRT1_2;

export function trackAt(track: Track, frame: number): number {
  return typeof track === "number" ? track : track[frame];
}

export function isAffineList(track: MatrixTrack): track is Affine[] {
  return Array.isArray(track[0]);
}

function toCanvasMatrix([a, b, c, d, e, f]: Affine): number[] {
  return [a, c, e, b, d, f, 0, 0, 1];
}

function matrixLookup(track: MatrixTrack): (frame: number) => number[] {
  if (isAffineList(track)) {
    const matrices = track.map(toCanvasMatrix);
    return (frame) => matrices[frame];
  }
  const matrix = toCanvasMatrix(track);
  return () => matrix;
}

export function createSceneDrawer(
  CK: CanvasKit,
  request: SceneRenderRequest,
  resources: SceneResources,
): SceneDrawer {
  const owned: Disposable[] = [];
  const own = <T extends Disposable>(value: T): T => {
    owned.push(value);
    return value;
  };

  const color = (hex: Hex, alpha = 1): Color =>
    CK.Color(
      parseInt(hex.slice(1, 3), 16),
      parseInt(hex.slice(3, 5), 16),
      parseInt(hex.slice(5, 7), 16),
      alpha,
    );

  const fillPaint = (hex: Hex, alpha = 1): Paint => {
    const paint = own(new CK.Paint());
    paint.setAntiAlias(true);
    paint.setStyle(CK.PaintStyle.Fill);
    paint.setColor(color(hex, alpha));
    return paint;
  };

  const strokePaint = (hex: Hex, width: number): Paint => {
    const paint = own(new CK.Paint());
    paint.setAntiAlias(true);
    paint.setStyle(CK.PaintStyle.Stroke);
    paint.setStrokeWidth(width);
    paint.setStrokeCap(CK.StrokeCap.Round);
    paint.setStrokeJoin(CK.StrokeJoin.Round);
    paint.setColor(color(hex));
    return paint;
  };

  const image = (assetId: string): Image => {
    const found = resources.images.get(assetId);
    if (!found) throw new Error(`unknown_asset:${assetId}`);
    return found;
  };

  const drawImage = (canvas: Canvas, img: Image, src: Rect, dst: Rect, paint: Paint) =>
    canvas.drawImageRectOptions(img, src, dst, CK.FilterMode.Linear, CK.MipmapMode.Linear, paint);

  // A stroke's trimmed segment is cached by its end distance, so held `draw`
  // values and scalar tracks build their segment once.
  class Stroke {
    readonly measure: ContourMeasure | null;
    readonly length: number;
    private cachedEnd = Number.NaN;
    private cached: Path | null = null;

    constructor(readonly full: Path) {
      own(full);
      const iter = new CK.ContourMeasureIter(full, false, 1);
      this.measure = iter.next();
      iter.delete();
      if (this.measure) own(this.measure);
      this.length = this.measure ? this.measure.length() : 0;
      own(this);
    }

    upTo(end: number): Path | null {
      if (!this.measure || end <= 0) return null;
      if (end !== this.cachedEnd) {
        this.cached?.delete();
        this.cached = this.measure.getSegment(0, end, true);
        this.cachedEnd = end;
      }
      return this.cached;
    }

    trimmed(draw: number): Path | null {
      return draw >= 1 ? this.full : this.upTo(this.length * draw);
    }

    delete() {
      this.cached?.delete();
      this.cached = null;
    }
  }

  const posTan = new Float32Array(4);
  const endOf = (stroke: Stroke, draw: number): Float32Array | null => {
    if (!stroke.measure || draw <= 0) return null;
    return stroke.measure.getPosTan(stroke.length * Math.min(1, draw), posTan);
  };

  const pointsPath = (points: [number, number][], smooth: boolean, closed: boolean): Path => {
    const path = new CK.Path();
    const n = points.length;
    if (n === 0) return path;
    path.moveTo(points[0][0], points[0][1]);
    const segments = closed && smooth ? n : n - 1;
    for (let i = 0; i < segments; i++) {
      const p1 = points[i];
      const p2 = points[(i + 1) % n];
      if (!smooth) {
        path.lineTo(p2[0], p2[1]);
        continue;
      }
      const p0 = closed ? points[(i - 1 + n) % n] : points[Math.max(0, i - 1)];
      const p3 = closed ? points[(i + 2) % n] : points[Math.min(n - 1, i + 2)];
      path.cubicTo(
        p1[0] + (p2[0] - p0[0]) / 6,
        p1[1] + (p2[1] - p0[1]) / 6,
        p2[0] - (p3[0] - p1[0]) / 6,
        p2[1] - (p3[1] - p1[1]) / 6,
        p2[0],
        p2[1],
      );
    }
    if (closed) path.close();
    return path;
  };

  // Outline starts at the top-left corner and runs clockwise, so a draw-on
  // traces the top edge first.
  const rectOutline = (w: number, h: number, r: number): Path => {
    const x0 = -w / 2, y0 = -h / 2, x1 = w / 2, y1 = h / 2;
    const path = new CK.Path();
    path.moveTo(x0 + r, y0);
    path.lineTo(x1 - r, y0);
    if (r > 0) path.conicTo(x1, y0, x1, y0 + r, KAPPA_CONIC);
    path.lineTo(x1, y1 - r);
    if (r > 0) path.conicTo(x1, y1, x1 - r, y1, KAPPA_CONIC);
    path.lineTo(x0 + r, y1);
    if (r > 0) path.conicTo(x0, y1, x0, y1 - r, KAPPA_CONIC);
    path.lineTo(x0, y0 + r);
    if (r > 0) path.conicTo(x0, y0, x0 + r, y0, KAPPA_CONIC);
    path.close();
    return path;
  };

  const rectPainter = (item: Extract<SceneItem, { kind: "rect" }>): Painter => {
    const radius = Math.max(0, Math.min(item.radius, item.width / 2, item.height / 2));
    const shape = CK.RRectXY(CK.XYWHRect(-item.width / 2, -item.height / 2, item.width, item.height), radius, radius);
    const fill = item.fill ? fillPaint(item.fill) : null;
    const stroke = item.stroke && item.stroke_width > 0 ? strokePaint(item.stroke, item.stroke_width) : null;
    const outline = stroke ? new Stroke(rectOutline(item.width, item.height, radius)) : null;
    return {
      paint(canvas, _frame, opacity, draw) {
        if (fill) {
          fill.setAlphaf(opacity);
          canvas.drawRRect(shape, fill);
        }
        const path = outline?.trimmed(draw);
        if (stroke && path) {
          stroke.setAlphaf(opacity);
          canvas.drawPath(path, stroke);
        }
      },
    };
  };

  const circlePainter = (item: Extract<SceneItem, { kind: "circle" }>): Painter => {
    const r = item.radius;
    const fill = item.fill ? fillPaint(item.fill) : null;
    const stroke = item.stroke && item.stroke_width > 0 ? strokePaint(item.stroke, item.stroke_width) : null;
    // Start index 0 is the top of the oval; not counter-clockwise means clockwise on screen.
    const outline = stroke ? new Stroke(new CK.Path().addOval(CK.LTRBRect(-r, -r, r, r), false, 0)) : null;
    return {
      paint(canvas, _frame, opacity, draw) {
        if (fill) {
          fill.setAlphaf(opacity);
          canvas.drawCircle(0, 0, r, fill);
        }
        const path = outline?.trimmed(draw);
        if (stroke && path) {
          stroke.setAlphaf(opacity);
          canvas.drawPath(path, stroke);
        }
      },
    };
  };

  const linePainter = (item: Extract<SceneItem, { kind: "line" }>): Painter => {
    const stroke = strokePaint(item.color, item.width);
    const line = new Stroke(pointsPath(item.points, item.smooth, false));
    return {
      paint(canvas, _frame, opacity, draw) {
        const path = line.trimmed(draw);
        if (!path) return;
        stroke.setAlphaf(opacity);
        canvas.drawPath(path, stroke);
      },
    };
  };

  // The visible arrow spans exactly the trimmed length: the head's tip sits on
  // the trimmed end and the shaft stops at the head's base, so the round cap
  // never pokes past the tip.
  const arrowPainter = (item: Extract<SceneItem, { kind: "arrow" }>): Painter => {
    const stroke = strokePaint(item.color, item.width);
    const headFill = fillPaint(item.color);
    const shaft = new Stroke(pointsPath(item.points, item.smooth, false));
    const head = own(new CK.Path());
    const halfWidth = item.head * 0.6;
    return {
      paint(canvas, _frame, opacity, draw) {
        const end = endOf(shaft, draw);
        if (!end) return;
        stroke.setAlphaf(opacity);
        headFill.setAlphaf(opacity);
        const trimmedLength = shaft.length * Math.min(1, draw);
        const body = shaft.upTo(trimmedLength - item.head);
        if (body) canvas.drawPath(body, stroke);
        const [px, py, tx, ty] = end;
        const bx = px - tx * item.head;
        const by = py - ty * item.head;
        head.rewind();
        head.moveTo(px, py);
        head.lineTo(bx - ty * halfWidth, by + tx * halfWidth);
        head.lineTo(bx + ty * halfWidth, by - tx * halfWidth);
        head.close();
        canvas.drawPath(head, headFill);
      },
    };
  };

  const pathPainter = (item: Extract<SceneItem, { kind: "path" }>): Painter => {
    const contour = new Stroke(pointsPath(item.points, item.smooth, item.closed));
    const fill = item.fill ? fillPaint(item.fill) : null;
    const stroke = item.stroke && item.stroke_width > 0 ? strokePaint(item.stroke, item.stroke_width) : null;
    const marker = item.marker;
    const markerFill = marker ? fillPaint(marker.color) : null;
    return {
      paint(canvas, _frame, opacity, draw) {
        if (fill) {
          fill.setAlphaf(opacity);
          canvas.drawPath(contour.full, fill);
        }
        const path = stroke ? contour.trimmed(draw) : null;
        if (stroke && path) {
          stroke.setAlphaf(opacity);
          canvas.drawPath(path, stroke);
        }
        const end = marker && markerFill ? endOf(contour, draw) : null;
        if (end && marker && markerFill) {
          markerFill.setAlphaf(opacity);
          canvas.drawCircle(end[0], end[1], marker.radius, markerFill);
        }
      },
    };
  };

  const picturePainter = (item: Extract<SceneItem, { kind: "picture" }>): Painter => {
    const img = image(item.asset_id);
    const iw = img.width(), ih = img.height();
    const w = item.width, h = item.height;
    const box = CK.XYWHRect(-w / 2, -h / 2, w, h);
    let src: Rect, dst: Rect;
    if (item.fit === "cover") {
      const s = Math.max(w / iw, h / ih);
      src = CK.XYWHRect((iw - w / s) / 2, (ih - h / s) / 2, w / s, h / s);
      dst = box;
    } else {
      const s = Math.min(w / iw, h / ih);
      src = CK.XYWHRect(0, 0, iw, ih);
      dst = CK.XYWHRect((-iw * s) / 2, (-ih * s) / 2, iw * s, ih * s);
    }
    const radius = Math.max(0, Math.min(item.radius, w / 2, h / 2));
    const rounded = radius > 0 ? CK.RRectXY(box, radius, radius) : null;
    const paint = own(new CK.Paint());
    paint.setAntiAlias(true);
    return {
      paint(canvas, _frame, opacity, draw) {
        if (draw <= 0) return;
        const clipped = rounded !== null || draw < 1;
        if (clipped) canvas.save();
        if (rounded) canvas.clipRRect(rounded, CK.ClipOp.Intersect, true);
        if (draw < 1) canvas.clipRect(CK.LTRBRect(-w / 2, -h / 2, -w / 2 + w * draw, h / 2), CK.ClipOp.Intersect, true);
        paint.setAlphaf(opacity);
        drawImage(canvas, img, src, dst, paint);
        if (clipped) canvas.restore();
      },
    };
  };

  const layerPaint = own(new CK.Paint());
  const textLayouts: TextLayout[] = [];

  interface PlacedParagraph {
    paragraph: Paragraph;
    top: number;
    x0: number;
    x1: number;
  }

  const textPainter = (item: SceneTextItem): Painter => {
    const families = resources.emoji ? [item.font, EMOJI_FAMILY] : [item.font];
    const textColor = color(item.color);
    const align = { left: CK.TextAlign.Left, center: CK.TextAlign.Center, right: CK.TextAlign.Right }[item.align];
    const direction = item.direction === "rtl" ? CK.TextDirection.RTL : CK.TextDirection.LTR;
    const left = -item.width / 2;
    // Tabular digits keep a counter from jittering, but Inter's tabular
    // hyphen opens gaps in static text such as "4-3-3".
    const fontFeatures = Array.isArray(item.text) ? [{ name: "tnum", value: 1 }] : [];

    const build = (text: string, size: number): Paragraph => {
      const style = new CK.ParagraphStyle({
        textStyle: {
          color: textColor,
          fontFamilies: families,
          fontSize: size,
          heightMultiplier: item.line_height,
          fontFeatures,
        },
        textAlign: align,
        textDirection: direction,
        maxLines: item.max_lines,
      });
      const builder = CK.ParagraphBuilder.MakeFromFontProvider(style, resources.fonts);
      builder.addText(text);
      const paragraph = builder.build();
      builder.delete();
      paragraph.layout(item.width);
      return paragraph;
    };

    const place = (paragraph: Paragraph): PlacedParagraph => {
      const height = paragraph.getHeight();
      let minLeft = Infinity, maxRight = -Infinity;
      for (const line of paragraph.getLineMetrics()) {
        minLeft = Math.min(minLeft, line.left);
        maxRight = Math.max(maxRight, line.left + line.width);
      }
      if (!Number.isFinite(minLeft)) minLeft = maxRight = item.width / 2;
      return {
        paragraph,
        top: -item.height / 2 + (item.height - height) / 2,
        x0: left + minLeft,
        x1: left + maxRight,
      };
    };

    // SkParagraph rounds each line height to a whole unit, so a box of
    // max_lines * size * line_height can come up short by up to 0.5 per line
    // (plus float noise when size * line_height lands on exactly .5).
    const heightSlack = 0.5 * Math.max(1, item.max_lines) + 0.01;
    const fits = (paragraph: Paragraph) =>
      !paragraph.didExceedMaxLines() &&
      paragraph.getHeight() <= item.height + heightSlack &&
      paragraph.getMinIntrinsicWidth() <= item.width + 0.5;

    let size = item.size;
    let fitted = build(item.fit_text, size);
    while (!fits(fitted) && size > item.min_size) {
      fitted.delete();
      size = Math.max(item.min_size, size * 0.94);
      fitted = build(item.fit_text, size);
    }
    const measured = place(own(fitted));
    const placed = new Map<string, PlacedParagraph>([[item.fit_text, measured]]);
    const texts = typeof item.text === "string" ? [item.text] : item.text;
    for (const text of texts) {
      if (!placed.has(text)) placed.set(text, place(own(build(text, size))));
    }
    const unresolved = new Set<number>();
    for (const { paragraph } of placed.values()) {
      for (const codepoint of paragraph.unresolvedCodepoints()) unresolved.add(codepoint);
    }
    const box: Box = [measured.x0, measured.top, measured.x1, measured.top + fitted.getHeight()];
    textLayouts.push({
      id: item.id,
      fitted_size: size,
      lines: fitted.getLineMetrics().length,
      overflow: !fits(fitted),
      unresolved: [...unresolved].sort((a, b) => a - b),
      box,
      probe_frame: item.probe_frame,
    });

    const backing = item.backing;
    const pad = backing?.padding ?? 0;
    const backingShape = backing
      ? CK.RRectXY(CK.LTRBRect(box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad), backing.radius, backing.radius)
      : null;
    const backingFill = backing ? fillPaint(backing.color) : null;
    // The layer bound is a clip: leave a font size of slack for glyph ink
    // that escapes the line boxes (accents, emoji, tight line heights).
    const slack = pad + size;
    const layerBounds = CK.LTRBRect(
      Math.min(left, box[0]) - slack,
      Math.min(-item.height / 2, box[1]) - slack,
      Math.max(-left, box[2]) + slack,
      Math.max(item.height / 2, box[3]) + slack,
    );
    const textAt = typeof item.text === "string"
      ? () => placed.get(item.text as string)!
      : (frame: number) => placed.get((item.text as string[])[frame])!;

    const drawGlyphs = (canvas: Canvas, at: PlacedParagraph, draw: number, reveal: boolean) => {
      if (!reveal || draw >= 1) {
        canvas.drawParagraph(at.paragraph, left, at.top);
        return;
      }
      if (draw <= 0) return;
      const span = (at.x1 - at.x0) * draw;
      const clip = item.direction === "rtl"
        ? CK.LTRBRect(at.x1 - span, -REVEAL_FAR, REVEAL_FAR, REVEAL_FAR)
        : CK.LTRBRect(-REVEAL_FAR, -REVEAL_FAR, at.x0 + span, REVEAL_FAR);
      canvas.save();
      canvas.clipRect(clip, CK.ClipOp.Intersect, true);
      canvas.drawParagraph(at.paragraph, left, at.top);
      canvas.restore();
    };

    return {
      paint(canvas, frame, opacity, draw, glyphs) {
        const at = textAt(frame);
        if (glyphs === "only") {
          drawGlyphs(canvas, at, 1, false);
          return;
        }
        const layered = opacity < 0.999;
        if (layered) {
          layerPaint.setAlphaf(opacity);
          canvas.saveLayer(layerPaint, layerBounds);
        }
        if (backingShape && backingFill) canvas.drawRRect(backingShape, backingFill);
        if (glyphs === "all") drawGlyphs(canvas, at, draw, item.reveal);
        if (layered) canvas.restore();
      },
    };
  };

  const painterFor = (item: SceneItem): Painter => {
    switch (item.kind) {
      case "rect":
        return rectPainter(item);
      case "circle":
        return circlePainter(item);
      case "line":
        return linePainter(item);
      case "arrow":
        return arrowPainter(item);
      case "path":
        return pathPainter(item);
      case "picture":
        return picturePainter(item);
      case "text":
        return textPainter(item);
    }
  };

  const background = backgroundPainter(CK, request.background, request.duration_frames, {
    color,
    fillPaint,
    image,
    drawImage,
    own,
  }, request.width / request.scale, request.height / request.scale);
  // Full-canvas shading costs 30-90 ms per 1080x1920 frame in WASM, while a
  // 1:1 image blit costs about 3 ms, so a background that never changes is
  // drawn once at output size. The cached image is opaque, so the blit
  // replaces the clear.
  const blitPaint = own(new CK.Paint());
  blitPaint.setBlendMode(CK.BlendMode.Src);
  let backgroundImage: Image | null = null;
  const paintBackground = (canvas: Canvas, frame: number) => {
    if (!background.isStatic) {
      canvas.clear(CK.BLACK);
      canvas.save();
      canvas.scale(request.scale, request.scale);
      background.paint(canvas, frame);
      canvas.restore();
      return;
    }
    if (!backgroundImage) {
      // CK.MakeSurface is unpremultiplied, which turns every later blit into a
      // per-pixel conversion; a premultiplied twin of the frame surface stays a copy.
      const surface = canvas.makeSurface({
        width: request.width,
        height: request.height,
        colorType: CK.ColorType.RGBA_8888,
        alphaType: CK.AlphaType.Premul,
        colorSpace: CK.ColorSpace.SRGB,
      });
      if (!surface) throw new Error("canvaskit_surface_failed");
      const offscreen = surface.getCanvas();
      offscreen.clear(CK.BLACK);
      offscreen.scale(request.scale, request.scale);
      background.paint(offscreen, 0);
      backgroundImage = own(surface.makeImageSnapshot());
      surface.delete();
    }
    canvas.drawImage(backgroundImage, 0, 0, blitPaint);
  };

  const items = request.items.map((item) => ({
    id: item.id,
    opacity: item.opacity,
    draw: item.draw,
    matrix: matrixLookup(item.matrix),
    painter: painterFor(item),
  }));

  return {
    text: textLayouts,
    drawFrame(canvas, frame, options = {}) {
      const only = options.onlyGlyphsOf;
      if (only === undefined) paintBackground(canvas, frame);
      else canvas.clear(CK.TRANSPARENT);
      canvas.save();
      canvas.scale(request.scale, request.scale);
      for (const item of items) {
        let glyphs: GlyphMode = "all";
        if (only !== undefined) {
          if (item.id !== only) continue;
          glyphs = "only";
        } else if (item.id === options.suppressGlyphsOf) {
          glyphs = "none";
        }
        const opacity = glyphs === "only" ? 1 : trackAt(item.opacity, frame);
        if (opacity < 0.002) continue;
        canvas.save();
        canvas.concat(item.matrix(frame));
        item.painter.paint(canvas, frame, opacity, trackAt(item.draw, frame), glyphs);
        canvas.restore();
      }
      canvas.restore();
    },
    delete() {
      for (const value of owned.splice(0).reverse()) value.delete();
    },
  };
}

interface BackgroundTools {
  color(hex: Hex, alpha?: number): Color;
  fillPaint(hex: Hex, alpha?: number): Paint;
  image(assetId: string): Image;
  drawImage(canvas: Canvas, img: Image, src: Rect, dst: Rect, paint: Paint): void;
  own<T extends Disposable>(value: T): T;
}

function positiveModulo(value: number, period: number): number {
  return ((value % period) + period) % period;
}

interface BackgroundPainter {
  isStatic: boolean;
  paint(canvas: Canvas, frame: number): void;
}

function backgroundPainter(
  CK: CanvasKit,
  background: SceneBackground,
  durationFrames: number,
  tools: BackgroundTools,
  W: number,
  H: number,
): BackgroundPainter {
  const full = CK.XYWHRect(0, 0, W, H);
  switch (background.type) {
    case "transparent":
      return { isStatic: false, paint: (canvas) => canvas.clear(CK.TRANSPARENT) };
    case "solid": {
      const paint = tools.fillPaint(background.color);
      return { isStatic: true, paint: (canvas) => canvas.drawRect(full, paint) };
    }
    case "gradient": {
      const theta = (background.angle * Math.PI) / 180;
      const dx = Math.cos(theta), dy = Math.sin(theta);
      const half = (Math.abs(W * dx) + Math.abs(H * dy)) / 2;
      const colors = background.colors.length === 1
        ? [background.colors[0], background.colors[0]]
        : background.colors;
      const shader = tools.own(CK.Shader.MakeLinearGradient(
        [W / 2 - dx * half, H / 2 - dy * half],
        [W / 2 + dx * half, H / 2 + dy * half],
        colors.map((hex) => tools.color(hex)),
        null,
        CK.TileMode.Clamp,
      ));
      const paint = tools.own(new CK.Paint());
      paint.setShader(shader);
      paint.setDither(true);
      return { isStatic: true, paint: (canvas) => canvas.drawRect(full, paint) };
    }
    case "picture": {
      const img = tools.image(background.asset_id);
      const iw = img.width(), ih = img.height();
      const cover = Math.max(W / iw, H / ih);
      const src = CK.XYWHRect(0, 0, iw, ih);
      const paint = tools.own(new CK.Paint());
      paint.setAntiAlias(true);
      const dim = background.dim > 0 ? tools.fillPaint("#000000", Math.min(1, background.dim)) : null;
      const progress = (frame: number) => durationFrames > 1 ? frame / (durationFrames - 1) : 0;
      return {
        isStatic: background.zoom === 0,
        paint(canvas, frame) {
          const s = cover * (1 + background.zoom * progress(frame));
          const dw = iw * s, dh = ih * s;
          tools.drawImage(canvas, img, src, CK.XYWHRect((W - dw) / 2, (H - dh) / 2, dw, dh), paint);
          if (dim) canvas.drawRect(full, dim);
        },
      };
    }
    case "field": {
      const base = tools.fillPaint(background.color);
      const ink = tools.fillPaint(background.ink, Math.max(0, Math.min(1, background.ink_opacity)));
      const pattern = tools.own(new CK.Path());
      const period = background.pattern === "dots" ? 54 : 108;
      if (background.pattern === "dots") {
        for (let x = -period; x <= W + period; x += period) {
          for (let y = -period; y <= H + period; y += period) pattern.addCircle(x, y, 4);
        }
      } else {
        for (let x = 0; x <= W; x += period) pattern.addRect(CK.LTRBRect(x - 1, -period - 1, x + 1, H + period + 1));
        for (let y = -period; y <= H + period; y += period) pattern.addRect(CK.LTRBRect(-1, y - 1, W + 1, y + 1));
      }
      const dots = background.pattern === "dots";
      return {
        isStatic: background.speed === 0,
        paint(canvas, frame) {
          canvas.drawRect(full, base);
          const offset = positiveModulo(frame * background.speed, period);
          canvas.save();
          canvas.translate(dots ? offset : 0, offset);
          canvas.drawPath(pattern, ink);
          canvas.restore();
        },
      };
    }
  }
}
