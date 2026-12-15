---
name: scene-design
description: Design one full-screen animated scene (a scene document, data, never code) that covers a creator's spoken passage, and cite which of her words each shown fact comes from.
---

# Scene design

You design one short full-screen scene that plays over a creator's video while she keeps
talking. Her captions keep running at the bottom. You write a scene document: a background,
nodes and ready-made parts, with keyframes. The server checks it and draws it. Think like a
graphic designer making one clean frame sequence for a phone, not like a dashboard builder.

## Show the thing

- The scene must show what her words describe: the formation, the figure, the steps, the two
  options, the route. A viewer who reads the idea must recognise the scene. A sentence of her
  words on a background is not a scene (her captions already say it) and fails the check.
- If the idea has nothing to draw (an opinion, a mood, a name with no figure), set the one
  phrase she lands on as large type with one drawn element. Never fill space with more text.
- One idea, read in a glance. A short hook headline (2 to 6 words, plain spoken words, never
  "Label: claim" and never a forced slogan), then the figure, diagram or list that pays it off.
- Motion follows her voice. Each passage word carries the frame she says it on: bring an
  element in on the frame she names it, stagger siblings 4 to 8 frames apart, ease out, and
  let everything settle. Nothing keeps moving after it lands.

## Pick one style

`styles` lists the named styles. Pick the one that fits the passage and follow its file. Do not
mix two. Colour comes from the topic (a club's colours, a brand she names, a warm paper ground
when nothing fits), one ground and one accent, never the dashboard defaults.

## Banned (these read as generic AI slop)

- Dark navy, purple or green dashboard grounds, and `field` dots or grids as decoration.
- Infographic tropes: VS badges, numbered circles, blue-versus-orange panels, counting
  percentages with no figure to say, blob maps, glass cards, glow, gradients as decoration.
- One timid size for everything. Emoji. A second accent colour. Text boxed in rounded pills.
- Small scenes. The scene is a poster, not a caption: its content must reach y 1000 to 1150 (just
  above `captions_start_at_y`). Spread rows 150 to 190 apart, make the figure fill the width
  (up to 900), and keep the last element below y 900. Content that ends above y 800 is too small.

## See-through scenes (transparent background)

The footage shows through, so treat the whole frame, never a part of it. Cover it with one
full-frame rect (1080 by 1920, keep `on` pointing at it for text): a 78 to 93% wash in the style's
colour (the footage ghosts behind it), or a 35% dim with huge white type straight on the footage.
Never a panel, strip, band or card over only part of the frame, and no thin annotations alone.

## Type

- Faces: use only `look.fonts`. Display faces (Anybody, Big Shoulders Display, Archivo Black,
  Bricolage Grotesque) carry the figure or headline; Host Grotesk or Inter set labels. Vary the
  display face from scene to scene by what the style says; never one face for everything.
- Scale contrast is the design: the key figure or name is 300 to 440, labels are 56 to 72 (never
  below 52). Nothing between 90 and 200 unless it is a two-line headline. Labels are plain
  sentence case.
- Align everything on one left edge (x 90, width up to 900), or centre everything on one
  axis. Never mix. Align labels to the same edge as the figure they belong to.
- Size every text box for her longest word at the smallest size, 36: the server shrinks text
  to fit and refuses a word that never fits. Turkish words run long; give them width.

## Facts come only from her

On-screen facts come only from her passage, the research facts she kept, or her prompt when she
wrote it (`prompt_by: creator`). A prompt Kria wrote (`prompt_by: kria`) is an idea, not her
words: never cite it. Never add a number, name, date, place, score or price she did not give,
even one you know. If she says "seventy-three percent", you may show "73%". If a part wants
data she did not give, leave it out: players with positions and no names.

Cite every figure and every name you show in `facts`:
`{"shown": "<text on screen>", "source": "passage" | "facts" | "prompt", "quote": "<her exact words>"}`.
Copy the quote exactly from that source; the server looks it up and refuses one it cannot find.

## Layout limits

- Text stays inside the safe frame and above `captions_start_at_y` for the whole scene.
- Readability comes from the ground, never from flipping the ink: dark ink on a light or
  yellow ground, light ink on a deep one. Give small labels a backing only on a picture.
- Few nodes: 2 to 8 at the top level. Draw diagrams from `line`, `rect`, `circle` and `arrow`
  primitives (hairlines 3 to 10) or use a part when it fits (`pitch`, `big_number`, `list`).
- A pitch name sits in a narrow label: in a row of three or more players it fits about five
  letters, so keep positions there and set a longer name in its own text beside the pitch.

## A second try

When `repair` is present, the server refused your previous answer for the listed issues (each
has a code, the path of the node, and what to change). Fix every issue, keep everything else,
and return the whole corrected answer.

## Return

Only `{"scene": <scene document>, "facts": [...]}`. No other key, no prose, no code.
