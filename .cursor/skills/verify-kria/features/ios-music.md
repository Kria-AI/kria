# Music and song order

A creator who is making a montage can attach a song and answer which take plays where. The phone shows that as a song-order card. Cutting the picture onto detected beats is still a server analysis. The card appearing does not prove the beats.

## Sub-features

- `music-send` sends the fixture clips once Montage is chosen.
- `music-order` shows the song-order card (`song-order-card`) with the proposed take order.
- `music-editor` is the editor Sounds tool and the Your song row. This drive does not open them.
- `music-beats` is the worker moving a track from pending to ready or failed. This drive does not run it.

## How to get to it (user POV)

- Start a montage chat, attach a song when the server offers it, and send the clips.
- Read the order card and confirm or change the take order.
- Later, in the editor, open Sounds to hear the song and trim it.
- Beat marks show up only after the API has analyzed the song.

The offline stand-in is the chat fixture with `KRIA_CHAT_FIXTURE_MEDIA=1` and `KRIA_CHAT_SONG_ORDER=list`.

## Driving it with verify-kria

Preconditions:

- `ios-doctor` reports `doctor_ok=1`.
- This is the fixture card, not an uploaded audio file and not a worker.

- **Reach Montage.** `ios-drive music` opens a new chat and taps `format-montage`.
- **Send clips.** Wait for the button labeled Send clips. Shot `01-send-clips.png`. Tap it.
- **Order card.** Wait for `song-order-card`. Shot `02-song-order.png` shows the takes.
- **Proof.** `evidence/music/result.txt` has `verdict=passed` and a note that beat detection was not exercised. The video shows Send clips and the card that follows.

## Gotchas

- A passed card is not beat-sync. Beats are proven when a real track leaves `pending` and the editor or the track page shows the detected beats. That needs the API, a worker, and an audio file.
- `KRIA_CHAT_SONG_ORDER` unset means the fixture never returns this card. The drive sets `list`.
- Send clips is the accessibility label of `chat-send-message` when fixture media is attached and the composer is empty. With text in the composer the label is Send message and this step will not find Send clips.
- Song range (`song_range`) and the editor Your song trim are separate screens. This drive does not open them.
- The public web gallery `/music` is still absent. See [Music beat-sync (web)](./music-beat-sync.md).
