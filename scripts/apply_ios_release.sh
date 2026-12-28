#!/usr/bin/env bash
# Commit the shared iOS release files (everything under ios/ in this repo) to GitHub repos
# through the GitHub API, in one commit per repo, so no clone is needed. Executable bits are kept.
#   ios/scripts/release.sh            -> scripts/release.sh
#   ios/scripts/asc_submit.py         -> scripts/asc_submit.py
# A file that is missing is added and a file that already matches is left as is. A file that exists
# with different content is NOT overwritten unless --force is given (older apps have their own).
#
# Usage: scripts/apply_ios_release.sh [--force] [--branch BRANCH] owner/repo [owner/repo ...]
#   --branch BRANCH  Commit to this branch instead of the default branch.
set -euo pipefail

FORCE=0
BRANCH=""
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --branch) BRANCH="$2"; shift 2 ;;
    -*) echo "不明なオプション: $1" >&2; exit 1 ;;
    *) break ;;
  esac
done

if [ $# -lt 1 ]; then
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
  exit 1
fi

command -v gh >/dev/null 2>&1 || { echo "gh が見つかりません（brew install gh）" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh にログインしていません（gh auth login）" >&2; exit 1; }

DOTFILES_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TEMPLATE_DIR="$DOTFILES_DIR/ios"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
failed=0

# (no mapfile: macOS ships bash 3.2)
FILES=()
while IFS= read -r f; do FILES+=("$f"); done < <(cd "$TEMPLATE_DIR" && find . -type f | sed 's|^\./||' | sort)

for repo in "$@"; do
  branch="${BRANCH:-$(gh api "repos/$repo" --jq .default_branch)}"
  : > "$TMP/entries"
  for path in "${FILES[@]}"; do
    local_file="$TEMPLATE_DIR/$path"
    local_sha="$(git hash-object "$local_file")"
    # On an error gh prints the error body to stdout, so only a successful call may be read as a SHA.
    # Only a 404 means the file is missing; anything else must not lead to overwriting it.
    if ! remote_sha="$(gh api "repos/$repo/contents/$path?ref=$branch" --jq .sha 2>"$TMP/err")"; then
      if ! grep -q "HTTP 404" "$TMP/err"; then
        echo "$repo: $path を確認できないので変更しない（$(head -n 1 "$TMP/err")）" >&2
        failed=1
        continue
      fi
      remote_sha=""
    fi
    if [ "$remote_sha" = "$local_sha" ]; then
      continue
    fi
    if [ -n "$remote_sha" ] && [ "$FORCE" != 1 ]; then
      echo "$repo: $path は既存の内容と違うので変更しない（上書きするなら --force）"
      continue
    fi
    blob="$(gh api "repos/$repo/git/blobs" -f encoding=base64 \
      -f content="$(base64 < "$local_file" | tr -d '\n')" --jq .sha)"
    mode=100644
    [ -x "$local_file" ] && mode=100755
    printf '%s\t%s\t%s\n' "$path" "$mode" "$blob" >> "$TMP/entries"
    echo "$repo: $path を反映します"
  done

  if [ ! -s "$TMP/entries" ]; then
    echo "$repo: 変更なし"
    continue
  fi

  if ! {
    head="$(gh api "repos/$repo/git/ref/heads/$branch" --jq .object.sha)" &&
    base_tree="$(gh api "repos/$repo/git/commits/$head" --jq .tree.sha)" &&
    python3 - "$base_tree" "$TMP/entries" > "$TMP/tree.json" <<'PY' &&
import json, sys
base, entries = sys.argv[1], sys.argv[2]
tree = []
for line in open(entries):
    path, mode, sha = line.rstrip("\n").split("\t")
    tree.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
print(json.dumps({"base_tree": base, "tree": tree}))
PY
    tree="$(gh api "repos/$repo/git/trees" --input "$TMP/tree.json" --jq .sha)" &&
    commit="$(gh api "repos/$repo/git/commits" -f message="iOS のリリース・CI の設定を共通の雛形から反映" \
      -f tree="$tree" -f "parents[]=$head" --jq .sha)" &&
    gh api -X PATCH "repos/$repo/git/refs/heads/$branch" -f sha="$commit" --silent &&
    echo "$repo: $branch に反映しました（${commit:0:7}）"
  }; then
    # Keep going on failure so one bad repo does not block the rest
    echo "$repo: 反映に失敗しました" >&2
    failed=1
  fi
done
exit "$failed"
