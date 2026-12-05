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
# If the Cloudflare values are missing, they are asked for (hidden input) and saved to that file.
# A group whose values are still missing is skipped with a message.
set -euo pipefail

if [ $# -lt 1 ]; then
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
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
CF_ENV="$HOME/.cloudflare/cloudflare.env"
load "$CF_ENV"

# Strip whitespace, line breaks and surrounding quotes picked up when pasting
clean() { printf '%s' "$1" | tr -d '[:space:]' | sed -e 's/^["'"'"']//' -e 's/["'"'"']$//'; }
# A Cloudflare account ID is 32 hex characters
valid_account_id() { printf '%s' "$1" | grep -Eq '^[0-9a-fA-F]{32}$'; }
# Ask Cloudflare whether the token is real and active (user-owned or account-owned token)
valid_token() {
  local token="$1" account="${2:-}"
  curl -fsS -H "Authorization: Bearer $token" https://api.cloudflare.com/client/v4/user/tokens/verify 2>/dev/null | grep -q '"status":"active"' && return 0
  [ -n "$account" ] && curl -fsS -H "Authorization: Bearer $token" "https://api.cloudflare.com/client/v4/accounts/$account/tokens/verify" 2>/dev/null | grep -q '"status":"active"'
}

CLOUDFLARE_API_TOKEN="$(clean "${CLOUDFLARE_API_TOKEN:-}")"
CLOUDFLARE_ACCOUNT_ID="$(clean "${CLOUDFLARE_ACCOUNT_ID:-}")"
if [ -n "$CLOUDFLARE_ACCOUNT_ID" ] && ! valid_account_id "$CLOUDFLARE_ACCOUNT_ID"; then
  echo "保存されている Cloudflare のアカウント ID の形が正しくありません（英数字32文字のはず）。入れ直します。"
  CLOUDFLARE_API_TOKEN=""
  CLOUDFLARE_ACCOUNT_ID=""
fi
if [ -n "$CLOUDFLARE_API_TOKEN" ] && ! valid_token "$CLOUDFLARE_API_TOKEN" "$CLOUDFLARE_ACCOUNT_ID"; then
  echo "保存されている Cloudflare のトークンが使えません（トークン以外の値か、無効になったトークンです）。入れ直します。"
  CLOUDFLARE_API_TOKEN=""
fi

# Ask for missing Cloudflare values on an interactive terminal and save them for next time
if { [ -z "$CLOUDFLARE_API_TOKEN" ] || [ -z "$CLOUDFLARE_ACCOUNT_ID" ]; } && [ -t 0 ]; then
  echo "Cloudflare の値がまだ保存されていません。貼り付けて Enter を押してください（入力した文字は表示されません）。"
  echo "空のまま Enter を押すと、Cloudflare はとばします。"
  echo "・アカウント ID：Cloudflare の「Workers & Pages」の画面の右側にある「Account ID」（英数字32文字）"
  echo "・トークン：Cloudflare の右上のアイコン →「My Profile」→「API Tokens」で作ったときに一度だけ表示される長い文字列"
  # Account ID first: it is needed to verify account-owned tokens
  while [ -z "$CLOUDFLARE_ACCOUNT_ID" ]; do
    read -rsp "Cloudflare のアカウント ID：" CLOUDFLARE_ACCOUNT_ID; echo
    CLOUDFLARE_ACCOUNT_ID="$(clean "$CLOUDFLARE_ACCOUNT_ID")"
    [ -z "$CLOUDFLARE_ACCOUNT_ID" ] && break
    valid_account_id "$CLOUDFLARE_ACCOUNT_ID" && break
    echo "アカウント ID は英数字32文字です（${#CLOUDFLARE_ACCOUNT_ID}文字が入力されました）。もう一度貼り付けてください。"
    CLOUDFLARE_ACCOUNT_ID=""
  done
  while [ -n "$CLOUDFLARE_ACCOUNT_ID" ] && [ -z "$CLOUDFLARE_API_TOKEN" ]; do
    read -rsp "Cloudflare のトークン：" CLOUDFLARE_API_TOKEN; echo
    CLOUDFLARE_API_TOKEN="$(clean "$CLOUDFLARE_API_TOKEN")"
    [ -z "$CLOUDFLARE_API_TOKEN" ] && break
    valid_token "$CLOUDFLARE_API_TOKEN" "$CLOUDFLARE_ACCOUNT_ID" && break
    echo "このトークンは Cloudflare に確認したところ使えませんでした。「API Tokens」で作ったときに一度だけ表示される長い文字列を貼ってください。"
    CLOUDFLARE_API_TOKEN=""
  done
  if [ -n "$CLOUDFLARE_API_TOKEN" ] && [ -n "$CLOUDFLARE_ACCOUNT_ID" ]; then
    mkdir -p "$(dirname "$CF_ENV")"
    (umask 077; printf 'CLOUDFLARE_API_TOKEN=%s\nCLOUDFLARE_ACCOUNT_ID=%s\n' "$CLOUDFLARE_API_TOKEN" "$CLOUDFLARE_ACCOUNT_ID" > "$CF_ENV")
    chmod 600 "$CF_ENV"
    echo "保存しました：$CF_ENV（次からは聞きません）"
  fi
fi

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

  if [ -n "$CLOUDFLARE_API_TOKEN" ] && [ -n "$CLOUDFLARE_ACCOUNT_ID" ]; then
    gh api -X PUT "repos/$repo/environments/cloudflare" >/dev/null
    gh secret set CLOUDFLARE_API_TOKEN  --env cloudflare --repo "$repo" --body "$CLOUDFLARE_API_TOKEN"
    gh secret set CLOUDFLARE_ACCOUNT_ID --env cloudflare --repo "$repo" --body "$CLOUDFLARE_ACCOUNT_ID"
  else
    echo "Cloudflare はとばしました（もう一度このスクリプトを実行すると、値を聞かれます）"
  fi
done

echo
echo "確認：gh secret list --env app-store --repo OWNER/REPO"
