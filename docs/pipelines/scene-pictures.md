# Pictures inside scenes (KRI-1714, Generated scenes step 8)

A generated scene can draw generated pictures: a photo-like background, or cut-out illustrations
that animate in. Pictures are paid, so they are made only after the creator picked the scene and
agreed to pictures on the scene card. A picture that cannot be made leaves the scene, and the
scene is still made.

Code: `app/services/scene_pictures.py` (its docstring is the failure list P1 to P11, R1 to R3,
V1), the designer's picture rules in `app/pipeline/scene_design_rules.py` (`picture_issues`) and
`app/agents/scene_designer.py` (`picture_offer`, `drop_pictures`), the make in
`app/services/scene_set_backend.py` (`_design`), the render task
`app/tasks/scene_render.py`.

## Switches

| Setting | Default | Meaning |
| --- | --- | --- |
| `GENERATED_SCENE_PICTURES_ENABLED` | `false` | Kill switch. Off: new scene sets offer no pictures (`max_pictures: 0`) and a make designs without them. |

Pictures also need every generated-image gate (`generated_media_enabled("image")`:
`AI_COST_CONTROL_ENABLED`, `GENERATED_MEDIA_LIVE_APPROVED`, the billing organization, the OpenAI
key, `GENERATED_MEDIA_MAX_REQUEST_USD` of at least 2, a positive OpenAI monthly budget,
`GENERATED_IMAGES_ENABLED` and a positive `AI_OPENAI_IMAGE_BUDGET_USD`) and the scene gate
(`GENERATED_SCENES_ENABLED`, `GENERATED_SCENES_USER_IDS`, the full-screen video card). Apply: fly
secret on api and worker, then restart both.

## Spend

- **Budget.** Pictures reuse the `image` capability: `AI_OPENAI_IMAGE_BUDGET_USD`, under the
  ledger feature `generated_scene_picture` (`ai_cost_control._GENERATED_CAPABILITIES`), so the
  ledger can tell scene pictures from Visuals-panel images while both share one budget. Each
  picture reserves the image estimate ($2) and settles at the metered cost.
- **Daily limit.** No separate one: a creator starts at most `GENERATED_SCENES_DAILY_LIMIT`
  scenes a day and each draws at most two pictures (`MAX_SCENE_PICTURES`).
- **Nothing before the pick.** Opening a set makes no picture. Only the make route runs, and only
  for a picked row (its 409 is the guard). The pick must carry `pictures: true`.
- **Never twice.** A picture's operation is keyed on the item, its role (background or cut-out)
  and its prompt, never on the scene attempt (`scene_pictures.event_id`). A retry, Try again or
  Edit prompt whose design asks for the same picture finds the made one. A failure that released
  its reservation before the provider was paid (`budget_unavailable`, `provider_rate_limited`)
  moves the next make to the next key, at most three. An unknown outcome may have been paid and is
  never made again. A refused prompt is not asked again under the same key.
- **Side by side.** A scene's pictures are made at the same time, so she waits for one picture,
  not two. The cost: both hold a $2 reservation at once, so with between about $2 and $4 of image
  budget left the second is stopped (`picture_budget`) although it would have fit after the first
  settled at cents. A later make walks past that released failure and makes it.
- **Lease.** `MAKE_LEASE` is 480 s: two designer turns at 120 s, then the pictures at the image
  transport's 90 s (sequential pictures would also fit), so a relaunch during a make waits instead
  of paying for a second design.

## The server contract for the iPhone card

The iPhone card reads and sends these since KRI-1738 (`docs/pipelines/scene-sets.md`, "Pictures on the iPhone").

`scene_set` event (every route's answer):

| Field | Meaning |
| --- | --- |
| `max_pictures` | Each scene she picks may make up to this many generated pictures. `0`: none are offered, show nothing. |
| `picture_price_usd` | What one picture costs her (the generated overlay card's ceiling, $0.04). |
| `pictures_agreed` | Her pick agreed to them. |
| `scenes[].pictures_made` | Generated pictures the scene draws, as it was first made (a KRI-1713 change reuses or makes pictures but does not update these two fields). |
| `scenes[].pictures_note` | Why a picture the design asked for is missing, on a `ready` or `failed` row: `picture_refused` (the image provider refused it), `picture_budget` (the image budget stopped it), `picture_failed` (the provider failed or its outcome is unknown), `pictures_off` (pictures were turned off after the pick). `null`: none missing. |

The notice is per set and says "may": the designer decides which pictures a scene needs only when
it is made, and designing is paid, so nothing can know before the pick which scenes will use one.

Pick (`POST .../scene-sets/{set_id}/pick`): `pictures: true` is her yes to `max_pictures`. Send it
only from a card that showed the notice before the confirm, for example "Kria may make up to 2
pictures for each scene, about $0.04 each." A build that does not send it gets no pictures, so an
older build can never spend on pictures. The yes covers what the card showed: a set that offered
none stays none. It covers the changes of that scene too (Try again, Edit prompt).

## Facts on screen

A picture shows only what her words describe. The designer cites the words of hers it depicts
(`pictures[].quote` from `passage`, `facts`, or `prompt` when the prompt is hers), checked as a
fact's quote is. The image prompt the server sends starts with its own rules: no people or faces,
no logos or brand marks, no words, letters or numbers. A cut-out is asked with a transparent
background. The provider's own safety refusal stays the guard after that (`provider_rejected`,
the row's `picture_refused`). Not caught: a prompt that adds a detail her quote does not say, and
a provider that draws what the rules forbid.

A picture is made after the design, so the checker cannot measure what text sits on. With a
picture background every text needs a `backing` or must sit `on` a filled node
(`text_on_picture`). Text over a picture node is not checked; the render's own text verdict
fails such a scene.

## When a picture cannot be made

`scene_designer.drop_pictures` takes the missing pictures out: a picture background becomes the
look's background, picture nodes leave, and the rest goes through the checker and the designer's
fit and emoji rules again. When that does not pass, her words' fallback scene stands in. No model
is called. The pictures that were made stay in the scene and in her Visuals.

Made pictures are ordinary generated images in Visuals (`kind: image`, `source: generated`),
kept after the scene is undone. Whether the overlay matchers and the scene idea proposer's clip
list (`scene_set_backend._clips`) should skip them, as they skip a made scene, is open.

## Render

The render task downloads each picture the document draws at its pinned generation
(`scene_pictures.files`); a picture taken out of Visuals since fails the render as
`scene_picture_missing`. A scene with pictures renders at `PICTURE_RENDER_SCALE` (0.6667: 720x1280
frames, which FFmpeg scales to 1080x1920); one without stays at full size.

Timing, `make verify-scenes` (prod image, `--cpus=4 --memory=4g`, Apple silicon, aarch64; Fly is
x86 and was not measured). The picture scene is six seconds: a zooming photo background, a
cut-out of another aspect and two backed texts, from deterministic photo-like stand-ins.

| Run | arm64 measured | x86 estimate (x3.65, the earlier worst ratio) |
| --- | --- | --- |
| Picture scene at 0.6667 | 9.4 s | 34 s |
| Picture scene at full size | 15.7 s | 57 s, past the 45 s at-risk line (75% of the 60 s target) |
| Same scene, pictures gone | 1.7 s | 6 s |

The at-risk rule was written before the run: an x86 estimate at or above 75% of the 60 s target.
Full size is at risk, so picture scenes default to 0.6667. The x86 numbers are estimates. An
eight-second picture scene at 0.6667 extrapolates to about 46 s on x86 (estimate), on the at-risk
line. Peak memory was not recorded; the runs only show the render fit in the 4 GB limit.

## Verification

- `tests/routes/test_scene_pictures.py`: P1 to P11 through the real routes on real Postgres, the
  real designer with its provider replayed, the real generated-image path and cost ledger (in its
  production mode) with the image provider replayed by deterministic PNGs. No paid call. Reuse is
  shown with a replayed designer that repeats its picture prompts; a live re-design that rewords a
  prompt makes a new picture.
- `tests/evals/test_scene_designer_evals.py` (pictures section): R1 to R3 and `drop_pictures`,
  free structural replay.
- `make verify-scenes`: V1, the picture scene with its stand-in pictures at the shipped scale and
  at full size, and the same scene with its pictures gone, in `montage.png` and `report.json`
  (`pictures`).
