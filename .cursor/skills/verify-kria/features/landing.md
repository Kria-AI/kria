# Landing

The public home page introduces Kria and plays the hero reel. Privacy, terms, and iPhone support are separate public pages reached by URL.

## Sub-features

- `landing-open` shows the home page and its screen-reader title.
- `landing-play` starts the hero reel from the play control.
- `landing-pause` stops that reel from the pause control.
- `landing-privacy` shows the privacy policy.
- `landing-terms` shows the terms of service.
- `landing-support` shows the iPhone support page.

## How to get to it (user POV)

- Open the site root `/`.
- Open `/privacy`, `/terms`, or `/support` directly. The home page does not show the legal footer while follow-up sections are disabled.

## Driving it with verify-kria

Preconditions:

- `verify-kria doctor` reports `web_http=200` and `web_title=present`.
- Web-only mode is sufficient. The API is not on this path.

- **Open home.** Go to `/`. Run `bash .cursor/skills/verify-kria/scripts/verify-kria drive landing`. A heading named `Kria turns the moments in your camera roll into finished short-form videos.` is attached. The hero control settles so its name matches the video: `Pause hero reel` while the muted reel is already playing, or `Play hero reel` when autoplay did not start.
- **Pause.** When the control reads `Pause hero reel`, choose it. The name becomes `Play hero reel` and the hero `video` is paused. Evidence: `before-pause.png`, `after-pause.png`, and the matching `.aria.txt` files.
- **Play.** Choose `Play hero reel`. The name becomes `Pause hero reel` and the hero `video` is playing. Evidence: `after-play.png` and `after-play.aria.txt`. When autoplay never started, this step happens before the pause step and the before screenshot is `before-play.png`.
- **Privacy.** Open `/privacy`. The heading reads `Privacy Policy`. Evidence: `privacy.png`.
- **Terms.** Open `/terms`. The heading reads `Terms of Service`. Evidence: `terms.png`.
- **Support.** Open `/support`. The heading reads `Kria iPhone support`. Evidence: `support.png`.
- **Proof.** `evidence/landing/drive.log` contains `verdict=passed`, and `landing.webm` records the session.

## Gotchas

- `prefers-reduced-motion: reduce` sets the play control to `display: none`. The drive forces `no-preference`. A screenshot taken under reduced motion will not show the control, and that is not a failed play action.
- The H1 is visually clipped (`.srOnly`). Assert it through the accessibility tree. At scroll position 0 the wordmark is white on the reel, so the high-contrast name is on `/support` (`Kria iPhone support`), `/privacy`, and `/terms`.
- The muted reel autoplays. The first stable control is usually `Pause hero reel`. Clicking while the accessible name still says `Play hero reel` pauses the video instead of starting it. Wait until the name and `video.paused` agree.
- The hero is a sticky full-viewport frame inside a tall scroll region. A 1440×900 viewport shows the reel. A full-page screenshot is mostly the same frame repeated.
- There is no sign-in control on the public header. Creation does not start from this page.
