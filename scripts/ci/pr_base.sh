#!/usr/bin/env bash
# Print the commit a pull request's changes are judged against.
#
#   base="$(scripts/ci/pr_base.sh)"
#
# Normally the base branch tip: the merge commit's first parent. A pull request that brings the fork up to date
# with upstream also carries months of upstream's commits, which upstream's own CI has already judged against
# upstream's main. `.github/upstream-base` names the upstream commit merged in; a pull request that changes that
# file is judged against that commit, so what is checked is everything the fork adds on top of it.
set -euo pipefail

marker=.github/upstream-base
tip="$(git rev-parse 'HEAD^1')"
upstream="$(git show "HEAD:$marker" 2>/dev/null || true)"
if [ -z "$upstream" ] || [ "$upstream" = "$(git show "$tip:$marker" 2>/dev/null || true)" ]; then
  echo "$tip"
  exit 0
fi
if ! [[ "$upstream" =~ ^[0-9a-f]{40}$ ]]; then
  echo "::error file=$marker::must hold one full commit id" >&2
  exit 1
fi
git cat-file -e "$upstream^{commit}" 2>/dev/null || git fetch --quiet --no-tags --depth=1 origin "$upstream" >&2
echo "Judging this upstream sync against upstream $upstream, not $tip" >&2
echo "$upstream"
