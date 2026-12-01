"""KRI-1709: generated scenes asked for, picked and made in the chat thread, through the real
routes on real Postgres.

Failure catalogue (written before the code; each row is a test below):

  F1  dark by default: flag off, creator not on the list, no maker registered, or a build below
      the protocol / without the `sceneSets` feature token: no route answers (404 or 426), nothing
      is written, the capability is false.
  F2  an old build never sees the event: it is left out of the thread read and the delta read
      even when another device caused it, and `scene_sets` is not public thread state.
  F3  nothing is spent before the creator picks: opening a set calls the proposer only, a
      generate on a row that was not picked is refused, a declined set makes nothing.
  F4  a double pick is one pick: the same answer again returns the set, a different answer after
      it is a 409 (also after the set is done), and a reordered answer is the same answer.
  F5  a duplicate open is one set: a second open of the same set id, racing or sequential, is the
      same ideas and does not call the proposer again; a racing duplicate that already proposed
      still writes one set.
  F6  a retry mid-making is the same attempt; a failed row retries alone with a NEW attempt id;
      a ready row, an unknown outcome and a row that is not failed are never made again.
  F7  a relaunch mid-making resumes: state read by fresh sessions is identical and repeating the
      generate route finds the same operation, with no second charge.
  F8  prompts: an empty edited prompt is the idea's own line, an oversized one is refused (422,
      never silently cut), an own prompt that is blank or too many rows is refused, and more
      scenes than the cap is refused.
  F9  an own prompt with no passage has no times and is made like any row (the maker places it).
  F10 a set whose proposer found nothing: the creator can still write their own, a server-opened
      set writes nothing.
  F11 undo: only a ready row can be undone, undoing twice undoes once, a failed undo leaves the
      row ready, and an undone row is never made again.
  F12 a creator's next turn is not rejected because scene progress moved the revision.
  F13 another creator's thread and unknown ids are a 404.
  F14 the server opens a set only in a quiet thread: no turn in flight, the creator has not
      spoken since the video, the video is still the newest, once per video.
  F15 a proposer that raises writes nothing and the same open can be tried again.
"""
