# KRI-1720: Editable title and copy in Slider chat

The requested result is a styled, editable opening title and shorter,
slide-specific copy. The production admission failure prevented the original
prompt from reaching the model. The text replay uses a synthetic equivalent of
the creator's call description, not a recorded production model response.

## Acceptance for this patch

- With three existing images and slide 2 selected as cover, place exactly
  “A Night in London” on slide 1 in larger display type. Keep the cover and
  image ordering unchanged.
- Put distinct stage and crowd copy on slides 2 and 3, respectively, using the
  corresponding stable slide IDs. Keep each text layer editable after encoding
  the staged draft.
- Use existing slide typography and keep the staged change unsaved. Video
  Intro Styles is a different capability; its style choices and animations
  are not offered by this patch.
- Do not report generated images from chat. If enabled for an account, the
  separate Picture tool can place one generated asset as a sticker, not as a
  new slide. A matched image series, insertion from chat, and an on-device
  export of generated imagery have not been verified.

## Verification and limits

The synthetic case failed on the old prompt and passes with the slide-only
guidance. It exercises prompt assembly, the real copilot response parser and
the slide draft compiler with a fixture standing in for provider transport.
The test compares text, font, size and placement against the expected content,
and checks that no asset, cover or original draft changed. Companion route,
font, schema and replay suites cover nearby behavior. The resulting layout
has not been reviewed on a physical device and no live AI request was made.
