# Editorial choices on iPhone

The pilot uses the creator brief, phone text renderer, split-screen timeline and Slider draft. No account is enrolled by default. Set `EDITORIAL_LAYOUTS_ENABLED=true` and set `EDITORIAL_LAYOUTS_USER_IDS` to a JSON array of admitted creator UUIDs on both API and worker. Use a native build at or above `EDITORIAL_LAYOUTS_PROTOCOL`. Keep the API and worker on matching code when disabling the pilot so saved layouts still render.

## What to try

* Give Kria a talking take with an exact opening title and automatic captions. Intro and captions have separate cards. A short title can carry one handwritten accent while the speaker’s words stay low and readable. A split favours an outline. An automatic talking take starts with Frequent when phone text styling is enabled on a supported build.
* Give Kria a montage with exact names for its shots. The labels have their own choice of italic index, handwritten margin note or small credit. Keep names verbatim. A typed font, colour or placement takes precedence over the suggested treatment.
* With two or three distinct videos of at least two seconds each, try the opening layout question. One at a time keeps the cut. The stacked choices use the first two or three sources for the first two seconds. A split already requested by the creator wins.
* In a photo Slider, open **Photo layout** on a slide or use the layout strip in the Kria sheet. Try **Let Kria choose**, two photos, three photos or photo and text. Use the panel selector to change sources and frame each panel independently. Selecting an image already in another panel swaps the two. Add text to a new layout to see the default type placement. Existing text stays editable and keeps its position.

## Rollout checks

* Chat choices need `KRIA_CHOICE_QUESTIONS_ENABLED` and phone rendering. Text choices need `PHONE_TEXT_STYLING_ENABLED`. Intro choices reuse the intro scene cohort, title look and informative text gates. The opening split needs verified `splitScreen`. Styled Slider text uses the existing rich text gate.
* Verify the card previews on local footage. Leave a style unanswered and check that approval is still possible. Change a caption style after generation and confirm that a retry preserves the saved decision.
* Save a photo layout and reopen it. Each source must remain an image slide in the same draft. Removing the last reference to a source clears the affected layout. Changing to a multi-photo layout replaces slide-level crop, fit and tilt. The photo picker warns before that change. Undo restores them.
* Run the backend suite with a scratch database and FFmpeg with drawtext. Include `tests/kria/test_editorial_layouts.py`, `tests/kria/test_choice_conflict_journey.py`, `tests/pipeline/test_slide_post_build.py` and `tests/tasks/test_slide_post_render.py`. On iPhone run `SlidePostOnDeviceRenderTests` and `SlidePostUITests/testLayoutSurvivesSavingAndReopeningThePanelEditor`.
* Turning the flag off stops new offers. Stored layouts remain readable. A client below the protocol floor must upgrade before it can save a post containing a layout.

## Around the speaker

With the pilot and `CAPTION_LEGIBILITY_ENABLED` on, choose **Around the speaker** on a single talking take with automatic captions. A saved position takes priority. Kria considers placing a whole phrase above or beside the speaker when the sampled frames leave room. It checks faces and titles, leaves full-screen pictures to the picture placement pass and keeps the original positions if samples are unavailable. It leaves at least five seconds between the starts of accents. The normal caption lane remains the default.

Confirm that the same cue IDs, words and timing survive a recompile with the stored line positions. Try a long phrase, a high title, a busy room and a fixed placement. The effect uses existing per-line overrides. It does not scatter simultaneous words across the screen.

## Scattered speech captions

For an existing Talking or Voiceover edit, tap **Frequent** again to refresh the timing. The editor can build staggered groups from timed speech even when the edit has no saved positions. Centered captions alternate between upper and lower bands, with at least five seconds of ordinary speech between groups. The editor measures the chosen font and skips overlapping text, pictures and motion scenes. This local pass has no face samples. Check the speaker's face when reviewing an older edit.

Try a line longer than two seconds with a fast ending. The short words should stay together. Switch to Sentence and back, then save and reopen. Check that the same words build in the same positions, that a manually styled line stays put and that the timeline keeps its original speech boundaries.

Choose **Selective emphasis** to keep regular captions in the usual lane for most of the take. Kria ranks timed lists, figures, recurring names and repeated closing words. A highlight can build into a compact group of three or four lines. Kria brings in the spoken lead-in when it fits within four seconds, keeps a figure beside its unit and checks that the whole group clears faces and titles. Without room for the group, it keeps sequential captions. It leaves at least 3.5 seconds between accents and aims for at most five per minute, rounded to whole moments. A clip without strong candidates stays regular. These are transcript cues for editorial emphasis, not a factual interpretation of the speech.

Between highlights, **Selective emphasis** keeps the regular caption position for extra word-by-word passages. In **Captions → Display**, choose **Sentence**, **Word**, **Alternating**, **Steady** or **Frequent**. Alternating uses spaced word runs and line builds. Steady adds runs with half a second of clearance. Frequent uses all remaining clearly timed runs, including ones next to highlights. The three rhythms preserve the same measured highlights. Speech needs word timings to offer the mixed choices. Switching to Sentence rejoins the automatic word runs and parks the group positions for reuse.

New automatic Talking and Voiceover captions start on Frequent with phone text styling enabled on supported builds, independently of the optional cards. In Voiceover, check both a direct recording and a chat-created edit. Use the arrows or swipe to reveal all five choices. Browsing leaves the selection unchanged. Switch to Steady, save, and reopen. The timing of the narration, clip order and audio mix should stay the same. An explicit Sentence or Word selection takes priority over the default. The legibility pass controls spatial highlights. Saved jobs, explicit choices, translations and split screens keep their existing treatment. Each single word needs at least 195 ms on screen. A fast lead-in can stay together while the end of the phrase appears one word at a time. Missing or inconsistent times, translated or hidden lines and explicit style requests keep their existing treatment. Each word stays editable. If edited words would touch, the row plays sequentially. The dedicated **Word by Word** mode remains separate.

The same pilot offers three looks that vary placement throughout a single talking take with timed words. **Scattered words** alternates sides and sizes. **Stepped lines** builds a diagonal stack in soft yellow. **Big emphasis** pairs two serif phrases at different sizes. A line can stay visible until its group of two or three finishes. Each phrase keeps its own speech start and editable timeline entry.

Try a spoken list, a number and a long pause. Check that the words appear in order, avoid the speaker and clear before the next thought. With missing word timings or no safe space, the captions play sequentially. Save and reopen the edit, move one phrase onto another and check that they stop displaying together. Switching to word highlighting or a second language also disables simultaneous phrases.

## Event recaps

Ask for on-screen copy about an identifiable public event. Name the participants or the competition, and say when in your own words ("last week", "geçen hafta"), or let the footage's capture date say it. Kria reads those against today and the footage, so it never asks for the exact date; when the search finds no such event, Kria says the sources could not be confirmed before approval. Specify the fan perspective if it matters. Check the research preview before approval. A single edited upload can supply multiple timed observations. Crowd reactions can carry context without being evidence of the precise play. A request for literal text or a transcript alone should not trigger search.

Use the informative text design gates for the running guide. Compare the opening, busiest shot and final line during replay. Confirm the result is scoped to its competition and that no creator-authored title or timing has been replaced.
