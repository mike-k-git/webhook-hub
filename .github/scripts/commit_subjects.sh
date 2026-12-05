#!/usr/bin/env bash

usage() {
  printf "commit_subjects.sh <message-file>\ncommit_subjects.sh --range <base>..<head>\n" >&2
  exit 2
}

TYPES='feat|fix|test|refactor|docs|chore'
RULE="^(${TYPES})(\([a-z0-9-]+\))?!?: .+\$"
FIXUP='^(fixup|squash|amend)! '

check() {
  local subject="$1" allow_fixup="$2"
  if "$allow_fixup" && printf "%s\n" "$subject" | grep -Eq "$FIXUP"; then
    return 0
  elif printf "%s\n" "$subject" | grep -Eq "$RULE"; then
    return 0
  else
    printf "%s\n" "$subject" >&2
    return 1
  fi
}

set -eou pipefail

[ $# -ge 1 ] || usage

if [ "$1" = "--range" ]; then
  if [ "${2:-}" = "" ]; then usage; fi
  bad=0
  subjects=$(git log --format=%s "$2")
  while IFS= read -r subject; do
    if [ "$subject" = "" ]; then continue; fi
    if ! check "$subject" false; then bad=1; fi
  done <<<"$subjects"
  exit "$bad"
else
  subject=$(grep -m 1 -Ev '^(#|$)' "$1")
  if ! check "$subject" true; then exit 1; fi
fi
