# Sign in

Sign in is the first screen of a freshly installed Kria app. A creator continues with Apple, Google, or email, agrees to share footage with Kria's AI providers, and only then reaches the workspace.

## Sub-features

- `sign-in-providers` shows Sign in with Apple (when the build includes it), Continue with Google, and Sign in with email.
- `sign-in-email` opens the email sheet, accepts an address, and Cancel returns to the providers.
- `sign-in-local` is the Debug "Continue with local account" button. It tries to store a local session and does not call the API. On an unsigned simulator build the Keychain write fails.
- `sign-in-consent` asks the creator to agree before any AI editing starts. It appears only after that Keychain write succeeds.

## How to get to it (user POV)

- Install the app and open it while signed out.
- On the providers screen, choose Sign in with email, then Cancel.
- On a Debug build, choose Continue with local account.
- When the Keychain accepts the session, agree to the data-sharing toggle, then choose Agree and continue. On the unsigned simulator build this step does not appear.

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1` for this run.
- The installed build is Debug with `DEV_AUTH` (the Development configuration). Release builds hide Continue with local account.
- `ios-drive sign-in` reinstalls the app so a previous local session is gone.

- **Open sign in.** Launch with no test flag. The helper waits for `signin.google`. Shot `01-sign-in.png` shows the Kria wordmark and Continue with Google.
- **Type an email.** Choose Sign in with email (`signin.email`). Type `verify-kria@example.com` into `signin.email.field`. Shot `02-email-typed.png` shows that address. Choose `signin.email.cancel`. Shot `03-providers.png` shows Continue with Google again. Do not submit the email sheet. Submit calls `auth/mobile/reviewer-login` and needs a reviewer account. Google and Apple use `auth/mobile/exchange`.
- **Local session.** Choose `signin.local`. On this build, wait until the screen says "Secure sign-in storage is unavailable." Shot `04-keychain-blocked.png`.
- **Consent, when the Keychain write works.** The AI consent screen is `ai-consent-toggle`, then `ai-consent-continue`. After that, the workspace says it could not open, or "Start your first video." This drive does not reach those screens.
- **Proof.** `evidence/sign-in/result.txt` has `verdict=blocked`. Shots `01` through `04` exist, and `journey.mp4` shows the taps. `verdict=blocked` means the providers and the email sheet were driven and the local account stopped at the Keychain error. It does not mean consent or a workspace was opened.

## Gotchas

- Continue with Google and Sign in with Apple need a signed-in provider account and a reachable API (`MOBILE_GOOGLE_CLIENT_IDS` must allow the dev client). This drive does not complete those buttons.
- Continue with local account exists only on Debug builds compiled with `DEV_AUTH`. A Live Development or Release build will not show `signin.local`.
- The local session is a Keychain item (`KeychainTokenStore` in `src/apps/ios/Kria/Core/Services.swift`). `CODE_SIGNING_ALLOWED=NO` leaves the simulator app unsigned, and `SecItemAdd` fails. The button stays on Sign in and shows "Secure sign-in storage is unavailable." Re-signing with entitlements, `get-task-allow`, or the Mac's existing `com.kria.app.dev` development profile makes launchd reject the spawn (POSIX 163). Consent stays unreachable until a signature both launches and can write the Keychain.
- "Your workspace couldn’t open." is the workspace copy when nothing is listening on port 8000, after consent. This drive does not get there. Do not treat the Keychain sentence as a created project.
