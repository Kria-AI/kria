# Photo Slider verification

The reported first edit placed four lines on eleven photos. A read-only check
found two failed provider attempts and released reservations for the next edit.
The phone kept checking because the request had no conclusive result. A separate
key-order regression (KRI-1742) remains covered. No live request was resubmitted.

## Failure modes

| Risk | Check |
| --- | --- |
| A follow-up drops earlier facts or invents filler | Replay a four-line draft and request smaller type throughout. Exercise both full coverage and a photo deliberately left clear. Preserve wording, sources, and photo identity. |
| The second edit changes identity during storage | Round-trip reordered JSON through PostgreSQL. A genuine input change must still be rejected. |
| A transient outage triggers endless polling | Exercise a confirmed failure on both providers, a rejection, and a successful Claude fallback. Only confirmed transient failures can use fallback. |
| A delayed response causes another charge | Replay unknown outcomes and incomplete legacy records. Only two matching released attempts on the original legacy request can resolve that specific failure. |
| Routing changes for video | Compare composition and chat on image-only and mixed drafts. |
| Reordering changes the type size | Use the same targeted photo with its old and new positions. Both edits must have identical styling. |
| Search charges affect other model calls | Only the public search request gets the tool tariff. Compare the ledger, review qualification and model comparison records for ordinary calls. |
| A suggestion becomes an unwanted image | Reject negated requests, unknown sources and mismatched slide targets. Generation and placement require review. |
| Font changes or voice switches erase user work | Exercise a font choice before typing, an existing post with stickers, undo, and an edited prompt with a sticker request. |

## Evidence

The offline scenarios use controlled provider responses. They verify routing,
validation and recovery, without measuring live model quality. Private photos
and local test fixtures are excluded from Git.

- The offline eval and Slider API run passed 5,177 tests, skipped 74 and
  reported two expected failures. Nine process-death cases refused the
  worktree database. Both recovery modules passed all 60 cases on the
  dedicated local database required by the worker guard, including those
  nine. The guard was unchanged.
- The iPhone simulator ran 34 tests with zero failures across the recovery
  and sticker suites and a temporary private export test. The test used
  the native photo renderer to produce eleven JPEGs per font. The six
  editions share the same captions and four transparent sticker assets.
  The local gallery checked all 66 image selections, navigation and swipe.
  Visual review of the new cover, second and final frames found no overlap
  between captions, faces and stickers. This comparison keeps some photos
  clear. The separate eleven-caption follow-up is covered by offline replay.
- English, German and Turkish localization checks and the scan passed.
- The first CI run exposed two regressions in cover sizing and pricing
  records. After the fixes, all 104 tests in the eight affected modules below
  passed locally, including the five cases that failed in CI.

### Repeatable checks

Run the API tests with the repository test wrapper. Use the worker guard's
dedicated database for the last two modules.

```sh
bash scripts/check-api.sh test tests/evals \
  tests/services/test_generated_media_service.py \
  tests/services/test_generated_media_transport.py \
  tests/services/test_slide_picture_direction.py \
  tests/services/test_slide_post_chat_edit.py \
  tests/services/test_slider_photo_ai.py \
  tests/routes/test_slide_post_ai_key_order_postgres.py \
  tests/routes/test_slide_post_chat_edit_route.py \
  tests/routes/test_slide_post_research_postgres.py \
  tests/services/test_slide_post_compose.py --timeout=180
bash scripts/check-api.sh test \
  tests/routes/test_slide_post_ai_requests_postgres.py \
  tests/routes/test_slide_post_ai_legacy_pending_postgres.py -q --tb=short --disable-warnings --timeout=180
python3 scripts/ios/localization.py check
python3 scripts/ios/localization.py scan
bash scripts/check-api.sh test tests/evals/test_slide_research.py \
  tests/routes/test_slide_post_stable_target_postgres.py \
  tests/services/test_text_provider_ledger.py tests/agents/test_comparison_workflow.py \
  tests/integration/test_intent_review_qualification_postgres.py \
  tests/routes/test_slide_post_research_postgres.py tests/services/test_slider_photo_ai.py \
  tests/services/test_ai_cost_control.py --timeout=180
```

Build for testing on an iPhone simulator and run the KriaTests suites
`SlidePostAIRecoveryTests` and `SlidePostStickerTests`. The private gallery
is additional local evidence. It cannot be regenerated from repository
fixtures. A new post on a released device and live provider replay remain
unverified.
