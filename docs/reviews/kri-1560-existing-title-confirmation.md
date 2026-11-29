# Existing montage title confirmation

Related: KRI-1560, KRI-506. Follow-up to a reported title confirmation loop on an
existing iPhone montage. The production transcript was reviewed outside this fix.
No production account, project, source clips or signed URLs are used here.

## Acceptance and scope

The creator already has a finished montage. Only a confirmed title should change.
The title must use the exact selected or creator-supplied words. A title-only
answer must not add another text layer, reorder or replace clips, change timing or
audio, propose a new strategy, request a render, or ask the wording question again.
An independent requested caption change still belongs to a compound edit unless
the creator chooses title only. An explicit request for a new version remains a
re-plan.

The test uses synthetic wording and the existing KRI-1365 montage fixture. It runs
`submit_turn` and `run_kria_turn` against isolated Postgres, with scripted model
outputs and no paid or live model requests. It checks the stored editor draft,
tool execution records and unchanged original assembly plan, including an
unrelated existing text label.

| Case | Expected stored result |
| --- | --- |
| Request a title, generate a suggestion, supply different words, confirm Yes | Exactly the creator's words, one editor draft, no extra text |
| Request title and text, generate a suggestion, supply different words, choose Keep the title only | Exactly the creator's words; no separate text edit |
| Request a title, generate a suggestion, select Use this wording | Exactly the offered words, one editor draft |
| Pick from grounded title options | Selected words, one editor draft |
| Title and larger captions, choose or skip the title | The independent caption change still applies once |
| Unapproved generated wording | No draft before explicit selection; a generic Yes is not consent to generated words |

## Local evidence

- Base: `8421023b2427219139d9e04c4775a80f0240abc3`.
- Red control: the three scripted negotiation paths fail on the unmodified base.
  The custom paths retain the older suggested candidate instead of the creator's
  replacement; the offered-wording path invokes the editor model instead of the
  deterministic title edit.
- Green: all three negotiation paths pass, with exactly one execution named
  `draft.apply_editor_ops`, no render or approval events, and no changed assembly
  plan. The title patch has no timeline or mix edits and does not replace the
  existing label.
- The focused suite passed 76 tests (title choices, consent, compound editor
  changes, and explicit rebuild routing).
- The four mapped reliability gates passed 484 tests, with zero environment skips
  or errors. Local Redis was unavailable but the tests did not require it.

Commands (from the fix worktree; local scratch DB prepared by
`bash scripts/dev/test-db.sh`):

```sh
bash scripts/check-api.sh test tests/kria/test_kri1560_opening_titles_postgres.py \
  tests/kria/test_creative_copy_planner.py tests/kria/test_choice_title_text.py \
  tests/services/test_creative_copy_decisions.py tests/kria/test_kri1392_rebuild_offer.py -q
python3 scripts/reliability-gates.py run --changed --base origin/main
```

Coverage is offline replay, not a live model qualification or inspected iPhone
export. The title is a prepared editor draft; saving/exporting it on a device and
replaying the original production conversation after rollout remain unverified.
No deployment or flag changes were made.
