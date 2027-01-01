"""Seed an empty, booted 'Kria Recap QA' simulator for the two YearRecap journey tests.

Install Kria Debug first. Run once per empty simulator. Requires Pillow and ffmpeg.
No real gallery or account is used. Run the Kria scheme with parallel testing
disabled and only KriaTests/YearRecapJourneyTests and KriaUITests/YearRecapUITests.

CI (KRI-1991) passes --create-like <the build's simulator> to make that simulator
first, --install <Kria.app> to install the app before Photos access is granted,
and --receipt <path> for the record journey-gate.py verify-tests requires.
"""

import argparse
import json
import random
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# YearRecapUITests and YearRecapJourneyTests skip on any other simulator.
SIMULATOR = "Kria Recap QA"
BUNDLE = "com.kria.app.dev"
SIMCTL = ["xcrun", "simctl"]


def generate(directory: Path) -> None:
    from PIL import Image, ImageDraw

    for i in range(24):
        captured = datetime(2026, 3 + i // 8, 1 + (i % 8) // 4, 12, i % 8, tzinfo=UTC)
        if i % 4 == 0:
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=640x360:r=30:d=3",
                    "-vf",
                    f"hue=h={i * 11}",
                    "-metadata",
                    f"creation_time={captured.isoformat()}",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    directory / f"{i}.mov",
                ],
                check=True,
            )
            continue
        rng = random.Random(i)
        w, h = (640, 400) if i % 8 < 5 else (400, 640)
        image = Image.new("RGB", (w, h), (100 + i * 4, 170, 233))
        draw = ImageDraw.Draw(image)
        for _ in range(9):
            x, y = rng.randint(0, w), rng.randint(0, h)
            fill = tuple(rng.randint(20, 235) for _ in range(3))
            draw.ellipse((x - 120, y - 120, x + 120, y + 120), fill=fill)
        stamp = captured.strftime("%Y:%m:%d %H:%M:%S")
        exif = Image.Exif()
        exif[306] = stamp
        exif[34665] = {36867: stamp, 36868: stamp}
        image.save(directory / f"{i}.jpg", exif=exif)
    portrait(directory)
    # A second import of the same photo must not produce a second placement.
    shutil.copyfile(directory / "1.jpg", directory / "kria-recap-test-marker.jpg")


def portrait(directory: Path) -> None:
    # Same day as the two landscape stills in the mixed-orientation journey.
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            "testsrc2=s=360x640:r=30:d=3", "-metadata",
            "creation_time=2026-03-01T12:01:30Z", "-c:v", "libx264",
            "-preset", "fast", directory / "portrait.mov",
        ],
        check=True,
    )


def seed_places(directory: Path) -> None:
    """A different year and unrelated destinations for the Turkish chat replay."""
    from PIL import Image, ImageDraw

    for month, latitude, longitude in [(2,52.52,13.41),(4,38.42,27.14),(5,38.42,27.14),(9,59.91,10.75)]:
        for n in range(15):
            rng = random.Random(month*100 + n)
            image = Image.new("RGB", (640,400), (74,147,206))
            draw = ImageDraw.Draw(image)
            for _ in range(15):
                x,y=rng.randrange(640),rng.randrange(400)
                rgb = tuple(rng.randint(10,235) for _ in range(3))
                draw.ellipse((x-70,y-60,x+70,y+60),fill=rgb)
            captured = datetime(2024,month,12,12,n*3,tzinfo=UTC)
            stamp = captured.strftime("%Y:%m:%d %H:%M:%S")
            exif = Image.Exif()
            exif[306]=stamp
            exif[34665]={36867:stamp,36868:stamp}
            def dms(value: float) -> tuple[int,int,int]:
                return (int(value),int((value%1)*60),round(((value*60)%1)*60))
            exif[34853] = {1:"N",2:dms(latitude),3:"E",4:dms(longitude)}
            image.save(directory / f"cities-{month}-{n}.jpg",exif=exif)


def devices(booted: bool = False) -> list[dict]:
    """Every simulator with its runtime, as `simctl list devices` reports them."""
    command = [*SIMCTL, "list", "devices", *(["booted"] if booted else []), "-j"]
    inventory = json.loads(subprocess.check_output(command))
    return [
        {**device, "runtime": runtime}
        for runtime, listed in inventory["devices"].items()
        for device in listed
    ]


def create_like(udid: str) -> None:
    """Create and boot a new SIMULATOR with the device type and runtime of `udid`.

    An existing SIMULATOR may be someone's own QA library, so it is never reused
    or replaced: delete it yourself, or seed it without --create-like."""
    known = devices()
    if any(device["name"] == SIMULATOR for device in known):
        raise SystemExit(
            f"A simulator named {SIMULATOR} already exists; delete it or seed it "
            "without --create-like."
        )
    base = next((device for device in known if device["udid"] == udid), None)
    if base is None:
        raise SystemExit(f"No simulator {udid} to copy the device type and runtime from.")
    created = subprocess.check_output(
        [*SIMCTL, "create", SIMULATOR, base["deviceTypeIdentifier"], base["runtime"]]
    )
    subprocess.run([*SIMCTL, "bootstatus", created.decode().strip(), "-b"], check=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--create-like", metavar="UDID")
    parser.add_argument("--install", metavar="APP", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    if args.create_like:
        create_like(args.create_like)
    booted = [device["udid"] for device in devices(booted=True) if device["name"] == SIMULATOR]
    if len(booted) != 1:
        raise SystemExit(f"Boot one clean simulator named {SIMULATOR}.")
    device = booted[0]
    if args.install:
        subprocess.run([*SIMCTL, "install", device, str(args.install)], check=True)
    subprocess.run([*SIMCTL, "privacy", device, "grant", "photos", BUNDLE], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        generate(directory)
        seed_places(directory)
        media = sorted(directory.iterdir())
        subprocess.run([*SIMCTL, "addmedia", device, *media], check=True)
    if args.receipt:
        # Written only after every step above succeeded; verify-tests reads it.
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt = {"name": SIMULATOR, "simulator": device, "bundle": BUNDLE, "media": len(media)}
        args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
