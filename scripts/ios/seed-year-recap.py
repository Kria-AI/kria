"""Seed an empty, booted 'Kria Recap QA' simulator for the two YearRecap journey tests.

Install Kria Debug first. Run once per empty simulator. Requires Pillow and ffmpeg.
No real gallery or account is used. Run the Kria scheme with parallel testing
disabled and only KriaTests/YearRecapJourneyTests and KriaUITests/YearRecapUITests.
"""

import json
import random
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageDraw


def generate(directory: Path) -> None:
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


def main() -> None:
    simctl = ["xcrun", "simctl"]
    inventory = json.loads(
        subprocess.check_output([*simctl, "list", "devices", "booted", "-j"])
    )
    devices = [
        device["udid"]
        for runtime in inventory["devices"].values()
        for device in runtime
        if device["name"] == "Kria Recap QA"
    ]
    if len(devices) != 1:
        raise SystemExit("Boot one clean simulator named Kria Recap QA.")
    device = devices[0]
    subprocess.run(
        [*simctl, "privacy", device, "grant", "photos", "com.kria.app.dev"], check=True
    )
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        generate(directory)
        seed_places(directory)
        subprocess.run(
            [*simctl, "addmedia", device, *sorted(directory.iterdir())], check=True
        )


if __name__ == "__main__":
    main()
