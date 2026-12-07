# Slider research acceptance

A creator asks for information about a public topic in the iPhone Slider editor. In the reported 11-photo case, asking for information about a game and then saying “Do it” repeated an internal research message. A successful turn should stage short, supported, editable text on relevant slides and let the creator inspect sources before saving. Preserve existing words, order, cover, caption and unrelated slides. The creator can supply missing context in a follow-up. Ordinary styling or literal copy must not start search.

Exercise direct chat and the recoverable request path with replayed provider responses. Include public events, heritage, science, and unfamiliar subjects across languages. Reject unrelated claims even with a real citation, unknown slide or evidence IDs, invented numbers, duplicate placements and unsupported sources. Ask for a distinguishing detail when multiple people, places or events fit. Keep private slide context and chat history out of the search query. Preserve attribution on save and show a warning if the text or source photo changes. Copying style must never copy a citation.

## Verification on 7 December 2026

The initial replay produced the exact “Research is needed before these explanations can be prepared” response with no edit. Both chat paths now use the same research step within the original execution claim. The public query goes to the existing grounded search service. The writer sees the returned evidence, slide observations and creator context. The existing claim reviewer checks the proposed lines before the server creates a staged draft. Each line retains its original wording, source asset, provider links and search attribution. The iPhone Sources sheet uses this data after reopening.

From the API directory, run the following against a migrated local test database.

- `pytest tests/evals/test_slide_research.py` exercises 11 slides, immediate and recoverable chat, English and Turkish, short follow-ups, citations, multi-slide styling and refusals.
- `pytest tests/routes/test_slide_post_research_postgres.py` exercises a request about ocean tides, the claimed request, a versioned save, reopening and a second edit. It checks that no change happens before save and that the next title does not inherit a citation.
- The iPhone simulator suite includes `SlidePostTests/testSlideResearchFollowsWordsThroughSaveAndNeverCopiesAsStyle`. It checks source URLs and attribution after a JSON round trip and flags changed wording or a changed photo.

These cases use synthetic media and replayed provider responses. The tests exercise the actual parser, source filter, review decision, compiler and storage. They do not measure live retrieval or model judgement. Unknown source domains remain subject to the shared institutional source policy. A release needs the updated API and worker, with a new iPhone build for the Sources sheet.
