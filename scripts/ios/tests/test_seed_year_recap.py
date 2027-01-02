"""KRI-1991: CI seeds a new "Kria Recap QA" simulator with scripts/ios/seed-year-recap.py.

The seed script runs only on a Mac (simctl, ffmpeg), so these tests stand in a fake simctl.
Failure modes, written before the CI options (--create-like, --install, --receipt):
1. The new simulator has another device type or runtime than the one the app was built
   and tested for, so the UI tests cannot run on it or behave differently.
2. An existing "Kria Recap QA" (a developer's own QA library) is reused or replaced.
3. An unknown build simulator still creates a device.
4. The app is not installed before Photos access is granted, so the grant is lost.
5. A receipt is written although seeding failed, so CI would trust an empty library.
6. The receipt names another simulator than the one seeded, or counts no media.
7. Without the new options the script no longer seeds a booted simulator as before.
"""

import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "seed-year-recap.py"
spec = importlib.util.spec_from_file_location("seed_year_recap", SCRIPT)
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

NAME = "Kria Recap QA"
RUNTIME = "com.apple.CoreSimulator.SimRuntime.iOS-18-5"
TYPE = "com.apple.CoreSimulator.SimDeviceType.iPhone-16-Pro"


class FakeSimctl:
    """The `xcrun simctl` calls the seed script makes, against an in-memory inventory."""

    def __init__(self, devices, fail=None):
        self.devices = devices
        self.fail = fail
        self.calls = []

    def inventory(self, booted):
        runtimes = {}
        for device in self.devices:
            if booted and device["state"] != "Booted":
                continue
            runtimes.setdefault(device["runtime"], []).append(
                {key: value for key, value in device.items() if key != "runtime"}
            )
        return json.dumps({"devices": runtimes}).encode()

    def check_output(self, command, **_):
        assert command[:2] == ["xcrun", "simctl"], command
        self.calls.append(command[2:])
        if command[2:4] == ["list", "devices"]:
            return self.inventory("booted" in command)
        if command[2] == "create":
            name, kind, runtime = command[3:6]
            self.devices.append(
                {
                    "name": name,
                    "udid": "NEW-UDID",
                    "state": "Shutdown",
                    "deviceTypeIdentifier": kind,
                    "runtime": runtime,
                }
            )
            return b"NEW-UDID\n"
        raise AssertionError(f"unexpected simctl call {command}")

    def run(self, command, check=False, **_):
        assert command[:2] == ["xcrun", "simctl"], command
        self.calls.append(command[2:])
        if self.fail and command[2] == self.fail:
            raise subprocess.CalledProcessError(1, command)
        if command[2] == "bootstatus":
            next(d for d in self.devices if d["udid"] == command[3])["state"] = "Booted"
        return subprocess.CompletedProcess(command, 0)


def device(name, udid, state="Booted"):
    return {
        "name": name,
        "udid": udid,
        "state": state,
        "isAvailable": True,
        "deviceTypeIdentifier": TYPE,
        "runtime": RUNTIME,
    }


class SeedYearRecapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.receipt = Path(self.temp.name) / "receipt.json"

    def seed(self, devices, *args, fail=None):
        fake = FakeSimctl(devices, fail)

        def files(directory):
            for name in ("0.mov", "1.jpg", "kria-recap-test-marker.jpg"):
                (directory / name).write_bytes(b"x")

        def places(directory):
            (directory / "cities-2-0.jpg").write_bytes(b"x")

        with patch.object(seed.subprocess, "check_output", fake.check_output), patch.object(
            seed.subprocess, "run", fake.run
        ), patch.object(seed, "generate", files), patch.object(seed, "seed_places", places):
            seed.main(list(args))
        return fake

    def verbs(self, fake):
        return [call[0] for call in fake.calls if call[:2] != ["list", "devices"]]

    def test_a_new_simulator_like_the_build_one_is_installed_granted_seeded_then_receipted(
        self,
    ):  # 1, 4, 6
        fake = self.seed(
            [device("iPhone 16 Pro", "BUILD-UDID")],
            "--create-like",
            "BUILD-UDID",
            "--install",
            "/derived/Kria.app",
            "--receipt",
            str(self.receipt),
        )
        self.assertIn(["create", NAME, TYPE, RUNTIME], fake.calls)
        self.assertEqual(
            self.verbs(fake), ["create", "bootstatus", "install", "privacy", "addmedia"]
        )
        self.assertIn(["install", "NEW-UDID", "/derived/Kria.app"], fake.calls)
        self.assertIn(
            ["privacy", "NEW-UDID", "grant", "photos", "com.kria.app.dev"], fake.calls
        )
        added = next(call for call in fake.calls if call[0] == "addmedia")
        self.assertEqual(added[1], "NEW-UDID")
        self.assertEqual(
            json.loads(self.receipt.read_text()),
            {
                "name": NAME,
                "simulator": "NEW-UDID",
                "bundle": "com.kria.app.dev",
                "media": len(added) - 2,
            },
        )

    def test_an_existing_recap_simulator_is_never_reused_or_replaced(self):  # 2
        for state in ("Booted", "Shutdown"):
            with self.subTest(state=state):
                with self.assertRaisesRegex(SystemExit, "already exists"):
                    self.seed(
                        [device("iPhone 16 Pro", "BUILD-UDID"), device(NAME, "OWN", state)],
                        "--create-like",
                        "BUILD-UDID",
                        "--receipt",
                        str(self.receipt),
                    )
                self.assertFalse(self.receipt.exists())

    def test_an_unknown_build_simulator_creates_nothing(self):  # 3
        with self.assertRaisesRegex(SystemExit, "MISSING"):
            fake = FakeSimctl([device("iPhone 16 Pro", "BUILD-UDID")])
            with patch.object(seed.subprocess, "check_output", fake.check_output), patch.object(
                seed.subprocess, "run", fake.run
            ):
                seed.main(["--create-like", "MISSING"])
        self.assertNotIn("create", self.verbs(fake))

    def test_a_failed_seed_leaves_no_receipt(self):  # 5
        for step in ("privacy", "addmedia", "install"):
            with self.subTest(step=step), self.assertRaises(subprocess.CalledProcessError):
                self.seed(
                    [device("iPhone 16 Pro", "BUILD-UDID")],
                    "--create-like",
                    "BUILD-UDID",
                    "--install",
                    "/derived/Kria.app",
                    "--receipt",
                    str(self.receipt),
                    fail=step,
                )
            self.assertFalse(self.receipt.exists())

    def test_without_options_it_seeds_the_one_booted_recap_simulator(self):  # 7
        fake = self.seed([device(NAME, "OWN"), device("iPhone 16", "OTHER")])
        self.assertEqual(self.verbs(fake), ["privacy", "addmedia"])
        self.assertEqual(
            [call[1] for call in fake.calls if call[0] in ("privacy", "addmedia")],
            ["OWN", "OWN"],
        )
        with self.assertRaisesRegex(SystemExit, "Boot one clean simulator"):
            self.seed([device(NAME, "A"), device(NAME, "B")])
        with self.assertRaisesRegex(SystemExit, "Boot one clean simulator"):
            self.seed([device(NAME, "OWN", "Shutdown")])


if __name__ == "__main__":
    unittest.main()
