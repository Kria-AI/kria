#!/usr/bin/env python3
"""Build the OTA install page, manifest, and QR code, then upload to GCS.

Hosting choice: a dedicated GCS bucket with unguessable object prefixes.
GitHub Release assets redirect and often serve the wrong Content-Type, so
itms-services cannot fetch them. The production user-media bucket is not used.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import plistlib
import secrets
import sys
from pathlib import Path
from urllib.parse import quote

BUNDLE_ID = "com.emirerben.kria"
IPA_NAME = "Kria.ipa"
MANIFEST_NAME = "manifest.plist"
PAGE_NAME = "index.html"
QR_NAME = "qr.png"

CONTENT_TYPES = {
    IPA_NAME: "application/octet-stream",
    MANIFEST_NAME: "text/xml",
    PAGE_NAME: "text/html; charset=utf-8",
    QR_NAME: "image/png",
}


def public_base_url(bucket: str, prefix: str, override: str = "") -> str:
    if override.strip():
        return f"{override.rstrip('/')}/{prefix.strip('/')}"
    return f"https://storage.googleapis.com/{bucket}/{prefix.strip('/')}"


def new_prefix() -> str:
    return f"ota/{secrets.token_urlsafe(24)}"


def write_manifest(
    path: Path,
    *,
    ipa_url: str,
    bundle_id: str,
    bundle_version: str,
    title: str,
) -> None:
    payload = {
        "items": [
            {
                "assets": [
                    {
                        "kind": "software-package",
                        "url": ipa_url,
                    }
                ],
                "metadata": {
                    "bundle-identifier": bundle_id,
                    "bundle-version": bundle_version,
                    "kind": "software",
                    "title": title,
                },
            }
        ]
    }
    path.write_bytes(plistlib.dumps(payload))


def install_url(manifest_url: str) -> str:
    return "itms-services://?action=download-manifest&url=" + quote(manifest_url, safe="")


def write_install_page(
    path: Path,
    *,
    title: str,
    note: str,
    sha: str,
    build_number: str,
    install_href: str,
    qr_src: str,
) -> None:
    safe_title = html.escape(title)
    safe_note = html.escape(note) if note else ""
    safe_sha = html.escape(sha)
    safe_build = html.escape(build_number)
    note_html = f"<p class='note'>{safe_note}</p>" if safe_note else ""
    path.write_text(
        f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{safe_title}</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      margin: 0;
      padding: 32px 20px 48px;
      background: #0f1419;
      color: #f4f7fb;
    }}
    main {{ max-width: 420px; margin: 0 auto; }}
    h1 {{ font-size: 28px; margin: 0 0 8px; }}
    p {{ line-height: 1.45; color: #c5d0dc; }}
    .note {{ color: #f4f7fb; }}
    a.install {{
      display: block;
      text-align: center;
      background: #9bcaff;
      color: #102033;
      text-decoration: none;
      font-weight: 700;
      font-size: 20px;
      padding: 16px 18px;
      border-radius: 14px;
      margin: 24px 0;
    }}
    img.qr {{
      display: block;
      width: 220px;
      height: 220px;
      margin: 12px auto 0;
      background: #fff;
      padding: 10px;
      border-radius: 12px;
    }}
    .meta {{ font-size: 13px; color: #8b9aab; }}
  </style>
</head>
<body>
  <main>
    <h1>{safe_title}</h1>
    {note_html}
    <p>Open this page in Safari on the registered iPhone, then tap Install.</p>
    <a class="install" href="{html.escape(install_href, quote=True)}">Install {safe_title}</a>
    <img class="qr" src="{html.escape(qr_src, quote=True)}" alt="QR code for this install page">
    <p class="meta">Commit {safe_sha}<br>Build {safe_build}</p>
  </main>
</body>
</html>
""",
        encoding="utf-8",
    )


def write_qr(path: Path, url: str) -> None:
    try:
        import qrcode
    except ImportError as error:
        raise SystemExit(
            "qrcode is required to generate the install QR. "
            "pip install 'qrcode[pil]'"
        ) from error
    image = qrcode.make(url)
    image.save(path)


def comment_markdown(
    *,
    title: str,
    page_url: str,
    qr_url: str,
    sha: str,
    note: str,
    run_url: str,
) -> str:
    note_line = f"\nNote: {note}\n" if note else "\n"
    return (
        f"**{title}** is ready to install over the air.\n"
        f"{note_line}"
        f"Install: {page_url}\n\n"
        f"![QR code for {title}]({qr_url})\n\n"
        f"Commit `{sha}` · [build log]({run_url})\n"
    )


def upload_directory(bucket_name: str, prefix: str, directory: Path) -> None:
    from google.cloud import storage

    client = storage.Client()
    bucket = client.bucket(bucket_name)
    for name, content_type in CONTENT_TYPES.items():
        local = directory / name
        if not local.is_file():
            raise FileNotFoundError(local)
        blob = bucket.blob(f"{prefix.strip('/')}/{name}")
        blob.cache_control = "no-cache"
        blob.upload_from_filename(str(local), content_type=content_type)
        try:
            blob.make_public()
        except Exception:
            # Uniform bucket-level access ignores object ACLs. The bucket
            # must already grant allUsers objectViewer; unguessable prefixes
            # are the access control.
            pass


def prepare_artifacts(
    directory: Path,
    *,
    ipa_path: Path,
    title: str,
    note: str,
    sha: str,
    build_number: str,
    bundle_id: str,
    page_url: str,
    manifest_url: str,
    ipa_url: str,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    target_ipa = directory / IPA_NAME
    if ipa_path.resolve() != target_ipa.resolve():
        target_ipa.write_bytes(ipa_path.read_bytes())
    write_manifest(
        directory / MANIFEST_NAME,
        ipa_url=ipa_url,
        bundle_id=bundle_id,
        bundle_version=build_number,
        title=title,
    )
    write_install_page(
        directory / PAGE_NAME,
        title=title,
        note=note,
        sha=sha,
        build_number=build_number,
        install_href=install_url(manifest_url),
        qr_src=QR_NAME,
    )
    write_qr(directory / QR_NAME, page_url)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ipa", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--title", required=True)
    parser.add_argument("--note", default="")
    parser.add_argument("--sha", required=True)
    parser.add_argument("--build-number", required=True)
    parser.add_argument("--bundle-id", default=BUNDLE_ID)
    parser.add_argument("--bucket", default=os.environ.get("OTA_GCS_BUCKET", ""))
    parser.add_argument("--public-base-url", default=os.environ.get("OTA_PUBLIC_BASE_URL", ""))
    parser.add_argument("--prefix", default="")
    parser.add_argument("--upload", action="store_true")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--comment-file", type=Path)
    parser.add_argument("--summary-file", type=Path)
    args = parser.parse_args(argv)

    if not args.ipa.is_file():
        print(f"IPA not found: {args.ipa}", file=sys.stderr)
        return 2

    prefix = args.prefix.strip() or new_prefix()
    if args.upload and not args.bucket.strip() and not args.public_base_url.strip():
        print("OTA_GCS_BUCKET must be set to upload an OTA build", file=sys.stderr)
        return 2

    base = public_base_url(args.bucket or "local", prefix, args.public_base_url)
    page_url = f"{base}/{PAGE_NAME}"
    manifest_url = f"{base}/{MANIFEST_NAME}"
    ipa_url = f"{base}/{IPA_NAME}"
    qr_url = f"{base}/{QR_NAME}"

    prepare_artifacts(
        args.out,
        ipa_path=args.ipa,
        title=args.title,
        note=args.note,
        sha=args.sha,
        build_number=args.build_number,
        bundle_id=args.bundle_id,
        page_url=page_url,
        manifest_url=manifest_url,
        ipa_url=ipa_url,
    )

    if args.upload:
        upload_directory(args.bucket, prefix, args.out)

    markdown = comment_markdown(
        title=args.title,
        page_url=page_url,
        qr_url=qr_url,
        sha=args.sha,
        note=args.note,
        run_url=args.run_url,
    )
    if args.comment_file:
        args.comment_file.write_text(markdown, encoding="utf-8")
    if args.summary_file:
        args.summary_file.write_text(markdown, encoding="utf-8")

    print(
        json.dumps(
            {
                "prefix": prefix,
                "page_url": page_url,
                "manifest_url": manifest_url,
                "ipa_url": ipa_url,
                "qr_url": qr_url,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
