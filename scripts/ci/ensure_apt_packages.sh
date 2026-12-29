#!/usr/bin/env bash
# Make sure the named Debian packages are installed before a CI step needs them.
#
#   scripts/ci/ensure_apt_packages.sh PACKAGE...
#
# A self-hosted runner can have them preinstalled and forbid sudo, so nothing is installed when
# nothing is missing. Otherwise apt installs the missing ones. If that isn't allowed, a missing zsh
# is unpacked into the job's temporary folder and put on PATH: the tests only run `zsh -c`, which
# needs nothing else from the package. Any other missing package fails the job and is named, so
# whoever runs the machine knows what to add.
set -euo pipefail

# A package also counts as installed when another one provides it: Debian 13 and Ubuntu 24.04
# renamed libraries such as libgtk-3-0 to libgtk-3-0t64 and kept the old name as a provided one.
installed="$(dpkg-query -W -f '${db:Status-Status}\t${Package}, ${Provides}\n' \
  | sed -n 's/^installed\t//p' | tr ',' '\n' | sed 's/^ *//; s/[ :(].*//')"

missing=()
for package in "$@"; do
  grep -qxF -- "$package" <<<"$installed" || missing+=("$package")
done

if [ "${#missing[@]}" -eq 0 ]; then
  echo "All $# packages are already installed."
  exit 0
fi

# apt checks the archive's signature on the index and the package's hash, as an install would.
unpack_zsh() {
  local dir="$RUNNER_TEMP/unpacked-zsh"
  local options=(-o "Dir::State::Lists=$dir/lists" -o "Dir::Cache=$dir/cache")
  mkdir -p "$dir/lists/partial" "$dir/cache/archives/partial" "$dir/root"
  (cd "$dir" && apt-get "${options[@]}" update -qq && apt-get "${options[@]}" download zsh) || return 1
  dpkg-deb -x "$dir"/zsh_*.deb "$dir/root" || return 1
  local bin
  for bin in "$dir/root/usr/bin" "$dir/root/bin"; do
    if [ "$("$bin/zsh" -fc 'echo works' 2>/dev/null)" = works ]; then
      echo "$bin" >> "$GITHUB_PATH"
      echo "zsh is unpacked for this job in $bin."
      return 0
    fi
  done
  return 1
}

echo "Missing packages: ${missing[*]}"
if ! sudo -n true 2>/dev/null && [ "${missing[*]}" = zsh ] && unpack_zsh; then
  exit 0
fi
if ! { sudo -n apt-get update -qq && sudo -n apt-get install --no-install-recommends -y "${missing[@]}"; }; then
  echo "::error::This runner can't install packages. Add these to the machine: ${missing[*]}"
  exit 1
fi
