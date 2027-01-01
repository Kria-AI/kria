# CI selection and API workload, 31 December 2026

The goal is 90% less time from a PR update to the last required result.
The two latest green runs at the start of the investigation took
[19 min 1 s](https://github.com/Kria-AI/kria/actions/runs/52948074320)
and [23 min 38 s](https://github.com/Kria-AI/kria/actions/runs/52948226012)
from workflow creation to its last update. Neither ran a Mac. These are
examples of the wait, not a paired comparison or a native baseline.

## Test discovery

The selector previously resolved every API test marker on import, even in a
gate reading completed job results. Routing needs the manifest. The registry
check and execution still read the markers. The offline batch now builds one
index for its selected and excluded steps. Each file uses one syntax tree walk
for imports, calls and marker references.

Run the following from each revision with the same API test tree. Each command
starts a fresh Python process. Compare stdout byte for byte before comparing
wall time. The first command prints every journey ID, path list and native
requirement. The second prints the ordered batch for all journeys.

```sh
python3 -c 'import runpy; s=runpy.run_path("scripts/ci/select-tests.py"); print([(j["id"],j["paths"],j["needs_native"]) for j in s["JOURNEYS"]])'
PYTHONPATH=scripts/ci python3 -c 'import journey_registry as j;print(j.offline_batch_files([r["id"] for r in j.manifest_rows()]))'
```

I alternated the order of the base (64aecd53ba) and candidate on the same
Mac five times with Python 3.14. Other local jobs were active, so absolute
times varied. Each pair produced identical stdout for both commands.
The batch contained 137 files. These times include Python startup and exclude
runner acquisition, checkout, compilation and test execution.

| Command | Base seconds | Candidate seconds | Median reduction |
| --- | --- | --- | --- |
| Read selection policy | 2.739, 2.656, 3.333, 2.255, 1.714 | 0.065, 0.067, 0.051, 0.08, 0.053 | 97.6% |
| Resolve all offline files | 29.445, 40.967, 36.334, 32.079, 27.305 | 1.563, 1.685, 1.302, 1.857, 1.529 | 95.1% |

## API distribution

[KRI-1668](https://linear.app/kria/issue/KRI-1668) describes a single worker
holding up an entire shard. The default weight of 0.5 s hid a file that took
721.4 s at the median. Updating weights alone left that file on one worker.
Two independent parameter groups now run as separate files, with the same
autouse fixtures, parameter IDs and assertions. The six shards, worker mode,
timeouts, database isolation, skip checks and failure policy are unchanged.

The weights use JUnit file totals from runs 52857281332, 52900951885,
52933287503, 52945201537 and 52948074320. The two moved groups were counted
under their new filenames before taking medians. The next normal refresh
can use scripts/ci/api-test-timings.py directly.

For a separate check, replay the recorded setup, call and teardown times from
run 52948226012 against both partitions. Assign each file in path order to
the least busy of four workers on its shard. The longest simulated worker
went from 959 to 649 seconds. This estimate ignores startup, CPU contention
and runner queues. Two of the five runs used to set weights were slower in
the simulation. Only hosted runs can establish the effect on merge time.

## Coverage

The reduced checkouts ran the lint, API, journey and iPhone gates with success
and failure inputs. All seven pairs accepted success and rejected the failed
dependency, including editor and scheduled UI shard counts. The journey gate
keeps the Swift UI test tree to reconstruct those counts.

The old and new selectors produced identical output for the nine code and
workflow files in this change, including 244 journey IDs. Local checks passed
all 536 CI self-tests and 15 iOS workflow policy tests. Pytest collected the
same 799 KRI-1950 test names and parameter IDs before and after the split.

```sh
python3 -m unittest discover -s scripts/ci -p 'test_*.py' -v
python3 -m unittest discover -s scripts/ios/tests -p test_workflow_policy.py
make check-test-registries
```
