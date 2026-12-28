#!/usr/bin/env bash
# Commit the shared .devcontainer/devcontainer.json (from devcontainer/ in this repo) to GitHub repos
# through the GitHub API, so no clone is needed. "__NAME__" in the template becomes the repo name
# with its first letter capitalized. A repo whose file already matches is left as is.
# With --missing-only, repos that already have the file are skipped (never overwritten).
#
# Usage: scripts/apply_devcontainer.sh [--missing-only] owner/repo [owner/repo ...]
set -euo pipefail

MISSING_ONLY=0
if [ "${1:-}" = "--missing-only" ]; then
  MISSING_ONLY=1
  shift
fi

if [ $# -lt 1 ]; then
  sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

command -v gh >/dev/null 2>&1 || { echo "gh が見つかりません（brew install gh）" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh にログインしていません（gh auth login）" >&2; exit 1; }

DOTFILES_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TEMPLATE="$DOTFILES_DIR/devcontainer/devcontainer.json"
TARGET=".devcontainer/devcontainer.json"
TMP="$(mktemp)"
trap 'rm -f "$TMP" "$TMP.err"' EXIT
failed=0

for repo in "$@"; do
  name="${repo#*/}"
  title="$(printf '%s' "${name:0:1}" | tr '[:lower:]' '[:upper:]')${name:1}"
  sed "s/__NAME__/$title/g" "$TEMPLATE" > "$TMP"
  local_sha="$(git hash-object "$TMP")"

  # On an error gh prints the error body to stdout, so only a successful call may be read as a SHA.
  # Only a 404 means the file is missing.
  if ! remote_sha="$(gh api "repos/$repo/contents/$TARGET" --jq .sha 2>"$TMP.err")"; then
    if ! grep -q "HTTP 404" "$TMP.err"; then
      echo "$repo: 今の内容を確認できないので変更しない（$(head -n 1 "$TMP.err")）" >&2
      failed=1
      continue
    fi
    remote_sha=""
  fi
  if [ "$remote_sha" = "$local_sha" ]; then
    echo "$repo: 変更なし"
    continue
  fi
  if [ "$MISSING_ONLY" = 1 ] && [ -n "$remote_sha" ]; then
    echo "$repo: 既にあるので変更しない"
    continue
  fi

  args=(-X PUT "repos/$repo/contents/$TARGET"
        -f message="devcontainer の設定を共通の雛形から反映"
        -f content="$(base64 < "$TMP" | tr -d '\n')")
  [ -n "$remote_sha" ] && args+=(-f sha="$remote_sha")
  # Keep going on failure so one bad repo does not block the rest
  if ! gh api "${args[@]}" --jq '"'"$repo"': 反映しました（" + .commit.sha[0:7] + "）"'; then
    echo "$repo: 反映に失敗しました" >&2
    failed=1
  fi
done
exit "$failed"
