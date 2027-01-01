#!/bin/sh
# Installs a released Blood and puts it on PATH for the next steps.
# Usage: install-blood.sh VERSION SYSTEM SHA256
set -eu
archive="blood-$1-$2.tar.gz"
target="$RUNNER_TEMP/blood"
mkdir -p "$target"
curl -fsSL --retry 3 -o "$RUNNER_TEMP/$archive" \
  "https://github.com/anomalyco/blood/releases/download/v$1/$archive"
if command -v sha256sum >/dev/null; then
  echo "$3  $RUNNER_TEMP/$archive" | sha256sum -c -
else
  echo "$3  $RUNNER_TEMP/$archive" | shasum -a 256 -c -
fi
tar -xzf "$RUNNER_TEMP/$archive" -C "$target"
echo "$target" >>"$GITHUB_PATH"
"$target/blood" --version
