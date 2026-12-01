# KRI-1720: Let Slider AI submit through iPhone-only admission

A new iPhone Slider could open the editor but recoverable AI requests were
classified as server renders before the route ran. The live flags enabled
Slider AI and its recovery path. The reported project had no persisted
request receipt, so read-only recovery could not produce a result.

Allow the exact submit and valid request cancellation paths while leaving
ownership and idempotency checks in their existing routes. Do not allow
server generate, compose, or unknown sub-routes. The receipt GET remains read-only.

The admission test reproduced four 422s before the fix, covering both device-only
modes. An HTTP replay with a counted stand-in for the paid call verifies that
native submit, receipt observation, and duplicate submit return one result
without repeating the paid work. The selected route and service suite passed
123 tests. No production AI call or phone export was run. An old rejected
submission with no receipt cannot be recovered by observing its old ID.
