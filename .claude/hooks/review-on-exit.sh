#!/usr/bin/env bash
# Reviews uncommitted changes with a cheap model when a Claude Code session ends.

# The review's own claude process inherits this, so its SessionEnd hook exits here.
[ -n "$FINALLY_REVIEW_RUNNING" ] && exit 0
export FINALLY_REVIEW_RUNNING=1

cd "${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}" || exit 0

exclude=(':!planning/REVIEW.md' ':!*.env*' ':!*.db' ':!*.pem' ':!*.key')
[ -z "$(git status --porcelain -- . "${exclude[@]}")" ] && exit 0

out=planning/REVIEW.md
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

{
  echo "## git status"
  git status --short -- . "${exclude[@]}"
  echo
  echo "## diff vs HEAD"
  git diff HEAD -- . "${exclude[@]}"
  git ls-files --others --exclude-standard -- . "${exclude[@]}" | head -50 | while IFS= read -r f; do
    echo
    echo "## new file: $f"
    head -c 20000 "$f"
  done
} | head -c 150000 | claude -p --model haiku --max-turns 3 \
  "You are reviewing uncommitted changes in the FinAlly project (see planning/PLAN.md for the spec). The git status, diff and new-file contents are on stdin; do not use tools. Write a concise markdown code review with sections: Summary, Bugs and risks, Suggestions. Output only the markdown." \
  > "$tmp" 2>/dev/null

if [ -s "$tmp" ]; then
  { echo "_Auto-review of uncommitted changes, $(date '+%Y-%m-%d %H:%M')_"; echo; cat "$tmp"; } > "$out"
fi
