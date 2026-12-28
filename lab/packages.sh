#!/bin/bash
# Descarga los paquetes ARM64 del ensayo, resueltos para la imagen oficial. Se puede repetir.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "${LAB_DIR:-$repo/.lab-qemu/arm64}"
mkdir -p "$PWD/tmp"
export TMPDIR="$PWD/tmp" TMP="$PWD/tmp" TEMP="$PWD/tmp"
[[ -O . && $EUID -ne 0 ]] || { echo 'Usa una carpeta propia y un usuario normal.' >&2; exit 1; }
umask 077
image=2026-12-18-raspios-trixie-arm64-lite.img
dd if="$image" of=packages.root bs=1M skip=520 status=none
debugfs -R 'dump /var/lib/dpkg/status status' packages.root
debugfs -R 'dump /usr/share/keyrings/debian-archive-keyring.pgp debian.gpg' packages.root
rm packages.root
mkdir -p keys lists/partial debs/partial empty
cp debian.gpg keys/debian.gpg
printf 'Dir::Etc::parts "%s/empty";\nDir::Etc::main "/dev/null";\nDir::Cache "%s";\n' "$PWD" "$PWD" > apt.conf
echo "deb [arch=arm64] https://deb.debian.org/debian trixie main" >sources.list
guest_apt() {
    APT_CONFIG="$PWD/apt.conf" apt-get -o Dir::Etc::sourcelist="$PWD/sources.list" \
      -o Dir::Etc::trustedparts="$PWD/keys" -o Dir::Etc::trusted="$PWD/empty/unused.gpg" \
      -o Dir::Etc::sourceparts=- -o Dir::State::status="$PWD/status" \
      -o Dir::State::lists="$PWD/lists" -o Dir::Cache::archives="$PWD/debs" \
      -o APT::Architecture=arm64 -o Acquire::Languages=none "$@"
}
guest_apt update -o APT::Update::Error-Mode=any
guest_apt -d -y --no-install-recommends install python3-aiohttp linux-image-arm64 samba smbclient unattended-upgrades transmission-daemon
if [[ ! -d bb ]]; then
    guest_apt download busybox-static
fi
