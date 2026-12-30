"""Offline contracts for OTA iPhone builds.

These tests do not need Xcode, Apple credentials, or a GCS bucket. They lock
the request parser, install-page contract, missing-secret message, and the
workflow's security boundaries.
"""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts/ios"
WORKFLOW = ROOT / ".github/workflows/ota-build.yml"
TESTFLIGHT = ROOT / ".github/workflows/testflight.yml"
EXPORT = SCRIPTS / "ota-export-options.plist"
ARCHIVE = SCRIPTS / "archive-ota.sh"
DOCS = ROOT / "docs/OTA_BUILDS.md"

sys.path.insert(0, str(SCRIPTS))
import ota_publish
import ota_request


class OtaRequestTests(unittest.TestCase):
    def test_ota_comment_accepts_optional_note(self):
        self.assertEqual(ota_request.parse_ota_comment("/ota"), "")
        self.assertEqual(ota_request.parse_ota_comment("/ota try the new editor"), "try the new editor")
        self.assertEqual(ota_request.parse_ota_comment("\n/OTA ship it\n"), "ship it")

    def test_non_ota_comments_are_ignored(self):
        self.assertIsNone(ota_request.parse_ota_comment("please /ota this"))
        self.assertIsNone(ota_request.parse_ota_comment("looks good"))
        self.assertIsNone(ota_request.parse_ota_comment(""))

    def test_classify_ref_accepts_pr_sha_and_branch(self):
        self.assertEqual(ota_request.classify_ref("2975"), ("pr", "2975"))
        self.assertEqual(ota_request.classify_ref("b3a59d8"), ("sha", "b3a59d8"))
        self.assertEqual(
            ota_request.classify_ref("cursor/ios-ota-builds-f654"),
            ("branch", "cursor/ios-ota-builds-f654"),
        )

    def test_classify_ref_rejects_shell_metacharacters(self):
        with self.assertRaises(ValueError):
            ota_request.classify_ref("main; rm -rf /")
        with self.assertRaises(ValueError):
            ota_request.classify_ref("../etc/passwd")
        with self.assertRaises(ValueError):
            ota_request.classify_ref("refs/pull/1/head")

    def test_write_permission_is_required(self):
        self.assertTrue(ota_request.permission_allows_ota("admin"))
        self.assertTrue(ota_request.permission_allows_ota("write"))
        self.assertFalse(ota_request.permission_allows_ota("read"))
        self.assertFalse(ota_request.permission_allows_ota("none"))

    def test_missing_secrets_fail_with_the_secret_names(self):
        missing = ota_request.missing_secret_names(
            ["IOS_ADHOC_PROVISIONING_PROFILE_BASE64", "OTA_GCS_BUCKET"],
            {"OTA_GCS_BUCKET": "kria-ota"},
        )
        self.assertEqual(missing, ["IOS_ADHOC_PROVISIONING_PROFILE_BASE64"])
        message = ota_request.format_missing_secrets(missing)
        self.assertIn("IOS_ADHOC_PROVISIONING_PROFILE_BASE64", message)
        self.assertIn("docs/OTA_BUILDS.md", message)

    def test_missing_secrets_cli_exits_nonzero(self):
        env = os.environ.copy()
        env.pop("OTA_GCS_BUCKET", None)
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "ota_request.py"), "missing-secrets", "OTA_GCS_BUCKET"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("OTA_GCS_BUCKET", result.stderr)


class OtaPublishTests(unittest.TestCase):
    def test_manifest_carries_bundle_version_and_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.plist"
            ota_publish.write_manifest(
                path,
                ipa_url="https://storage.googleapis.com/kria-ota/ota/token/Kria.ipa",
                bundle_id="com.emirerben.kria",
                bundle_version="200001",
                title="OTA b3a59d8",
            )
            payload = plistlib.loads(path.read_bytes())
            item = payload["items"][0]
            self.assertEqual(item["metadata"]["bundle-identifier"], "com.emirerben.kria")
            self.assertEqual(item["metadata"]["bundle-version"], "200001")
            self.assertEqual(item["metadata"]["title"], "OTA b3a59d8")
            self.assertEqual(item["metadata"]["kind"], "software")
            self.assertEqual(item["assets"][0]["kind"], "software-package")
            self.assertTrue(item["assets"][0]["url"].startswith("https://"))

    def test_install_page_uses_itms_services_and_escapes_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.html"
            href = ota_publish.install_url(
                "https://storage.googleapis.com/kria-ota/ota/token/manifest.plist"
            )
            ota_publish.write_install_page(
                path,
                title="OTA b3a59d8",
                note='try <script>alert(1)</script>',
                sha="b3a59d8d3aa07816b522981bf9bcb4ce16002b13",
                build_number="200001",
                install_href=href,
                qr_src="qr.png",
            )
            page = path.read_text(encoding="utf-8")
            self.assertIn("itms-services://?action=download-manifest&amp;url=", page)
            self.assertIn("Install OTA b3a59d8", page)
            self.assertNotIn("<script>alert(1)</script>", page)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
            self.assertIn('content="width=device-width, initial-scale=1"', page)

    def test_public_urls_use_unguessable_prefix_and_https(self):
        prefix = ota_publish.new_prefix()
        self.assertTrue(prefix.startswith("ota/"))
        self.assertGreaterEqual(len(prefix), 20)
        self.assertEqual(
            ota_publish.require_https_url("https://hooks.example.test/ota", what="webhook"),
            "https://hooks.example.test/ota",
        )
        with self.assertRaises(ValueError):
            ota_publish.require_https_url("http://storage.googleapis.com/kria-ota", what="url")

    def test_public_status_omits_the_install_url(self):
        markdown = ota_publish.public_status_markdown(
            title="OTA b3a59d8",
            sha="b3a59d8",
            note="",
            run_url="https://github.com/Kria-AI/kria/actions/runs/1",
            expires_at="2026-12-30T11:00:00Z",
        )
        self.assertNotIn("storage.googleapis.com", markdown)
        self.assertNotIn("itms-services://", markdown)
        self.assertIn("private notify webhook", markdown)

    def test_prepare_artifacts_writes_ipa_manifest_page_and_qr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ipa = root / "source.ipa"
            ipa.write_bytes(b"ipa-bytes")
            out = root / "out"
            with mock.patch.object(ota_publish, "write_qr") as write_qr:
                write_qr.side_effect = lambda path, url: path.write_bytes(b"png")
                ota_publish.prepare_local_artifacts(
                    out,
                    ipa_path=ipa,
                    title="OTA b3a59d8",
                    note="",
                    sha="b3a59d8",
                    build_number="200001",
                    bundle_id="com.emirerben.kria",
                    page_url="https://example.test/index.html",
                    manifest_url="https://example.test/manifest.plist",
                    ipa_url="https://example.test/Kria.ipa",
                )
            self.assertEqual((out / "Kria.ipa").read_bytes(), b"ipa-bytes")
            self.assertTrue((out / "manifest.plist").is_file())
            self.assertTrue((out / "index.html").is_file())
            self.assertTrue((out / "qr.png").is_file())
            self.assertIn("data:image/png;base64,", (out / "index.html").read_text())


class OtaWorkflowPolicyTests(unittest.TestCase):
    def setUp(self):
        self.workflow = WORKFLOW.read_text()
        self.testflight = TESTFLIGHT.read_text()
        self.export = EXPORT.read_text()
        self.archive = ARCHIVE.read_text()
        self.docs = DOCS.read_text()

    def test_workflow_is_dispatch_and_member_comment_only(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("issue_comment:", self.workflow)
        self.assertIn("pull_request:", self.workflow)
        self.assertIn("startsWith(github.event.comment.body, '/ota')", self.workflow)
        self.assertIn("check-permission", self.workflow)
        self.assertIn("refuse fork pull requests", self.workflow)
        self.assertIn("runs-on: macos-15", self.workflow)
        self.assertIn("maxim-lobanov/setup-xcode@ed7a3b1fda3918c0306d1b724322adc0b8cc0a90", self.workflow)
        self.assertIn("ios-build-v2-", self.workflow)
        self.assertIn('dry_run=true', self.workflow)
        self.assertNotIn("cancel-in-progress: true\n\njobs:", self.workflow)
        self.assertIn("environment: ota-build", self.workflow)
        self.assertIn(".ota-tooling/scripts/ios/archive-ota.sh", self.workflow)
        self.assertIn("refs/heads/${value}", self.workflow)
        self.assertIn("if: always()", self.workflow)

    def test_workflow_does_not_touch_testflight(self):
        self.assertNotIn("ota-build", self.testflight)
        self.assertNotIn("upload_to_testflight", self.workflow)
        self.assertIn("method", self.export)
        self.assertIn("<string>ad-hoc</string>", self.export)
        self.assertNotIn("app-store-connect", self.export)

    def test_dry_run_disables_signing(self):
        self.assertIn("dry_run:", self.workflow)
        self.assertIn("CODE_SIGNING_ALLOWED=NO", self.archive)
        self.assertIn("KRIA_OTA_DRY_RUN", self.archive)

    def test_workflow_expressions_do_not_use_arithmetic(self):
        # GitHub Actions rejects `+` inside `${{ }}`. Run 52506019621 failed
        # before any job started because the build number used that syntax.
        self.assertNotIn("github.run_number +", self.workflow)
        self.assertIn("GITHUB_RUN_NUMBER + 200000", self.workflow)
        self.assertIn("steps.build-number.outputs.value", self.workflow)

    def test_docs_cover_setup_and_troubleshooting(self):
        lowered = self.docs.lower()
        for needle in (
            "workflow_dispatch",
            "/ota",
            "udid",
            "ios_adhoc_provisioning_profile_base64",
            "ota_gcs_bucket",
            "google_service_account_json",
            "ota_notify_webhook",
            "vpn & device management",
            "device not in profile",
            "expired profile",
            "signed https urls",
            "24 hours",
        ):
            self.assertIn(needle, lowered)
        self.assertIn("do not grant `allusers`", lowered)
        publish = (SCRIPTS / "ota_publish.py").read_text()
        self.assertNotIn("make_public", publish)


if __name__ == "__main__":
    unittest.main()
