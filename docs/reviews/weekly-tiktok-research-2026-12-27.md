# Combined TikTok research refresh: December 13, 20 and 27

The ongoing weekly refresh has its evidence anchor in [KRI-1366](https://linear.app/kria/issue/KRI-1366/weekly-tiktok-market-research-bank-refreshes-evidence-anchor), as documented in the November 22/29 combined refresh. This consolidates three existing PRs without repeating their source collection: [#2754](https://github.com/Kria-AI/kria/pull/2754), [#2847](https://github.com/Kria-AI/kria/pull/2847), and [#2950](https://github.com/Kria-AI/kria/pull/2950).

All rows and values from main are retained. The union is by exact ID; the following additions are retained from the three source heads. The dates and performance observations in the entries are those recorded by the original research runs, not newly sampled or independently verified here. Similar observations across weekly samples may concern the same posts; they are not independent corroboration or causal evidence. The combined version is `2026-12-27-research-26`.

| Bank | Existing PR | Added ID |
| --- | --- | --- |
| persona_archetypes | #2754 | `beauty-seasonal-empathy-01` |
| persona_archetypes | #2950 | `archetype-self-narrator-01` |
| content_ideas | #2754 | `seasonal-struggle-solution-01` |
| content_ideas | #2754 | `solo-city-portrait-moment-01` |
| content_ideas | #2847 | `airport-departure-aesthetic-01` |
| content_ideas | #2847 | `seasonal-emoji-vibe-01` |
| content_ideas | #2847 | `off-work-day-contrast-01` |
| content_ideas | #2950 | `seasonal-mood-minimalist-01` |
| content_ideas | #2950 | `offwork-identity-reveal-01` |
| content_ideas | #2950 | `nostalgia-pop-ref-dream-01` |
| content_ideas | #2950 | `seasonal-problem-education-01` |
| overlay_examples | #2754 | `beauty-struggle-karaoke-01` |
| tiktok_success_factors | #2754 | `seasonal-struggle-empathy-corpus-20` |
| tiktok_success_factors | #2847 | `airport-aesthetic-corpus-20` |
| tiktok_success_factors | #2847 | `minimal-caption-seasonal-emoji-corpus-21` |
| tiktok_success_factors | #2950 | `seasonal-name-enough-corpus-20` |
| tiktok_success_factors | #2950 | `nostalgia-pop-culture-hook-corpus-21` |
| tiktok_success_factors | #2950 | `discovery-spike-hashtag-location-corpus-22` |

## Verification boundary

Check the additive union against main and the three source heads, version coupling, JSON validity, prompt injection, and focused offline replay for persona and content-plan generation. These checks verify the bank and request contract, not audience response, live model quality, deployment, or a video export. No live model calls or source downloads are required for this consolidation. The older weekly PRs can be closed as superseded only after this combined patch is merged.

## Local validation (December 30)

- Additive union: 15 + 2 archetypes, 43 + 9 ideas, 36 + 1 overlay examples, and 28 + 6 factors; all 18 additions and every current main row preserved byte-for-byte as JSON values, all IDs unique.
- Focused offline suite: 157 passed (bank/schema/ranking/versions, overlay policy, prompt fingerprints, persona and content-plan replay). Ruff check and format check passed. No provider calls.
- The old persona injection test expected the first bank row, even though only the six highest-scoring reference rows are rendered. With all accumulated additions the old assertion failed; the corrected assertion independently checks all six ranked reference lines and their order. Removing the actual bank injection from the agent makes this test fail; restoring it passes. No ranking logic changed.
- Live judgement, audience performance and rollout not verified.
