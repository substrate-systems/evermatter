#!/usr/bin/env bash
# Compare the versions of the libraries that the images build from source with the releases of their makers, and keep
# one issue open for each library that can move (.github/workflows/source-build-releases.yml). With --print it only prints.
set -euo pipefail
cd "$(dirname "$0")/.."

pinned() {
  local version
  version=$(sed -n "s/^ARG $1=//p" Dockerfile)
  [[ "$version" =~ ^[0-9]+(\.[0-9]+)+$ ]] || { echo "the Dockerfile pins no single $1" >&2; return 1; }
  echo "$version"
}

# The newest tag of the repository $1 that starts with $2 and is a plain version after the prefix $3.
newest() {
  local tags version
  tags=$(gh api --paginate "repos/$1/git/matching-refs/tags/$2" --jq '.[].ref') || return 1  # part of a list has no newest tag
  version=$(sed -nE "s|^refs/tags/$3([0-9]+(\.[0-9]+)+)\$|\1|p" <<< "$tags" | sort -V | tail -n 1)
  [ -n "$version" ] || { echo "$1 answered with no release" >&2; return 1; }
  echo "$version"
}

compare() {
  local name=$1 pin new label title open number old
  pin=$(pinned "$2")
  new=$(newest "$3" "$4" "$5")
  echo "$name: the images build $pin, the newest release$6 is $new"
  [ "$print" = no ] || return 0
  label="source-build-${name,,}"
  open=$(gh issue list --label "$label" --state open --limit 1 --json number,title --jq '.[] | "\(.number) \(.title)"')
  read -r number old <<< "$open"
  if [ "$(printf '%s\n' "$pin" "$new" | sort -V | tail -n 1)" = "$pin" ]; then
    [ -z "$number" ] || gh issue close "$number" --comment "The images build $name $pin."
    return 0
  fi
  title="Move $name in the images to $new"
  if [ -z "$number" ]; then
    gh label create "$label" --force --color D4C5F9 --description "The images can move to a new release of $name"
    gh issue create --label "$label" --title "$title" --body "docs/runbooks/cloud-media.md says how."
  elif [ "$old" != "$title" ]; then
    # Only a comment tells the people who watch the issue.
    gh issue edit "$number" --title "$title"
    gh issue comment "$number" --body "$name $new is out."
  fi
}

print=no
[ "${1:-}" != --print ] || print=yes
# PyAV is built for one major version of FFmpeg, so only that one is compared.
ffmpeg=$(pinned FFMPEG_VERSION)
compare FFmpeg FFMPEG_VERSION FFmpeg/FFmpeg "n${ffmpeg%%.*}." n " of major version ${ffmpeg%%.*}"
compare libheif LIBHEIF_VERSION strukturag/libheif v v ""
compare libde265 LIBDE265_VERSION strukturag/libde265 v v ""
