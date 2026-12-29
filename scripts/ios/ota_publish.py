#!/usr/bin/env python3
"""Build the OTA install page, manifest, and QR code, then upload to a private bucket.

Hosting choice: a dedicated private GCS bucket. Objects are never public.
Each download uses a V4 signed HTTPS URL that expires. GitHub Release assets
redirect and often serve the wrong Content-Type, so itms-services cannot fetch
them. The production user-media bucket is not used.

Install links are posted only to OTA_NOTIFY_WEBHOOK. This repository is public,
and an ad-hoc IPA contains the provisioning profile with registered device UDIDs.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import plistlib
import secrets
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

BUNDLE_ID = "com.emirerben.kria"
IPA_NAME = "Kria.ipa"
MANIFEST_NAME = "manifest.plist"
PAGE_NAME = "index.html"
QR_NAME = "qr.png"
SIGNED_URL_TTL = timedelta(hours=24)

CONTENT_TYPES = {
    IPA_NAME: "application/octet-stream",
    MANIFEST_NAME: "text/xml",
    PAGE_NAME: "text/html; charset=utf-8",
    QR_NAME: "image/png",
}


def require_https_url(url: str, *, what: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{what} must be an HTTPS URL")
    return url.strip()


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


def qr_data_uri(path: Path) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def public_status_markdown(
    *,
    title: str,
    sha: str,
    note: str,
    run_url: str,
    expires_at: str,
) -> str:
    note_line = f"\nNote: {note}\n" if note else "\n"
    return (
        f"**{title}** is ready to install over the air.\n"
        f"{note_line}"
        f"The install link expires at `{expires_at}` and was sent to the private "
        f"notify webhook. It is not posted here because this repository is public.\n\n"
        f"Commit `{sha}` · [build log]({run_url})\n"
    )


def webhook_payload(
    *,
    title: str,
    page_url: str,
    sha: str,
    note: str,
    run_url: str,
    expires_at: str,
) -> dict[str, str]:
    note_bit = f" ({note})" if note else ""
    return {
        "text": (
            f"{title}{note_bit} is ready to install: {page_url}\n"
            f"Expires {expires_at}. Commit {sha}. {run_url}"
        ),
        "title": title,
        "page_url": page_url,
        "sha": sha,
        "note": note,
        "run_url": run_url,
        "expires_at": expires_at,
    }


def notify_webhook(webhook_url: str, payload: dict[str, str]) -> None:
    require_https_url(webhook_url, what="OTA_NOTIFY_WEBHOOK")
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status >= 300:
                raise SystemExit(f"OTA notify webhook returned HTTP {response.status}")
    except urllib.error.URLError as error:
        raise SystemExit(f"OTA notify webhook failed: {error}") from error


def upload_private(bucket_name: str, prefix: str, directory: Path, names: tuple[str, ...]) -> None:
    from google.cloud import storage

    client = storage.Client()
    bucket = client.bucket(bucket_name)
    for name in names:
        local = directory / name
        if not local.is_file():
            raise FileNotFoundError(local)
        blob = bucket.blob(f"{prefix.strip('/')}/{name}")
        blob.cache_control = "private, no-store"
        blob.upload_from_filename(str(local), content_type=CONTENT_TYPES[name])


def sign_object(bucket_name: str, prefix: str, name: str, expires_at: datetime) -> str:
    from google.cloud import storage

    client = storage.Client()
    blob = client.bucket(bucket_name).blob(f"{prefix.strip('/')}/{name}")
    url = blob.generate_signed_url(
        expiration=expires_at,
        method="GET",
        version="v4",
        response_type=CONTENT_TYPES[name],
    )
    return require_https_url(url, what=f"signed URL for {name}")


def prepare_local_artifacts(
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
    write_qr(directory / QR_NAME, page_url)
    write_install_page(
        directory / PAGE_NAME,
        title=title,
        note=note,
        sha=sha,
        build_number=build_number,
        install_href=install_url(manifest_url),
        qr_src=qr_data_uri(directory / QR_NAME),
    )


def publish_signed(
    directory: Path,
    *,
    ipa_path: Path,
    title: str,
    note: str,
    sha: str,
    build_number: str,
    bundle_id: str,
    bucket: str,
    prefix: str,
    expires_at: datetime,
) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    target_ipa = directory / IPA_NAME
    if ipa_path.resolve() != target_ipa.resolve():
        target_ipa.write_bytes(ipa_path.read_bytes())
    upload_private(bucket, prefix, directory, (IPA_NAME,))
    ipa_url = sign_object(bucket, prefix, IPA_NAME, expires_at)

    write_manifest(
        directory / MANIFEST_NAME,
        ipa_url=ipa_url,
        bundle_id=bundle_id,
        bundle_version=build_number,
        title=title,
    )
    upload_private(bucket, prefix, directory, (MANIFEST_NAME,))
    manifest_url = sign_object(bucket, prefix, MANIFEST_NAME, expires_at)

    # The page URL is signed after upload, so the QR is generated against a
    # placeholder and rewritten once the signed page URL exists.
    write_qr(directory / QR_NAME, "https://storage.googleapis.com/")
    write_install_page(
        directory / PAGE_NAME,
        title=title,
        note=note,
        sha=sha,
        build_number=build_number,
        install_href=install_url(manifest_url),
        qr_src=qr_data_uri(directory / QR_NAME),
    )
    upload_private(bucket, prefix, directory, (PAGE_NAME, QR_NAME))
    page_url = sign_object(bucket, prefix, PAGE_NAME, expires_at)
    write_qr(directory / QR_NAME, page_url)
    write_install_page(
        directory / PAGE_NAME,
        title=title,
        note=note,
        sha=sha,
        build_number=build_number,
        install_href=install_url(manifest_url),
        qr_src=qr_data_uri(directory / QR_NAME),
    )
    upload_private(bucket, prefix, directory, (PAGE_NAME, QR_NAME))
    return sign_object(bucket, prefix, PAGE_NAME, expires_at)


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
    parser.add_argument("--webhook-url", default=os.environ.get("OTA_NOTIFY_WEBHOOK", ""))
    parser.add_argument("--prefix", default="")
    parser.add_argument("--upload", action="store_true")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--comment-file", type=Path)
    parser.add_argument("--summary-file", type=Path)
    args = parser.parse_args(argv)

    if not args.ipa.is_file():
        print(f"IPA not found: {args.ipa}", file=sys.stderr)
        return 2

    if args.public_base_url.strip():
        try:
            require_https_url(args.public_base_url, what="OTA_PUBLIC_BASE_URL")
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        print(
            "OTA_PUBLIC_BASE_URL is unused: downloads use expiring GCS signed URLs",
            file=sys.stderr,
        )

    prefix = args.prefix.strip() or new_prefix()
    expires_at = datetime.now(timezone.utc) + SIGNED_URL_TTL
    expires_label = expires_at.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    if args.upload:
        if not args.bucket.strip():
            print("OTA_GCS_BUCKET must be set to upload an OTA build", file=sys.stderr)
            return 2
        if not args.webhook_url.strip():
            print("OTA_NOTIFY_WEBHOOK must be set to deliver the install link privately", file=sys.stderr)
            return 2
        try:
            require_https_url(args.webhook_url, what="OTA_NOTIFY_WEBHOOK")
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        page_url = publish_signed(
            args.out,
            ipa_path=args.ipa,
            title=args.title,
            note=args.note,
            sha=args.sha,
            build_number=args.build_number,
            bundle_id=args.bundle_id,
            bucket=args.bucket,
            prefix=prefix,
            expires_at=expires_at,
        )
        notify_webhook(
            args.webhook_url,
            webhook_payload(
                title=args.title,
                page_url=page_url,
                sha=args.sha,
                note=args.note,
                run_url=args.run_url,
                expires_at=expires_label,
            ),
        )
    else:
        page_url = f"https://example.test/{prefix}/{PAGE_NAME}"
        prepare_local_artifacts(
            args.out,
            ipa_path=args.ipa,
            title=args.title,
            note=args.note,
            sha=args.sha,
            build_number=args.build_number,
            bundle_id=args.bundle_id,
            page_url=page_url,
            manifest_url=f"https://example.test/{prefix}/{MANIFEST_NAME}",
            ipa_url=f"https://example.test/{prefix}/{IPA_NAME}",
        )

    markdown = public_status_markdown(
        title=args.title,
        sha=args.sha,
        note=args.note,
        run_url=args.run_url,
        expires_at=expires_label,
    )
    if args.comment_file:
        args.comment_file.write_text(markdown, encoding="utf-8")
    if args.summary_file:
        args.summary_file.write_text(markdown, encoding="utf-8")

    print(json.dumps({"prefix": prefix, "expires_at": expires_label, "delivered": "webhook" if args.upload else "local"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
