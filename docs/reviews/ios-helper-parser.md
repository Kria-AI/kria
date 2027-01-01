# Cold Swift parser replay for KRI-1534

The [PR orchestration test](https://github.com/Kria-AI/kria/actions/runs/53147723479/job/164580186286)
passed in 5.94 seconds on Ubuntu 26.04. The [main run](https://github.com/Kria-AI/kria/actions/runs/53154560141/job/164604995445)
failed the first positive assertion after 15.03 seconds. The selector treats
a timeout like an unverified method. The logs do not distinguish this from
a rejected parse, so the timing is suggestive rather than conclusive.

Reproduce the timeout from the repository root with Swift on PATH. The first
call simulates 16 seconds of compiler startup using the configured timeout.
The remaining calls use the real compiler. No simulator is required.

```sh
PYTHONPATH=scripts/ios:scripts/ios/tests python3 - <<'PY'
import subprocess, sys, unittest
from unittest.mock import patch
import swift_helper_scope as scope
from test_swift_helper_scope import SwiftHelperScope
run = subprocess.run
calls = 0
def cold(*args, **kwargs):
    global calls
    calls += 1
    if calls == 1:
        run([sys.executable, "-c", "import time; time.sleep(16)"],
            timeout=kwargs["timeout"], check=True)
    return run(*args, **kwargs)
with patch.object(scope.subprocess, "run", cold):
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SwiftHelperScope)
    result = unittest.TextTestRunner().run(suite)
print("parser invocations", calls)
sys.exit(not result.wasSuccessful())
PY
```

Before the change this failed the same assertion after 15.009 seconds.
With the fix it passed in 17.31 seconds with 18 compiler calls. The normal
three tests passed in 0.938 seconds. Rejected layouts, mixed files and
unverified input still take the full build. Failed parses are never cached.
