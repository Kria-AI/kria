# Generated effects: physical iPhone check (KRI-1834)

The checklist and evidence template for the device pass of the 11 fal effect candidates
(`app/services/effect_routing.py`, `EFFECTS`). Copy this file into the Linear ticket, fill it in,
and attach the evidence listed at the end. It records go or hold per effect; it changes no flag and
invites no account.

Background: `docs/pipelines/generated-media-fal.md` (provider, budgets, per-effect access and
reasons), `docs/pipelines/effect-routing.md` (the registry), `docs/pipelines/generated-scenes.md`
("Generated cutaways", the clip contract).

## Before the pass

- [ ] KRI-1819 and KRI-1822 are merged and deployed (the pass is blocked on both).
- [ ] KRI-1834 PR 1 (per-effect switch, refusal reasons, daily count) and PR 2 (the phone shows the
      reason) are merged, and the build under test contains PR 2.
- [ ] The backend under test is local or a test backend. Production flags are not changed for this
      pass, and no account is invited for it.
- [ ] Money: fixtures and the fake provider only (`app/services/fal_fake.py`). Real paid generation
      needs Yasin's and Emir's explicit yes with a dollar cap. Until then every effect's line below
      keeps **"provider output not verified"**.

## Devices

At least one older and one current iPhone, both on iOS 18. Name them before the pass starts:

| Slot | Model | iOS version | App build |
| --- | --- | --- | --- |
| Older | | 18. | |
| Current | | 18. | |

## Order

1. The speaker overlay path first: an AI clip over speech in a Talking or Voiceover edit (effects
   09 and 10 are made through the clip routes. A clip request names no effect, so 09 and 10 are one
   shared switch: listing either opens clips, and their go or hold is one decision).
2. Then Montage clips, together with KRI-1741.
3. Effects with no phone path are recorded as hold (below) and do not block the others.

## Matrix: 11 candidates by device by language

Each cell is go, hold or not run. "EN" and "TR" are the chat and app language.

| # | Effect | Family | iPhone path today | Older EN | Older TR | Current EN | Current TR | Provider output |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 01 | arch-to-marina | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 02 | water-to-balloon | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 03 | palace-to-bosphorus | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 04 | clock-to-sunset | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 05 | crowd-smoke-to-stadium | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 06 | shirt-to-stadium | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 07 | tram-to-gelato | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 08 | lisbon-illustrated-intro | two_anchor | none: hold | hold | hold | hold | hold | not verified |
| 09 | anonymous-dribble | illustrative | clip over speech | | | | | not verified |
| 10 | grass-brain | illustrative | clip over speech | | | | | not verified |
| 11 | london-away-score | instrumental | hold: no iPhone screen yet | hold | hold | hold | hold | not verified |

Why the holds: 01 to 08 are image-to-video transitions between two of her pictures. No route or
chat path makes one yet (the registry suggests them, and only the quality eval
`app/evals/effect_quality.py` calls that model), so there is nothing to check on a phone. 11 has
server routes but no iPhone screen. Change a hold to a check only when a phone path exists.

## Checks per effect (copy once per effect, device and language)

Effect: `__` · Device: `older / current` · Language: `EN / TR` · Build: `____`

Playback and output:

- [ ] Preview plays the clip at the right words
- [ ] Save keeps the clip
- [ ] Reopen shows the same clip in the same place
- [ ] Scrubbing over and around the clip shows the right frames, no black or frozen frame
- [ ] Full native export on the phone contains the clip
- [ ] Text stays inside the frame (captions, titles over or beside the clip)
- [ ] Audio stays in sync before, during and after the clip
- [ ] Thumbnail (poster) is stable and does not change on reopen
- [ ] Transparency is right where the clip has none or a card frame
- [ ] Join timing: the cut into and out of the clip lands where the editor shows it
- [ ] Offline: with the network off, downloaded media still plays and exports

Editing contract:

- [ ] Cancel while a take is being made leaves the edit as it was
- [ ] Reopen after cancel shows no half-made clip
- [ ] Undo removes the clip as one group and nothing else
- [ ] Restore the original take brings back the first take
- [ ] Export after undo and after restore matches what the editor shows
- [ ] With generation switched off for the account (local backend), a saved clip still plays,
      saves and exports
- [ ] With only the effect list closed (local backend): choosing an already-generated take ("Use
      this version") and Undo still work; a take in flight when the list closed still arrives; Make
      clip and generating another take ("Try another version") are refused with the reason
- [ ] An older build that cannot draw clips keeps the edit or safely declines it (no crash, no
      lost edit)

Notes (anything off, with time in the video): ________

## Failure cases and how to trigger them without spending

Run these on a local or test backend only. The fake provider scenarios run with
`cd src/apps/api && .venv/bin/python -m app.cli.verify_cutaways --out <dir> --scenario <name>`
against a scratch database; they write `<name>.json`, `<name>.png` and `report.json`. Never run
`boot-ready` (it is the one paid scenario and needs `--live-fal`).

| Failure | Trigger | What the phone should show |
| --- | --- | --- |
| Double tap on make | `double-tap` scenario; on the phone, tap make twice fast | One take, one charge in the ledger |
| Crash after submit | `crash-after-submit` | The take is unknown, never sent again |
| Lost provider answer | `lost-response` | The take waits or is unknown; she can make another |
| Cancel | `cancel` | The edit is unchanged |
| Budget out | `budget-out`, or `AI_FAL_VIDEO_BUDGET_USD=0` locally | Refused before the provider; reason `budget_out` |
| Daily limit | `AI_FAL_DAILY_TAKES_PER_USER=0` locally | Refused before the provider; reason `daily_limit`, "try again tomorrow" |
| Effect switched off | `GENERATED_EFFECTS_ENABLED_IDS=["01"]` locally | Make clip and "Try another version" refused before the provider, reason `effect_off`; "Use this version" on an already-generated take and Undo still work; saved clips still play |
| Account not invited | remove the account from `GENERATED_CUTAWAYS_USER_IDS` locally | Reason `not_invited`; saved clips still play |
| Family switched off | `GENERATED_CUTAWAYS_ENABLED=false` locally | Reason `feature_off`; saved clips still play |
| Old app | an older build against the same backend | Reason `update_app` only when the server gates are open |
| Unpriced request | `unpriced` | Refused, nothing sent |
| Another creator's take | `cross-account` | Not found |
| Malformed provider answer | `malformed` | The take fails, nothing placed |
| Stale quote | `stale-digest` | Asked to quote again |
| Another take, restore, undo | `alt-take`, `restore-take`, `undo` | As in the editing contract |
| Needs review | `needs-review` | The clip waits for her choice |
| No room for a clip | `no-room` | Refused with the no-room sentence |
| Expired download URL | let a signed URL expire, then reopen | The app fetches a fresh URL and plays |
| Concurrent revisions | edit the same draft from chat and the editor | Her manual change is kept (needs KRI-1819) |

## Evidence to attach (redacted)

- App build number and protocol
- The capabilities answer (`GET /creation-threads/capabilities`): `cutaways` and
  `cutaways_unavailable` only
- Device model and iOS version
- Language (EN or TR)
- Ledger lines for each take: status, provider, model, estimate, idempotency key (no prompts, no
  signed URLs, no tokens)
- Screen recordings or screenshots per check, with no other creator's media
- `report.json` from each `verify_cutaways` scenario run

No media, signed URLs, tokens or private transcripts go into git.

## Go or hold per effect

| # | Go / hold | Why | Who decided | Date (UTC) |
| --- | --- | --- | --- | --- |
| 01-08 | hold | no iPhone path yet | | |
| 09 | | | | |
| 10 | | | | |
| 11 | hold | no iPhone screen yet | | |

A go here means the phone checks passed with the fake provider. It is not a go for real provider
output ("provider output not verified") and not a production rollout: setting any flag or Fly
secret still needs Yasin's and Emir's yes.
