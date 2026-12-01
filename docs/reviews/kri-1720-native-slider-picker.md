# KRI-1720: Slider in the native picker

The iPhone format carousel builds its tiles from the creation capabilities
response. Production had Slider, the global iOS-only fence, the native fence,
and extended device slide export enabled. The global filter still removed
Slider even though the native app exports supported slides with its own
compositor rather than the phone video compiler.

The picker now advertises Slider to render-capable native clients and accepts
a Slider tap on a native-stamped thread. The Slider switch still wins, web
capabilities do not advertise Slider under the global cutover, and the existing
admission guard still refuses cloud generate and compose for native clients.

Route tests cover native capabilities, a native selection action, disabled
Slider and non-native capabilities. Existing admission tests exercise
native draft writes and refusal of cloud rendering; existing Slider route and
dispatch tests also ran. No live setting change, real iPhone export, or
production smoke test was part of local verification.

Release qualification also verifies that Slider is visible to the phone while
the generic video recipe dispatcher still refuses Slider jobs.
