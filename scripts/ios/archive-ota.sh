#!/usr/bin/env bash

# Archive the production iOS target for ad-hoc OTA install, or prove the
# archive step with signing disabled. Configuration comes only from the
# environment so credentials never need to be committed.
set -euo pipefail

die() {
  echo "error: $*" >&2
  exit 2
}

require_value() {
  local name="$1"
  [[ -n "${!name:-}" ]] || die "$name must be set for an OTA archive"
}

DRY_RUN="${KRIA_OTA_DRY_RUN:-0}"

if [[ "$DRY_RUN" != "1" ]]; then
  for required in \
    KRIA_DEVELOPMENT_TEAM \
    KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER \
    KRIA_GOOGLE_CLIENT_ID \
    KRIA_GOOGLE_REDIRECT_SCHEME \
    KRIA_MARKETING_VERSION \
    KRIA_BUILD_NUMBER \
    KRIA_OTA_DISPLAY_NAME; do
    require_value "$required"
  done

  [[ "$KRIA_DEVELOPMENT_TEAM" =~ ^[A-Z0-9]{10}$ ]] || die "KRIA_DEVELOPMENT_TEAM must be a 10-character Apple team ID"
  [[ "$KRIA_GOOGLE_CLIENT_ID" == *.apps.googleusercontent.com ]] || die "KRIA_GOOGLE_CLIENT_ID must be an iOS Google OAuth client ID"
  [[ "$KRIA_GOOGLE_REDIRECT_SCHEME" =~ ^[A-Za-z][A-Za-z0-9+.-]*$ ]] || die "KRIA_GOOGLE_REDIRECT_SCHEME must be a URL scheme without ://"
else
  KRIA_MARKETING_VERSION="${KRIA_MARKETING_VERSION:-0.1.0}"
  KRIA_BUILD_NUMBER="${KRIA_BUILD_NUMBER:-1}"
  KRIA_OTA_DISPLAY_NAME="${KRIA_OTA_DISPLAY_NAME:-OTA dry-run}"
  KRIA_GOOGLE_CLIENT_ID="${KRIA_GOOGLE_CLIENT_ID:-0-dryrun.apps.googleusercontent.com}"
  KRIA_GOOGLE_REDIRECT_SCHEME="${KRIA_GOOGLE_REDIRECT_SCHEME:-kria-ota-dry-run}"
  KRIA_DEVELOPMENT_TEAM="${KRIA_DEVELOPMENT_TEAM:-DRYRUNTEAM}"
  KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER="${KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER:-dry-run}"
fi

[[ "$KRIA_MARKETING_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "KRIA_MARKETING_VERSION must use major.minor.patch"
[[ "$KRIA_BUILD_NUMBER" =~ ^[1-9][0-9]*$ ]] || die "KRIA_BUILD_NUMBER must be a positive integer"
[[ "$KRIA_OTA_DISPLAY_NAME" =~ ^OTA\  ]] || die "KRIA_OTA_DISPLAY_NAME must start with 'OTA '"

script_dir="$(cd "$(dirname "$0")" && pwd)"
repo_root="${KRIA_SOURCE_ROOT:-$(git rev-parse --show-toplevel)}"
ios_root="$repo_root/src/apps/ios"
archive_path="${KRIA_ARCHIVE_PATH:-$repo_root/build/Kria-ota.xcarchive}"
export_path="${KRIA_EXPORT_PATH:-$repo_root/build/ota-export}"
derived_data="${KRIA_DERIVED_DATA_PATH:-$ios_root/.derived-data}"
info_plist="$ios_root/Kria/Support/Info.plist"
export_template="$script_dir/ota-export-options.plist"
export_options="$(mktemp "${TMPDIR:-/tmp}/kria-ota-export-options.XXXXXX.plist")"
original_display_name=""

restore_display_name() {
  if [[ -n "$original_display_name" ]]; then
    /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName '$original_display_name'" "$info_plist" >/dev/null
  fi
  rm -f "$export_options"
}
trap restore_display_name EXIT

command -v xcodegen >/dev/null 2>&1 || die "xcodegen is required"
command -v xcodebuild >/dev/null 2>&1 || die "xcodebuild is required"
command -v python3 >/dev/null 2>&1 || die "python3 is required"

if [[ "$DRY_RUN" != "1" ]]; then
  [[ -f "$export_template" ]] || die "OTA export options are missing next to archive-ota.sh"
  python3 - \
    "$export_template" \
    "$export_options" \
    "$KRIA_DEVELOPMENT_TEAM" \
    "$KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER" <<'PY'
import plistlib
import sys

template, destination, team_id, profile_specifier = sys.argv[1:]
with open(template, "rb") as source:
    options = plistlib.load(source)
options["teamID"] = team_id
options["provisioningProfiles"]["com.emirerben.kria"] = profile_specifier
with open(destination, "wb") as output:
    plistlib.dump(options, output)
PY
fi

if command -v /usr/libexec/PlistBuddy >/dev/null 2>&1; then
  original_display_name="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleDisplayName' "$info_plist")"
  /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName '$KRIA_OTA_DISPLAY_NAME'" "$info_plist"
fi

cd "$ios_root"
xcodegen generate --spec project.yml

archive_args=(
  -project Kria.xcodeproj
  -scheme Kria
  -configuration Release
  -destination 'generic/platform=iOS'
  -skipPackagePluginValidation
  -archivePath "$archive_path"
  -derivedDataPath "$derived_data"
  KRIA_GOOGLE_CLIENT_ID="$KRIA_GOOGLE_CLIENT_ID"
  KRIA_GOOGLE_REDIRECT_SCHEME="$KRIA_GOOGLE_REDIRECT_SCHEME"
  MARKETING_VERSION="$KRIA_MARKETING_VERSION"
  CURRENT_PROJECT_VERSION="$KRIA_BUILD_NUMBER"
)

if [[ "$DRY_RUN" == "1" ]]; then
  xcodebuild \
    "${archive_args[@]}" \
    CODE_SIGNING_ALLOWED=NO \
    CODE_SIGNING_REQUIRED=NO \
    CODE_SIGN_IDENTITY="" \
    CODE_SIGN_STYLE=Manual \
    PROVISIONING_PROFILE_SPECIFIER="" \
    DEVELOPMENT_TEAM="" \
    KRIA_DEVELOPMENT_TEAM="" \
    KRIA_PROVISIONING_PROFILE_SPECIFIER="" \
    archive
  [[ -d "$archive_path" ]] || die "unsigned OTA archive was not produced"
  printf 'KRIA_ARCHIVE_PATH=%s\n' "$archive_path"
  printf 'KRIA_OTA_DRY_RUN=1\n'
  exit 0
fi

xcodebuild \
  "${archive_args[@]}" \
  DEVELOPMENT_TEAM="$KRIA_DEVELOPMENT_TEAM" \
  KRIA_DEVELOPMENT_TEAM="$KRIA_DEVELOPMENT_TEAM" \
  KRIA_PROVISIONING_PROFILE_SPECIFIER="$KRIA_ADHOC_PROVISIONING_PROFILE_SPECIFIER" \
  archive

xcodebuild \
  -exportArchive \
  -archivePath "$archive_path" \
  -exportOptionsPlist "$export_options" \
  -exportPath "$export_path"

ipa_path="$(find "$export_path" -maxdepth 1 -type f -name '*.ipa' -print -quit)"
[[ -n "$ipa_path" ]] || die "xcodebuild did not export an IPA"
printf 'KRIA_IPA_PATH=%s\n' "$ipa_path"
