#!/usr/bin/env bash
# Build a Release archive and upload it to App Store Connect / TestFlight.
# Shared by the iOS app repos; the source of truth is ios/scripts/release.sh in taiga-hirose/dotfiles.
# Project name, scheme and bundle ID are read from project.yml.
#
# Usage: scripts/release.sh [--submit] [--whats-new FILE]
#   --whats-new FILE  Text for TestFlight "What to Test" (Japanese).
#   --submit          Submit for App Review (not implemented yet).
#
# Needs macOS with Xcode, xcodegen and python3.
# Credentials: ASC_KEY_ID, ASC_ISSUER_ID and ASC_KEY_PATH, from the environment or ~/.appstoreconnect/asc.env.
# BUILD_NUMBER defaults to the current UTC time (YYYYMMDDHHMM). DEVELOPMENT_TEAM is looked up when unset.
set -euo pipefail

cd "$(dirname "$0")/.."

SUBMIT=0
WHATS_NEW=""

while [ $# -gt 0 ]; do
  case "$1" in
    --submit) SUBMIT=1; shift ;;
    --whats-new) WHATS_NEW="$2"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "不明なオプション: $1" >&2; exit 1 ;;
  esac
done

if [ "$SUBMIT" = 1 ]; then
  echo "--submit（審査への提出）はまだ実装していません。" >&2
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
