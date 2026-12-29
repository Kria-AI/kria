# OTA iPhone builds

Install a Kria iPhone build of any branch, commit, or pull request without waiting
for TestFlight. A GitHub Actions run archives an ad-hoc IPA, stores it in a
private bucket, and delivers an expiring Safari install link to a private webhook.

This path is for Emir's registered devices. It does not replace TestFlight and
does not change `.github/workflows/testflight.yml` or `.github/workflows/ios.yml`.

## Trigger a build

### From the GitHub mobile app

1. Open **Actions**.
2. Open **ota-build**.
3. Tap **Run workflow**. After this lands, run it from `main`.
4. Set `ref` to a branch name, commit SHA, or pull request number.
5. Optionally add a `note`. Leave `dry_run` off for a real installable build.
6. When the run finishes, open the private notify webhook message on the phone
   and tap the install link. The GitHub job summary and pull request comment
   only say that the link was delivered; they do not include the URL.

`workflow_dispatch` requires write access to the repository.

### From a pull request comment

Comment exactly:

```text
/ota
```

or:

```text
/ota try the new caption editor
```

The first line must be the `/ota` command. The workflow accepts the comment only
when the author has write, maintain, or admin permission, and only for pull
requests whose head branch lives in `Kria-AI/kria`. Fork pull requests are
refused. Unrelated comments do not cancel a running build.

`/ota` comments start working after this workflow is on `main`. Until then, use
**Run workflow** on the branch that contains `ota-build.yml`.

Each build is labelled `OTA <short-sha>` on the home screen and uses build number
`200000 + run_number` so it stays distinct from TestFlight builds.

OTA tooling always comes from the workflow commit, so a branch or older SHA that
does not contain these scripts can still be archived. A pull request that changes
the OTA files dry-runs that pull request's own tooling.

## Hosting

GitHub Release assets are a poor fit for `itms-services`: GitHub redirects the
download and often serves a Content-Type iOS will not install from.

OTA builds go to a **dedicated private Google Cloud Storage bucket** that is not
the production user-media bucket. The repository already authenticates GitHub
Actions to GCS with `GOOGLE_SERVICE_ACCOUNT_JSON`. Each build writes:

- `Kria.ipa` as `application/octet-stream`
- `manifest.plist` as `text/xml`
- `index.html` install page
- `qr.png`

under `ota/<unguessable-token>/`. The bucket stays private. Downloads use V4
signed HTTPS URLs that expire after 24 hours. `itms-services` can fetch those
URLs because they do not redirect.

This repository is public. An ad-hoc IPA contains the provisioning profile and
the registered device UDIDs, so the signed install URL is sent only to
`OTA_NOTIFY_WEBHOOK`. A Slack incoming webhook is enough. Job logs, the job
summary, and the pull request comment do not include the URL.

A lifecycle rule that deletes `ota/` objects after 2 days is required, so expired
links cannot be revived from leftover objects.

## One-time setup

Do these once, then re-run them when a device or profile changes.

### 1. Register the iPhone UDID

1. Connect the iPhone to a Mac, or open Finder / Apple Configurator, and copy the
   device UDID. On the phone, a UDID app from the App Store also works.
2. Open [Apple Developer → Devices](https://developer.apple.com/account/resources/devices/list).
3. Register the UDID with a name such as `Emir iPhone`.

Ad-hoc profiles can include at most 100 iPhones per membership year.

### 2. Create or refresh the ad-hoc provisioning profile

1. Open [Apple Developer → Profiles](https://developer.apple.com/account/resources/profiles/list).
2. Create an **Ad Hoc** profile for App ID `com.emirerben.kria`.
3. Select the same **Apple Distribution** certificate TestFlight already uses.
4. Select every iPhone that should install OTA builds, including the newly
   registered UDID.
5. Download the `.mobileprovision` file.
6. If a profile already exists, edit it, add the device, regenerate, and download
   the new file. Old profiles do not pick up new devices.

The profile must carry the same entitlements as the production App ID (Sign in
with Apple, push, and the rest). A profile missing an entitlement fails export.

### 3. Create the private GCS bucket

1. Create a dedicated bucket, for example `kria-ota-builds`. Do not reuse the
   production media bucket.
2. Leave public access off. Do not grant `allUsers` any role. Object Viewer
   includes `storage.objects.list`, which would let anyone enumerate every
   `ota/<token>/` prefix.
3. Give the GitHub Actions service account permission to create objects and sign
   URLs for that bucket.
4. Add a lifecycle rule that deletes `ota/` objects after 2 days.

### 4. Create the `ota-build` environment and add secrets

TestFlight stores signing material on the `testflight-production` environment.
Repository secrets are visible to workflows on any branch, so OTA signing
material lives on a restricted `ota-build` environment instead.

1. Create the `ota-build` environment.
2. After this workflow is on `main`, limit deployment branches to `main`.
   `workflow_dispatch` from `main` can still build any reachable branch, SHA, or
   same-repo pull request.
3. Put the values below on that environment, not on the repository.

**Environment variables**

| Name | Value |
| --- | --- |
| `KRIA_DEVELOPMENT_TEAM` | 10-character Apple team ID |
| `KRIA_GOOGLE_CLIENT_ID` | Production iOS Google OAuth client ID |
| `KRIA_GOOGLE_REDIRECT_SCHEME` | Matching Google redirect scheme |
| `KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER` | Exact name of the ad-hoc profile |
| `OTA_GCS_BUCKET` | Dedicated private bucket name |

**Environment secrets**

| Name | Value |
| --- | --- |
| `IOS_DISTRIBUTION_CERTIFICATE_BASE64` | Same distribution `.p12` TestFlight uses, base64 |
| `IOS_DISTRIBUTION_CERTIFICATE_PASSWORD` | Passphrase for that `.p12` |
| `SIGNING_KEYCHAIN_PASSWORD` | Ephemeral CI keychain passphrase |
| `IOS_ADHOC_PROVISIONING_PROFILE_BASE64` | Ad-hoc `.mobileprovision`, base64 |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Service-account JSON that can write and sign the OTA bucket |
| `OTA_NOTIFY_WEBHOOK` | Private HTTPS webhook that receives the install link |

Encode files without wrapping:

```bash
base64 -i Kria_AdHoc.mobileprovision | gh secret set IOS_ADHOC_PROVISIONING_PROFILE_BASE64 --env ota-build
base64 -i distribution.p12 | gh secret set IOS_DISTRIBUTION_CERTIFICATE_BASE64 --env ota-build
```

The workflow fails immediately and names any missing secret or variable.

### 5. Trust the profile on the iPhone

The first install from a new distribution identity needs a trust step:

1. Open the install link from the private webhook message in **Safari**. Other
   browsers cannot start `itms-services`.
2. Tap **Install**.
3. If iOS says the app is from an untrusted developer, open
   **Settings → General → VPN & Device Management**.
4. Tap the Apple Distribution profile for the Kria team, then **Trust**.
5. Open Kria.

Developer Mode is not required for ad-hoc distribution builds.

## Dry-run without signing secrets

Actions → **ota-build** → Run workflow, set `dry_run` to true. The Mac archives
Release with signing disabled and skips hosting. Use this to prove the archive
step before the ad-hoc profile and bucket exist.

A pull request that changes the OTA workflow or its scripts also starts that
same unsigned archive automatically. Signed installs still require
`workflow_dispatch` or `/ota`.

Offline checks that do not need a Mac:

```bash
python3 -m unittest discover -s scripts/ios/tests -v
```

## Troubleshooting

**Install button does nothing.** Open the link in Safari, not Chrome or the
GitHub app browser. Confirm the signed manifest URL is HTTPS, has not expired,
and does not redirect.

**The webhook never arrived.** Confirm `OTA_NOTIFY_WEBHOOK` is an HTTPS URL on
the `ota-build` environment and that the endpoint accepts a JSON POST.

**The install link expired.** Signed URLs last 24 hours. Dispatch a new build.

**"Unable to install" / device not in profile.** The iPhone UDID is missing from
the ad-hoc profile. Register the UDID, refresh the profile, update
`IOS_ADHOC_PROVISIONING_PROFILE_BASE64`, and rebuild.

**Expired profile.** Ad-hoc profiles expire with the distribution certificate,
usually after one year. Create a new profile, replace the base64 secret, and
rebuild.

**"Untrusted Developer".** Complete the VPN & Device Management trust step above.

**OTA build will not replace TestFlight.** iOS compares `CFBundleVersion`. OTA
build numbers start at 200001 so they sort above current TestFlight builds. If a
future TestFlight build number passes that offset, raise the offset in
`.github/workflows/ota-build.yml`.

**Workflow says secrets are missing.** Copy the names from the error onto the
`ota-build` environment. TestFlight environment secrets are not enough.

**Google sign-in fails on the OTA build.** The archive uses the production bundle
ID `com.emirerben.kria`. `KRIA_GOOGLE_CLIENT_ID` and
`KRIA_GOOGLE_REDIRECT_SCHEME` must be the production values, same as TestFlight.
