#!/bin/bash
# Todo queda en el directorio de trabajo. Sin sudo, montajes ni dispositivos físicos.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
export LAB_DIR=${LAB_DIR:-"$repo/.lab-qemu/arm64"}
umask 077
mkdir -p "$LAB_DIR"
cd "$LAB_DIR"
mkdir -p "$PWD/tmp"
export TMPDIR="$PWD/tmp" TMP="$PWD/tmp" TEMP="$PWD/tmp"
LAB_DIR=$PWD
[[ -O . && $EUID -ne 0 ]] || { echo 'Usa una carpeta propia y un usuario normal.' >&2; exit 1; }
if [[ -f base.img ]]; then
    echo 'La imagen ya está preparada. Usa bash lab/build.sh para actualizar el código.'
    exit 0
fi
image=2026-12-18-raspios-trixie-arm64-lite.img
url=https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-18
if [[ ! -s $image.xz ]]; then
    curl -fL --retry 3 "$url/$image.xz" -o "$image.xz.part"
    mv "$image.xz.part" "$image.xz"
fi
echo "f825dceb1d0e3429b920a51cd21fb41a20d806e1f4c13290830c320729cc9ccf  $image.xz" | sha256sum -c -
xz -dc "$image.xz" > "$image"
dd if="$image" of=boot bs=1M skip=8 count=512 status=none
dd if="$image" of=root bs=1M skip=520 status=none
7z e -y boot kernel8.img bcm2710-rpi-3-b.dtb bcm2711-rpi-4-b.dtb >/dev/null
gzip -dc kernel8.img > Image
if ! command -v qemu-system-aarch64 >/dev/null || ! command -v fdtput >/dev/null; then
    apt-get download qemu-system-arm device-tree-compiler libfdt1
    for package in qemu-system-arm*.deb device-tree-compiler*.deb libfdt1*.deb; do
        dpkg-deb -x "$package" tools
    done
fi
debugfs -R 'dump /var/lib/dpkg/status status' root
debugfs -R 'dump /usr/share/keyrings/debian-archive-keyring.pgp debian.gpg' root
mkdir -p keys
cp debian.gpg keys/debian.gpg
mkdir -p lists/partial debs/partial empty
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
guest_apt -d -y --no-install-recommends install python3-aiohttp linux-image-arm64
guest_apt download busybox-static
dpkg-deb -x debs/linux-image-[0-9]*.deb kernel
dpkg-deb -x busybox-static*.deb bb
bash "$repo/lab/virt.sh"
bash "$repo/lab/build.sh"
