#!/usr/bin/env bash
# Register the GitHub Actions secrets shared by the iOS app repos into each repo's
# environments: "app-store" (App Store Connect API key) and "cloudflare" (Pages deploy).
# GitHub personal accounts have no account-wide Actions secrets, so run this once per new repo.
#
# Usage: scripts/setup_app_secrets.sh owner/repo [owner/repo ...]
#
# Values are read from (an environment variable already set in the shell is overridden by the file):
#   ~/.appstoreconnect/asc.env    ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH (path to AuthKey_XXXX.p8)
#   ~/.cloudflare/cloudflare.env  CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID
# A group whose values are missing is skipped with a message.
set -euo pipefail

if [ $# -lt 1 ]; then
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

command -v gh >/dev/null 2>&1 || { echo "gh が見つかりません（brew install gh）" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh にログインしていません（gh auth login）" >&2; exit 1; }

load() {
  if [ -f "$1" ]; then
    set -a; . "$1"; set +a
  fi
}
load "$HOME/.appstoreconnect/asc.env"
load "$HOME/.cloudflare/cloudflare.env"

for repo in "$@"; do
  echo "== $repo"

  if [ -n "${ASC_KEY_ID:-}" ] && [ -n "${ASC_ISSUER_ID:-}" ] && [ -f "${ASC_KEY_PATH:-}" ]; then
    gh api -X PUT "repos/$repo/environments/app-store" >/dev/null
    gh secret set ASC_KEY_ID    --env app-store --repo "$repo" --body "$ASC_KEY_ID"
    gh secret set ASC_ISSUER_ID --env app-store --repo "$repo" --body "$ASC_ISSUER_ID"
    # Read the .p8 file directly so line breaks are kept exactly
    gh secret set ASC_KEY_P8    --env app-store --repo "$repo" < "$ASC_KEY_PATH"
  else
    echo "app-store をスキップ：~/.appstoreconnect/asc.env の ASC_KEY_ID・ASC_ISSUER_ID・ASC_KEY_PATH（.p8 の場所）を確認してください"
  fi

  if [ -n "${CLOUDFLARE_API_TOKEN:-}" ] && [ -n "${CLOUDFLARE_ACCOUNT_ID:-}" ]; then
    gh api -X PUT "repos/$repo/environments/cloudflare" >/dev/null
    gh secret set CLOUDFLARE_API_TOKEN  --env cloudflare --repo "$repo" --body "$CLOUDFLARE_API_TOKEN"
    gh secret set CLOUDFLARE_ACCOUNT_ID --env cloudflare --repo "$repo" --body "$CLOUDFLARE_ACCOUNT_ID"
  else
    echo "cloudflare をスキップ：~/.cloudflare/cloudflare.env に CLOUDFLARE_API_TOKEN・CLOUDFLARE_ACCOUNT_ID を書いてください"
  fi
done

echo
echo "確認：gh secret list --env app-store --repo OWNER/REPO"
