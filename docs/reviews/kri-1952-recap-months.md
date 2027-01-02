# KRI-1952 · Missing months in Year Recap

A creator reported a sparse 2026 recap starting in June. The request was to use as much good content as possible across every month and test a fresh gallery through export in under a minute.

## Failure modes and controls

- Change only the availability of coordinates across otherwise comparable months. A blanket rule activated when more than a third of the library had coordinates. It could reject every ordinary session without a location. Location can support an event name, but a missing location cannot veto a shot.
- A global sample cap can let large events crowd out quieter months. Reserve monthly candidates within the original first-pass limit. A small month can contribute multiple distinct moments. Keep the utility, distraction and visual similarity checks.
- A thumbnail can be readable when its original is not. Fail all initial imports on a synthetic library. A successful draft must use different material from the same months, with matching editor sources and local counts after reopening.
- Drop the only featured clip. The two surviving shots must play without its title. An incomplete opening must not hide usable shots.
- A replacement must stay inside the permitted library and cannot expand a handpicked list or a revision. Reopening a saved edit must preserve its clip identities, framing and animation.

## How to reproduce

Use the [seeded simulator procedure](../runbooks/year-recap.md#verify-with-a-synthetic-library). Run the YearRecapJourneyTests and YearRecapUITests suites on the named simulator with Photos access. A skipped Photos test is not evidence of recovery. The controlled test uses synthetic captures, not the reporting creator's gallery.

The actual cause on another person's phone cannot be inferred from the controlled reproduction. Limited Photos access, incorrect creation dates and cloud-only originals can leave a month without usable local media. Timing on one device does not guarantee a deadline on every phone.
