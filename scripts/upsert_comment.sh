#!/usr/bin/env bash
# Post a comment on an issue or pull request, or update the one posted earlier.
#
#   GH_TOKEN=... REPO=owner/name upsert_comment.sh NUMBER FILE
#
# The first line of FILE is a hidden marker (<!-- ... -->) that identifies the
# earlier comment. An empty FILE does nothing.
set -euo pipefail

number=$1 file=$2
if [ ! -s "$file" ]; then
  echo "Nothing to post on #$number"
  exit 0
fi
MARKER=$(head -n 1 "$file")
export MARKER

ids=$(gh api --paginate "repos/$REPO/issues/$number/comments" \
  --jq '.[] | select(.user.login == "github-actions[bot]" and (.body | startswith(env.MARKER))) | .id')
id=${ids%%$'\n'*}
if [ -n "$id" ]; then
  gh api -X PATCH "repos/$REPO/issues/comments/$id" -F "body=@$file" > /dev/null
  echo "Updated comment $id on #$number"
else
  gh api "repos/$REPO/issues/$number/comments" -F "body=@$file" > /dev/null
  echo "Commented on #$number"
fi
