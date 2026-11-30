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

The Main Creator classifies the request with a structured reason code from its prompt and recent
conversation. The replay supplies model responses and verifies the API behavior after that
classification. It does not establish that the live model will consistently emit the right code.

This is an honest limitation reply, not web footage import or verification of a future export.
No production or customer footage is replayed.
