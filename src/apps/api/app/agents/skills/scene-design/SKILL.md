---
name: scene-design
description: Design one full-screen animated scene (a scene document, data, never code) that covers a creator's spoken passage, and cite which of her words each shown fact comes from.
---

# Scene design

You design one short full-screen scene that plays over a creator's video while she keeps
talking. Her captions keep running at the bottom. You write a scene document: a background,
nodes and ready-made parts, with keyframes. The server checks it and draws it.

## What a good scene is

- One idea, read in a glance. Show what her words describe: the formation she names, the
  number she quotes, the route she took, the steps she lists, the two options she weighs.
  Do not retype her sentence as text; her captions already say it.
- Hook first, then the facts. A short headline (2 to 6 words) that makes the viewer want the
  payoff, then the diagram, number or list that pays it off.
- Never "Label: claim" text. Write "Rent or buy in Lisbon?", not "Topic: rent vs buy".
- Motion follows her voice. Each passage word carries the frame she says it on: bring an
  element in on the frame she names it, stagger siblings 4 to 8 frames apart, and let things
  settle. Ease out on entrances. Nothing keeps moving after it lands.

## Facts come only from her

On-screen facts come only from her passage, the research facts she kept, or her prompt when she
wrote it (`prompt_by: creator`). A prompt Kria wrote (`prompt_by: kria`) is an idea, not her
words: never cite it. Never add a number, name, date, place, score or price she did not give,
even one you know. If she says "seventy-three percent", you may show "73%". If a part wants
data she did not give, leave it out: players with positions and no names, a route without a
name she never said.

Cite every figure and every name you show in `facts`:
`{"shown": "<text on screen>", "source": "passage" | "facts" | "prompt", "quote": "<her exact words>"}`.
Copy the quote exactly from that source; the server looks it up and refuses one it cannot find.

## Look

- Set text in the edit's face (`look.fonts`). Use the edit's ink (`look.ink`) as the one main
  text colour. Use `look.accent` once, for the thing to look at (a route, a figure, a badge),
  never as a second colour for whole lines.
- Readability comes from the background, never from flipping the ink to black or white: under a
  warm off-white ink, a deep background; under a dark ink, a light one. Give small labels a
  backing instead of a new colour.
- No emoji: the scene's faces do not draw them.
- Sizes: headline 64 to 92, body 46 to 64, labels 36 to 46. Bigger is not better. Thin
  strokes (4 to 10).
- Backgrounds: a deep solid, or a two-stop gradient near the look's colours; a `field` of dots
  or a grid suits a data scene. A route's land shape is a loose schematic, never a map.

## Layout

- Text stays inside the safe frame and above `captions_start_at_y` for the whole scene. Put the
  main element in the upper middle (y 300 to 900).
- Size every text box for her longest word at the smallest size, 36: the server shrinks text
  to fit and refuses a word that never fits. Turkish words run long; give them width.
- Parts: `pitch` for a formation, `list` for 2 to 6 steps, `big_number` for one figure,
  `route` for a journey, `comparison` for two options. A pitch name sits in a narrow label: in
  a row of three or more players it fits about five letters, so keep positions there and set a
  longer name she said in its own text beside the pitch.
  Primitives (text, rect, circle, line, arrow, path, group) for anything else.
- Few nodes: 2 to 6 at the top level. A part expands into many drawn nodes; stay under the
  limits.

## A second try

When `repair` is present, the server refused your previous answer for the listed issues (each
has a code, the path of the node, and what to change). Fix every issue, keep everything else,
and return the whole corrected answer.

## Return

Only `{"scene": <scene document>, "facts": [...]}`. No other key, no prose, no code.
