# KRI-1754 request and acceptance

Request, in the owner's words:

> "Make and place all should first generate all the options, and then the user should select the ones they want, and then it should place all of them that are selected."

Acceptance:

1. One action makes every planned picture. Nothing is added to the edit by that action.
2. The creator sees the made pictures and picks the ones wanted. Nothing is picked by default. One tap picks all.
3. Placing adds exactly the picked rows, as one document change. One undo takes all of them back.
4. A picture that could not be made can be retried.
5. A made picture is never generated a second time: not on retry, not after placing some of the set, not after the panel is closed and opened again.
6. A pick never exceeds the 20 visuals an edit holds. A plan made for an earlier edit places nothing.

Wrong results this must exclude: placing an unpicked picture or text, placing on the make step, and a partial placement when one picked picture cannot be added.

The checks use offline fixtures and stubbed requests. They say nothing about the quality of live image generation.
