#!/usr/bin/env bash
# Commit the shared .devcontainer/devcontainer.json (from devcontainer/ in this repo) to GitHub repos
# through the GitHub API, so no clone is needed. "__NAME__" in the template becomes the repo name
# with its first letter capitalized. A repo whose file already matches is left as is.
#
# Usage: scripts/apply_devcontainer.sh owner/repo [owner/repo ...]
set -euo pipefail

if [ $# -lt 1 ]; then
  sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

command -v gh >/dev/null 2>&1 || { echo "gh が見つかりません（brew install gh）" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh にログインしていません（gh auth login）" >&2; exit 1; }

DOTFILES_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TEMPLATE="$DOTFILES_DIR/devcontainer/devcontainer.json"
TARGET=".devcontainer/devcontainer.json"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT

for repo in "$@"; do
  name="${repo#*/}"
  title="$(printf '%s' "${name:0:1}" | tr '[:lower:]' '[:upper:]')${name:1}"
  sed "s/__NAME__/$title/g" "$TEMPLATE" > "$TMP"
  local_sha="$(git hash-object "$TMP")"

  remote_sha="$(gh api "repos/$repo/contents/$TARGET" --jq .sha 2>/dev/null || true)"
  if [ "$remote_sha" = "$local_sha" ]; then
    echo "$repo: 変更なし"
    continue
  fi

  args=(-X PUT "repos/$repo/contents/$TARGET"
        -f message="devcontainer の設定を共通の雛形から反映"
        -f content="$(base64 < "$TMP" | tr -d '\n')")
  [ -n "$remote_sha" ] && args+=(-f sha="$remote_sha")
  gh api "${args[@]}" --jq '"'"$repo"': 反映しました（" + .commit.sha[0:7] + "）"'
done
