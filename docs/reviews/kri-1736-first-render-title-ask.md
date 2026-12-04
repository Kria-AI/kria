# Offer an opening title and look before the first Talking render (KRI-1736)

## Request and ruling

Production thread 216ffc4a (job c5647733, 2026-12-01). The creator added one Talking take and tapped the "Suggest an edit." chip. The Main Creator's strategy carried an `intro_hook` description ("The speaker's existing question about why Greenwood is preferred centrally") and no `opening_title`. The turn went straight to `draft_applied`, then `approval_requested`, `approval_approved` and `render_queued`. The plan block for `title` said "Not used". She asked for a title on the saved edit afterwards (the KRI-1734 trace).

The founder ruled that a Talking video made from that chip is offered an opening title and its look before the first render.

Hard rules carried from the ruling. Ask once. "Skip it" and the existing no-title answers (Turkish included) leave today's video. On-screen words are always approved by the creator; strategy text such as `intro_hook` never becomes the title unasked. A request that declines a title, or an earlier skip, is never asked again. Her own prompt wins (KRI-129). Ship dark.

## What already exists

- The choice gate (`planner._gate_unresolved_choices`) runs on every `draft.apply_strategy` plan before a draft and its approval card exist. It folds the creative-copy answers into the strategy (`fold_creative_copy`), then asks the collector's questions one per turn (`resolve_choices`).
- The KRI-1660 intro-look question (`choice_questions._intro_look`) is the collector's last question. It fires only when the strategy carries an `opening_title`. Her tap rides `choice_answers`, dispatch stamps `intro_scene_ask`, and the Talking worker draws it.
- The creative-copy negotiation owns the words. The authorship question ("I have an idea / Generate one / Skip it"), the KRI-1560 titles card (titles built from what she said), the wording question, and the fold that turns a tap into an approved title. `test_kri1660_intro_look_e2e_postgres.py::test_intro_look_selection_preserves_title_in_runtime` already proves approve wording, then the look question, then her pick on the first render.

So the only missing link is who opens the negotiation on a draft she handed every choice to.

## The constraint that picks the design

A plain authorship question leaves `opening_title` in state `authorship` in `fold_creative_copy`. Every reader treats that state as a negotiation she started:

- the gate's first loop asks again on every later strategy turn;
- `creative_copy_gate.creative_copy_problem` refuses the draft and the approval while the state is open (`OPEN_COPY_STATES`);
- suggestion chips hide, and the planner forces a re-plan.

A skip becomes `cancelled`, and the gate then writes `omitted_copy_targets` into the strategy. So an offer she ignores would be asked again and would hold her first render, and a skip would change the stored strategy. All three break the hard rules.

## Data shape

One marker on the question, read in one place:

```python
# creative_copy_decisions.py
TITLE_OFFER_KEY = "title_offer"  # on a creative-copy question Kria asked on its own

def title_offered(events) -> bool  # any offered question in the thread (asked once)
```

`fold_creative_copy` gives an offered question no state. Its taps fold exactly as today, except "Skip it":

| Her answer to the offer | Fold state for `opening_title` | What happens next |
| --- | --- | --- |
| none (she typed something else) | none | the draft is today's; never offered again |
| "Skip it", "no title", "başlık istemiyorum" | none | the draft is today's, strategy byte-identical |
| "Generate one" | `generate` | today's negotiation: wording question, approval |
| "I have an idea", then her words | `write_my_own`, then approved | today's negotiation |
| a title on the KRI-1560 card | approved | today's negotiation |

`latest_open_creative_question` closes an offered question at her next message, so a later "no" to another question is never read as an answer to it.

The Main Creator may still state a title decision beside its strategy on her reply. On that turn (`answers_title_offer`), with no decision opened, an `unresolved` decision would ask a second, unmarked question and a `cancelled` one would record a skip, so the planner drops both. `candidate`, `delegated` and `creator_supplied` are kept: they carry wording she asked for or typed.

The gate step, after the collector asked nothing:

```python
offer = (
    settings.kria_first_render_title_ask_enabled
    and (planned.brief_delegated or (brief is not None and not brief.live()))
    and no opening_title on the strategy and no decision about it
    and not title_offered(events)
    and opening_title_offer_open(strategy, snapshot, capability, brief)
)
```

`opening_title_offer_open` asks the intro-look question's own gates (`intro_look_open`, the Talking branch of `look_target`, `intro_look_applies`) for a one-line title. So the offer is made only where the look question that follows it would be asked. The question itself is the gate's existing title question (`_open_title_question`, else the authorship question), with the marker and a lead sentence.

## Candidates

| | A. Marked offer in the gate (chosen) | B. New collector kind | C. Main Creator prompt rule | D. Plain authorship question in the gate |
| --- | --- | --- | --- | --- |
| Where | gate, after the collector | `CONFLICT_PRIORITY`, before `intro_look` | `prompts/main_creator.txt` | gate, after the collector |
| Ask once | the marker in events | the choice ledger | the model | no: `authorship` re-asks |
| Unanswered | today's draft | today's draft (optional kind) | model-dependent | holds approval |
| Skip | today's strategy | needs a bridge | `omitted_copy_targets` | `omitted_copy_targets` |
| Words approved by her | creative-copy flow | needs a bridge into it | creative-copy flow | creative-copy flow |
| Cost | none on Talking | none | a prompt version bump and a paid eval | none |

B is the strongest alternative. It lost because its answer must still enter the creative-copy flow, so one choice gets two question shapes and two state systems, and the approval backstop (`open_conflicts`) needs a new exemption. C is not deterministic, cannot be gated cleanly by a flag, and needs paid evals. D is the smallest diff but breaks "ask once" and holds the render when she ignores the question.

## Scope reading

The trigger is delegation: this turn declared it (`planned.brief_delegated`, the KRI-814 extraction), or the recorded brief asks for nothing. That is the chip, and any typed request that states no requirement ("you decide"). A typed request that asks for anything (a length, a cut) is not offered a title. Widening to every untitled Talking first render is a one-line change in the predicate and is left to the founder.

A request that declines a title records a title requirement (`facts.title = "off"`, KRI-1355), so it is not a delegation and is never offered one.

## Tradeoffs accepted

- We accept that her typed title in reply to the offer relies on the Main Creator carrying it (no `authorship` state tells it the server is waiting), in exchange for an offer that never holds the render. A title she types in quotes, as the titles card's pencil writes it, is kept by the existing `creator_quoted` rule once the model puts it in the strategy.
- We accept that once she taps "Generate one" the negotiation is today's, so an ignored wording question is asked again, because she opted in.
- We accept that the look turn after the title is stamped `blocked / unresolved_choice:intro_look`, like every first-render look ask today. Changing that classifier is not behind this flag.
- We accept one paid KRI-1560 titles call per offered thread in production (`kria_opening_title_options_enabled` is on there), as every other gate title ask makes.

## Verification

`src/apps/api/tests/kria/test_kri1736_first_render_title_ask_e2e_postgres.py` runs submit, worker, planner, approval and the real approval dispatch on PostgreSQL, then the real Talking worker over the dispatched pins. Only model answers are scripted. It covers the offer before any approval card, Generate, wording, approve, look pick and the drawn look; skip by tap, typed Turkish skip (stored as the `cancel` selection) and an ignored offer, each with the model stating no title decision, `unresolved` or `cancelled`, compared with the switch-off control and not asked again; a request that declines a title, and a decline followed later by the chip; the titles card with her talk seeded (a title tap leads to the look, "No title" to today's draft) and her own quoted words typed back; and the switch off. Mutations: without the decision drop the six `unresolved` and `cancelled` cases fail; without the live-brief clause both decline cases fail.

## Gaps

- No device replay. The offer reuses the existing question kinds, so the iPhone renders it as today (`ChoiceQuestion.parse`); unverified on a device.
- Live model behaviour on the answer turns with an empty brief is not exercised (scripted answers only).
- The look sets before and after the first render differ for the same words (first render: `look_seed`, option `plain`; saved editor: `offer_seed`, option `none`), as in KRI-1734.
