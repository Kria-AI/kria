# KRI-1661: Gemini 3.5 Flash-Lite metering

## Independent price reference

On November 29, 2026, [Google's Gemini model migration and pricing guide](https://ai.google.dev/gemini-api/docs/gemini-3#pricing-gemini-3.5-flash-lite) listed Standard Gemini 3.5 Flash-Lite at $0.30 input (all supported modalities, including audio), $2.50 output (including thinking), and $0.03 cached input per million tokens. Explicit cache storage is separately priced; the token metering contract exercised here does not charge storage.

The [Gemini 2.5 Flash model page](https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash) states that the exact 2.5 Flash alias redirects to 3.5 Flash-Lite on December 1, 2026. [2.5 Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash-lite) remains a separate legacy identity. This change does not switch application model settings or infer a provider-reported version from the redirect date.

## Offline acceptance values

The settlement fixture supplies 1,000 prompt tokens (400 cached), 100 tool prompt tokens, 200 visible output tokens and 100 thinking tokens. Its audio fixture marks 600 prompt tokens as audio (300 of them cached). For Lite, the expected calculation is (700 × $0.30 + 400 × $0.03 + 300 × $2.50) / 1,000,000 = $0.000972 regardless of the audio subset.

For preflight, 3,000 ASCII prompt characters reserve 1,000 input tokens, and the 1,000-token output cap reserves 2,000 output-priced tokens including the existing reasoning allowance. Ten seconds of audio reserves 400 additional input tokens. These are existing estimator bounds, not provider measurements.

| Requested identity | Provider-reported identity | Input | Budget estimate | Settled tokens |
| --- | --- | --- | ---: | ---: |
| 3.5 Flash-Lite | 3.5 Flash-Lite | Text | $0.005300 | $0.000972 |
| 3.5 Flash-Lite (exact or suffixed) | 3.5 Flash-Lite suffixed | Audio | $0.005420 | $0.000972 |
| 2.5 Flash | 3.5 Flash-Lite suffixed | Audio | $0.005700 | $0.000972 |
| 3.5 Flash-Lite | Absent | Audio | $0.005420 | $0.000972 |
| 2.5 Flash | Absent | Audio | $0.005700 | $0.001203 |
| 2.5 Flash-Lite | Absent | Audio | $0.001020 | $0.000260 |
| 3.5 Flash | 3.5 Flash suffixed | Audio | $0.020100 | $0.003810 |

The last three rows are controls: a requested-model fallback is an estimate, not evidence of the served model, and unrelated model tariffs must not change. In particular, an absent version on 2.5 Flash retains its existing higher audio tariff conservatively; a real Lite version overrides it. A missing reported ID stays SQL NULL, while the requested ID is retained independently. Historic reservations are not updated or backfilled.

## Verification scope

The synthetic provider fixtures use the actual reservation and settlement SQL and an agent runtime with the Gemini client's transport replaced. No paid request, real redirect, or production billing reconciliation was attempted. The Gemini tariff table is versioned `google-gemini-2026-11-29.v7`; the unaffected OpenAI and other shared tariffs retain `multi-provider-2026-11-02.v6`, including the pinned intent-review qualification. Explicit fixed-cost price versions, existing settings, provider calls, and stored settled rows are unchanged. No iPhone export is involved in this internal metering change.
