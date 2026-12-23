#!/usr/bin/env bash
# Build a Release archive and upload it to App Store Connect / TestFlight.
# Shared by the iOS app repos; the source of truth is ios/scripts/release.sh in taiga-hirose/dotfiles.
# Project name, scheme and bundle ID are read from project.yml.
#
# Usage: scripts/release.sh [--submit] [--whats-new FILE] [--screenshots DIR]
#   --whats-new FILE  Text for TestFlight "What to Test" and, with --submit, the App Store "What's New" (Japanese;
#                     an "## What's New (English)" section in FILE goes to the other languages).
#   --submit          After TestFlight, submit the version (MARKETING_VERSION in project.yml) for App Review.
#                     Needs --whats-new. Released automatically once approved.
#   --screenshots DIR Replace the App Store screenshots with DIR/<locale>/*.png (see asc_submit.py screenshots).
#
# Needs macOS with Xcode, xcodegen and python3.
# Credentials: ASC_KEY_ID, ASC_ISSUER_ID and ASC_KEY_PATH, from the environment or ~/.appstoreconnect/asc.env.
# BUILD_NUMBER defaults to the current UTC time (YYYYMMDDHHMM). DEVELOPMENT_TEAM is looked up when unset.
set -euo pipefail

SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
cd "$(dirname "$0")/.."

SUBMIT=0
WHATS_NEW=""
SCREENSHOTS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --submit) SUBMIT=1; shift ;;
    --whats-new) WHATS_NEW="$2"; shift 2 ;;
    --screenshots) SCREENSHOTS="$2"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "不明なオプション: $1" >&2; exit 1 ;;
  esac
done

if [ -n "$WHATS_NEW" ] && [ ! -s "$WHATS_NEW" ]; then
  echo "--whats-new のファイルが無いか空です: $WHATS_NEW" >&2
  exit 1
fi
if [ "$SUBMIT" = 1 ] && [ -z "$WHATS_NEW" ]; then
  echo "--submit には --whats-new（このバージョンの新機能）が必要です。" >&2
  exit 1
fi

if [ -f "$HOME/.appstoreconnect/asc.env" ]; then
  set -a; . "$HOME/.appstoreconnect/asc.env"; set +a
fi
: "${ASC_KEY_ID:?ASC_KEY_ID が設定されていません}"
: "${ASC_ISSUER_ID:?ASC_ISSUER_ID が設定されていません}"
: "${ASC_KEY_PATH:?ASC_KEY_PATH が設定されていません}"
export ASC_KEY_ID ASC_ISSUER_ID ASC_KEY_PATH

# Python dependencies for the API helper live in a private virtualenv.
VENV="build/.venv"
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --quiet pyjwt cryptography pyyaml
fi
ASC="$VENV/bin/python scripts/asc_submit.py"

eval "$($ASC config)"
echo "プロジェクト: $PROJECT_NAME / スキーム: $SCHEME / Bundle ID: $BUNDLE_ID"

BUILD_NUMBER="${BUILD_NUMBER:-$(date -u +%Y%m%d%H%M)}"
TEAM_ID="${DEVELOPMENT_TEAM:-$($ASC team-id)}"
echo "Team ID: $TEAM_ID / ビルド番号: $BUILD_NUMBER"

$ASC prepare --bundle-id "$BUNDLE_ID" --name "$PROJECT_NAME"
# Before the long build: an approved version number can't take new builds.
$ASC check-version --bundle-id "$BUNDLE_ID" --version "$MARKETING_VERSION"
if [ -n "$SCREENSHOTS" ]; then
  # Also before the build: stop early if an image has a wrong size.
  $ASC screenshots --bundle-id "$BUNDLE_ID" --version "$MARKETING_VERSION" --dir "$SCREENSHOTS" --dry-run
fi

xcodegen generate

AUTH=(
  -allowProvisioningUpdates
  -authenticationKeyPath "$ASC_KEY_PATH"
  -authenticationKeyID "$ASC_KEY_ID"
  -authenticationKeyIssuerID "$ASC_ISSUER_ID"
)
ARCHIVE="build/$PROJECT_NAME.xcarchive"
rm -rf "$ARCHIVE" build/export

xcodebuild archive \
  -project "$PROJECT_NAME.xcodeproj" \
  -scheme "$SCHEME" \
  -configuration Release \
  -destination "generic/platform=iOS" \
  -archivePath "$ARCHIVE" \
  -skipPackagePluginValidation \
  DEVELOPMENT_TEAM="$TEAM_ID" \
  CURRENT_PROJECT_VERSION="$BUILD_NUMBER" \
  "${AUTH[@]}"

cat > build/ExportOptions.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>upload</string>
  <key>teamID</key><string>$TEAM_ID</string>
  <key>signingStyle</key><string>automatic</string>
  <key>manageAppVersionAndBuildNumber</key><false/>
  <key>uploadSymbols</key><true/>
</dict>
</plist>
EOF

# Uploads straight to App Store Connect.
xcodebuild -exportArchive \
  -archivePath "$ARCHIVE" \
  -exportOptionsPlist build/ExportOptions.plist \
  -exportPath build/export \
  "${AUTH[@]}"

TESTFLIGHT_ARGS=(testflight --bundle-id "$BUNDLE_ID" --build-number "$BUILD_NUMBER")
if [ -n "$WHATS_NEW" ]; then
  TESTFLIGHT_ARGS+=(--whats-new "$WHATS_NEW")
fi
$ASC "${TESTFLIGHT_ARGS[@]}"

if [ -n "$SCREENSHOTS" ]; then
  $ASC screenshots --bundle-id "$BUNDLE_ID" --version "$MARKETING_VERSION" --dir "$SCREENSHOTS"
fi

if [ "$SUBMIT" = 1 ]; then
  $ASC submit --bundle-id "$BUNDLE_ID" --build-number "$BUILD_NUMBER" \
    --version "$MARKETING_VERSION" --whats-new "$WHATS_NEW"
fi
