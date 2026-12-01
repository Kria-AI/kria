# KRI-1712: venue text in the native montage recipe

This stacks on the chat routing fix. Typed name and city facts survived chat but
never became an on-screen text layer; creation text composition was left to
guess at the second card.

The worker binds names only when both appear in the original frozen creator
message history. It uses the title's compiled timing and a timed pin for the
next card. The composer still verifies exact wording. An extra check rejects a
composed proposal that places the venue before the actual opening title ends.

The offline worker regression builds a native phone recipe with exactly the
opening hook and the following venue/city. The base worker does not publish the
recipe with the recorded no-op composer. Controls preserve explicit timing,
reject contradictory timing, and do not accept a place derived only from the
model's brief. The provider was stubbed, the DB was test-only, and no iPhone
export, hosted CI, rollout or existing project repair is verified.

```sh
pytest -q tests/tasks/test_unified_montage_dispatch.py tests/kria/test_assos_request_to_recipe.py
```
