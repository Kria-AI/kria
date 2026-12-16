# fal.ai transport and generated-media notice (KRI-1837)

Code: `app/services/fal_transport.py`, `app/services/generated_media_consent.py`,
`app/routes/generated_media_consent.py`. Probe: `scripts/dev/fal_privacy_probe.py`.

## Gate

`GET/POST /me/generated-media-consent` records which notice version the creator accepted
(`users.generated_media_consent_version/_at`). An older stored version counts as not accepted.
`require_generated_media_consent(user)` is the only way to get a `ConsentedCreator`, and every
transport function takes one. Bump `GENERATED_MEDIA_CONSENT_VERSION` when the notice text changes
and every creator is asked again.

## What the transport fixes in code

- Every submit and upload-initiate sends `X-Fal-Store-IO: 0` (no stored request data) and
  `X-Fal-Object-Lifecycle-Preference` with `initial_acl.default = forbid` and an expiry from
  `FAL_OUTPUT_EXPIRY_SECONDS` (default 3600). Output files are private and short-lived.
- Private output is read with a storage token (`read_private_output`), never by its bare URL.
- `FAL_KEY` is only sent to `*.fal.run`, `*.fal.ai` and (for reads) `*.fal.media` over https.
- A paid submit is never retried here. `FalTransportError.request_may_have_been_accepted` is true
  when the outcome is unknown, so the caller must look the request up before submitting again.

## Open for KRI-1818 (account erasure)

Nothing records fal request ids yet, so the erasure sweep cannot call fal.
KRI-1818 must store `request_id` on every generated-media operation and call
`delete_fal_request_payloads(request_id)` from the account erasure sweep (best effort; fal
answers 400 while a request runs, so retry later). The delete removes payloads and output files,
not uploaded input files. Input uploads expire only by the lifecycle header set at upload time.

Partner API models (Happy Wan, ElevenLabs Music) are hosted by the partner. fal's controls cover
fal's copy only, so the notice must say the partner receives the prompt and any input media.
