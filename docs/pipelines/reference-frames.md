# Reference frames and join recheck (KRI-1821)

Openings and transitions that bind two stills (prompt entries 01–08) must use the
same pictures the exported cut will show. Extraction is deterministic and makes
no model call. Code: `app/services/reference_frames.py`,
`app/services/effect_joins.py`. Tests:
`tests/services/test_reference_frames.py`,
`tests/services/test_effect_joins.py`.

The iPhone editor does not call this yet. Full-quality phone capture stays a
later client task; this module samples whatever file the caller supplies.

## Sample order

1. Read presentation timestamps. Variable-frame-rate sources pick the last frame
   whose PTS is on screen at the requested time, never `index / fps`. A NaN,
   infinite or negative requested timestamp is rejected.
2. Decode upright (Display Matrix applied).
3. Convert HDR (HLG `arib-std-b67`, PQ `smpte2084`) to SDR. bt2020 primaries
   with a missing or `bt709` transfer are treated as HLG, matching `probe_video`.
4. Apply the pre-effect crop in upright normalized coordinates.
5. Hash the rgb24 pixels (SHA-256). Write a PNG for `start_image_url` /
   `end_image_url`.

Editable titles, downstream color grade and volume are ignored at sample time.
They are not join dependencies.

## Pair binding

For entries `01`–`08`, `bind_two_frame_inputs` returns
`start_image_url` then `end_image_url`. Swapping that order fails
`pair_order_is_valid`.

Each stored frame keeps source id, revision, requested and selected PTS,
rotation, framing, color conversion and pixel hash.

## Risk flags

`inspect_join_risks` reports:

| Flag | Meaning |
| --- | --- |
| `short_handle` | Less than 0.15 s of footage on the outgoing tail or incoming head |
| `insufficient_footage` | The source range itself is shorter than that handle |
| `abrupt_motion` | Neighboring sampled frames differ sharply |
| `overlaid_source_title` | A high-contrast edged band sits in the top of the frame |
| `unsupported_crop` | Crop is outside the upright frame |
| `unsupported_aspect` | Mixed aspects, or an unframed source that is not the target canvas |
| `frame_out_of_range` | A trim moved the selected frame outside the kept source range; the sample is clamped into that range |

Flags do not buy or replace a take.

## Stale joins

Before an asynchronous result is accepted, current dependencies are hashed
again. A changed source id, revision, PTS, rotation, framing, color conversion
or pixel hash rejects the result. The store offers `clean_cut`,
`keep_independent` and `quote_replacement`. `purchase_count` stays 0.
`automatic_purchase` and `silent_replacement` stay false.

Trim, reorder or replace rechecks every join that used that source. Each join
keeps the `target_aspect` it was created with. Undo restores the earlier frame
pair and the source path, revision, range and framing. Removing a join keeps
both original source ranges. When a later edit returns the dependency digest to
the join's original digest, `stale` and the replacement options clear.

Title, grade and volume edits leave the dependency digest unchanged, so an
in-flight result can still be accepted.

## Logs

Media references are logged without signed query strings. Raw pixels and file
bytes are never logged.
