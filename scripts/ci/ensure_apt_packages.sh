#!/usr/bin/env bash
# Make sure the named Debian packages are installed before a CI step needs them.
#
#   scripts/ci/ensure_apt_packages.sh PACKAGE...
#
# A self-hosted runner can have them preinstalled and forbid sudo, so nothing is installed when
# nothing is missing. Otherwise apt installs the missing ones, and if that isn't allowed the job
# fails and names them, so whoever runs the machine knows what to add.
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

echo "Missing packages: ${missing[*]}"
if ! { sudo -n apt-get update -qq && sudo -n apt-get install --no-install-recommends -y "${missing[@]}"; }; then
  echo "::error::This runner can't install packages. Add these to the machine: ${missing[*]}"
  exit 1
fi
