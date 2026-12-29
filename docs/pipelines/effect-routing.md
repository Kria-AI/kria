# Effect routing (KRI-1820)

`app/services/effect_routing.py` chooses a generated effect, model and prompt from
the creator's footage. It is text only: a suggestion never quotes, submits or
spends. Paid takes stay in `fal_video_jobs` (KRI-1818). Nothing live calls
`suggest_effect` yet: only its tests do. A caller gets nothing from it unless
`GENERATED_CUTAWAYS_ENABLED` is on, and it refuses an effect that `GENERATED_EFFECTS_ENABLED_IDS`
leaves out (code `unavailable`, reason `effect_off`; KRI-1834,
`generated-media-fal.md`, "Per-effect access and reasons").

The registry version is `fal-effect-routing.v1`. The eleven tested requests come
from Linear, "fal model routing and 11 tested prompts · v1". Fixture tests bind
those requests to cleared `fixture://cleared/...` frames.

## Registry

| IDs | Endpoint | Required inputs |
| --- | --- | --- |
| 01–08 | `alibaba/happy-wan/image-to-video` | `prompt`, `start_image_url`, `end_image_url` |
| 09–10 | `alibaba/happy-wan/prime/text-to-video` | `prompt` |
| 11 | `elevenlabs/music/v2.5` | `prompt` |

Each row also stores the tested settings, the verbatim prompt, editable fields
and a safe fallback. Family templates live beside the tested prompts. A
placeholder must never reach fal.

## Proposal

`propose_effect` returns intent, source IDs, time range, visual connection,
editable fields, style, duration, template version, resolved input and fallback.

Selection order:

1. Prefer creator footage when it already covers the moment.
2. Prefer native graphics for exact names, values and paths.
3. Reject a generated depiction offered as evidence of an actual event.
4. Return no effect when the anchors are weak.
5. Refuse missing inputs, leftover placeholders and unsupported aspect ratios
   before any quote.
6. Refuse a requested model that is not the registry model. Never substitute.

Kria live proposals use `9:16`. Prototype requests 07 and 08 were tested at
`16:9`; those snapshots keep the tested settings. A live `16:9` ask is refused.

## Editing

Editing the brief rebuilds the proposal and does not submit a job. Changing an
editable layer (title, captions, timing, music mix, and the other native layers)
bypasses paid generation.

`persist_proposal_result` stores `template_version` and `resolved_input` with
the result record.

## Checks

```bash
cd src/apps/api
pytest tests/services/test_effect_routing.py -q
```

The suite snapshots all 11 bound requests and asserts that suggestions never
call fal or `quote_video_job`.
