#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 <github_repo_url>"
  echo "Example: $0 https://github.com/<user>/<repo>.git"
  exit 1
fi

REPO_URL="$1"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"

if [[ "$BRANCH" != "main" ]]; then
  echo "Current branch is '$BRANCH'. Switching to 'main'..."
  git checkout main
fi

if git remote get-url origin >/dev/null 2>&1; then
  CURRENT_URL="$(git remote get-url origin)"
  if [[ "$CURRENT_URL" != "$REPO_URL" ]]; then
    echo "Updating origin:"
    echo "  from: $CURRENT_URL"
    echo "  to:   $REPO_URL"
    git remote set-url origin "$REPO_URL"
  fi
else
  echo "Adding origin: $REPO_URL"
  git remote add origin "$REPO_URL"
fi

echo "Pushing main branch..."
git push -u origin main

echo "Done."
