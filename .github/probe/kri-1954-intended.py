"""Temporary probe (never merged): is every failed run in this xcodebuild log the failure #2988 fixes?"""
import re
import sys

BOX = "width: the box is the title as the edit draws it, not as large as the fingers went"
WARNING = "a title pinched inside the safe area must clear the warning"
TEST = "testASecondPinchBeforeTheRedrawStartsFromTheTitleAsTheEditDrawsIt"

log, count = open(sys.argv[1], errors="replace").read(), int(sys.argv[2])
runs = re.split(r"^Test Case '-\[[^\n]*" + TEST + r"\]' started.*$", log, flags=re.M)[1:]
good = len(runs) == count
print(f"{len(runs)} runs started, wanted {count}")
for number, run in enumerate(runs, 1):
    errors = re.findall(r"^\S*?([^/\s]+\.swift:\d+): error: -\[KriaUITests[^\]]*\] : (.*)$", run, flags=re.M)
    first = bool(errors) and BOX in errors[0][1]
    warned = any(WARNING in message for _, message in errors)
    good = good and first and warned
    print(f"- run {number}: {len(errors)} errors; first is the oversized box: {first}; false warning: {warned}")
    for place, message in errors:
        print(f"    {place} {message[:230]}")
print("INTENDED failure in every run" if good else "NOT the intended failure in every run")
sys.exit(0 if good else 1)
