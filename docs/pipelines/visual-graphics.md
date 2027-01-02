# Animations, texts and stickers over a Montage (KRI-1830)

Emir, 1 January 2027: "our main usage isn't going to be with these random style changes but more to add
animations, texts, stickers etc". Talking and Voiceover already play see-through scenes as cards. In a
Montage a scene could only be a clip of its own. This puts one over her shots, asked for in chat.

State: built (server and iPhone); six drawings by the real designer on 2 January 2027: two good, four weak, which led to
G14 and G15. The new rules are not tried with the real designer yet.

## How it works

- **Asked in chat.** `request_visual` gets a third kind, `add_graphic {slot_index, at_s?, length_s?, request,
  prompt}`. The model picks it for something added on top; `change_clip` stays for changed footage. A plain
  title or caption stays the free, editable `add_text`.
- **Made by Kria's scene designer**, not by fal: `SceneSetBackend.preview_scene` designs on a transparent
  background and renders the two-track `.scene-alpha.mp4`. A sticker is the designer's own drawing, or a
  generated cut-out (`scene-pictures.md`).
- **Made at once.** There is no price per second, so there is no card to approve first. The card shows the
  work, then Undo. Nothing limits how many she makes: a message holds 48 changes and a video 200
  pictures of every kind, which are technical ceilings. `GENERATED_SCENES_DAILY_LIMIT` is not set (an emergency stop).
- **Placed in the Visuals lane** (`visual_blocks`), full frame, row `graphic-<ask id>`. Not `visual-<ask id>`:
  that is the AI version of a clip, which the app hides inside the clip. A graphic has its own bar, and she
  moves, trims and deletes it like any picture.

## What can go wrong (written before the code)

| # | Failure | Required outcome | Test |
| --- | --- | --- | --- |
| G1 | The graphic hides her footage, because a lane drops its transparency | The placement in the recipe has `scene_alpha`, and preview and export both use the mask | `test_g1_*`, `testG1*` |
| G2 | An app that cannot show the mask in this lane previews black | Offered and opened only for an app that names `visualGraphics`; older ones are asked to update | `test_g2_*` |
| G3 | It takes the place of an AI version, or a later AI change of that clip is refused because of it | They live together. The graphic is drawn on top | `test_g3_*` |
| G4 | It comes at another moment than she named | At her second, else at the start of the clip she named, and never past the end of the video | `test_g4_*` |
| G5 | A message that comes twice, or opening the card again, makes it twice | One render for one ask and try | `test_g5_*` |
| G6 | She takes it out and the next read puts it back | Placed by itself once only | `test_g6_*` |
| G7 | It writes her instruction on the screen | Only words she asked for. A scene that falls back to her words fails instead (`scene_host.speaks`) | `test_g7_*` |
| G8 | Words or stickers cover a face | The designer knows where faces are in those seconds | `test_g8_*` |
| G9 | The edit is moved or trimmed while it is made | It is placed by its clip; a clip that is gone makes it `ask_clip_gone`, and it stays in her Visuals | `test_g9_*` |
| G10 | It is folded into the clip as its AI version, or "Use original" removes it | It has its own bar | `testG10*` |
| G11 | The render fails, or her limit for today is reached | The card says which, and another tap tries again | `test_g11_*` |
| G12 | The switch is off | The chat model is told nothing new, and its prompt is byte-identical | `test_g12_*` |
| G13 | The same message reaches two workers at once, and both pay for a design before either asks for a render | One worker claims the design first (`_claim`), under the thread's lock. The other leaves. A claim ends with its design, or after the longest time a worker may run | `test_g13_*` |
| G14 | The graphic darkens or covers the whole shot, though she asked only for words | It is refused and drawn again, unless her words ask for it | `test_g14_*` |
| G15 | She asks for handwriting or a light title and gets a heavy face, or letters traced with lines; drawings look like a full-screen scene | Graphics have their own rules (`prompts/scene_graphic.txt`) and faces (`GRAPHIC_FONTS`) | `test_g15_*`; the drawings themselves only with the real designer |
| G16 | Warm white words over sand or snow cannot be read, and no check sees it because the drawing is see-through | The designer is told how bright each part of her footage is in those seconds, and picks light or dark ink by it | `test_g16_*`; that it follows the rule only with the real designer |
| G17 | She is stopped at a third, a twentieth or a daily one | No limit: what Kria made counts neither as a picture of hers nor as a place in her Visuals | `test_g17_*`, `testN9*` |
| G20 | A video with more than 100 files cannot be saved, or her Visuals are full at 100 | The recipe takes 500 sources, as its manifest and the phone always did; Visuals take 1,000 files | `test_g20_*` |
| G21 | A drawing for a horizontal video comes out upright, is cut off, or its words are judged by the upright frame and refused | The drawing has the shape of the video: the designer is told a 1920x1080 canvas, the checks, the render and the measured frames use it, and the model cannot change it. Upright drawings are stored as before | `test_g21_*`; the real renderer only in `verify_scenes` |
| G18 | She asks for something that must look real and gets a flat drawing, or a drawing fails twice and she is left with "try again" | The chat sends it to `change_clip`; a drawing that came out wrong twice becomes an offered AI change on the same card. Nothing is paid before her tap. Words are never given to the picture model, and when the service was away the same drawing is tried again | `test_g18_*`, `test_g11_*`; the choice itself only with the real chat model |
| G19 | A detailed request is lost because its instruction is long | 1,200 characters, as for a picture change | `test_g19_*` |
