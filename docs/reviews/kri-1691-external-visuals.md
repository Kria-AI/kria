# KRI-1691: distinguish web footage from an uploaded shot

## Synthetic replay

A creator gives Kria one eight-second clip of a presenter indoors. Ask Kria to start with that clip,
find location footage online for two locations, and add three seconds per location after five
seconds. The attached footage has no location shots.

Before the fix, the planner takes the external footage to be an unidentified moment inside the
presenter clip. An upload picker asks the creator to find it there. Giving the requested output
start time or duration does not resolve a search for a moment in the source clip.

## Acceptance

- In Turkish, English and German, explain that this montage flow cannot import web clips. Offer to continue
  after the creator uploads them, or to make an attached-only version if the creator asks for it.
- A timing-only or “you find them” follow-up still refers to the unresolved sourcing request.
  If the creator changes the request to use existing uploads, the old sourcing request must not
  take over a later timing message.
- The refusal leaves the existing footage and project intact. Do not create an approval for a
  reduced montage, claim that added clips exist, or render anything without the creator's consent.
- The separate genuine-shot path must still search the creator's footage. The supported
  public-fact research path for on-screen text does not require importing footage.

The Main Creator classifies the request using a structured reason code from its Montage-only
prompt extension and recent conversation. The replay supplies model responses and verifies the API behavior after that
classification. It does not establish that the live model will consistently emit the right code.

This is an honest limitation reply, not web footage import or verification of a future export.
No production or customer footage is replayed.

## Failure modes for KRI-1691

- A new locale defaults to English -> use the verified German catalog | covered by `test_catalog_language_has_every_key` and `test_external_visuals_request_does_not_become_uploaded_clip_search`
- User-language patterns bypass the reader -> use only the model's structured classification | covered by `test_no_module_gains_a_regex_that_reads_meaning_from_words`
- The prompt extension leaks into a direct, flag-off, or non-Montage call -> prompts are byte-identical outside the runtime gate | covered by `test_external_visuals_extension_cannot_change_an_out_of_scope_prompt` and the unchanged prompt hash tests
- A model emits the external reason when clip resolution is off -> take the normal question path | covered by `test_external_visuals_code_is_not_accepted_when_clip_resolution_is_off`
- A new mapping widens core journey coverage -> preserve the previous manifest paths | covered by `test_journey_manifest_coverage_is_explicit_and_fail_closed`
- A real uploaded-clip request or superseding request is blocked as external -> keep genuine upload search and research available | covered by `test_external_visuals_request_does_not_become_uploaded_clip_search` and `test_the_researched_explanation_is_sourced_and_ready_before_approval`
