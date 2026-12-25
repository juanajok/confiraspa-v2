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
7z e -y boot kernel8.img bcm2710-rpi-3-b.dtb bcm2711-rpi-4-b.dtb >/dev/null
gzip -dc kernel8.img > Image
if ! command -v qemu-system-aarch64 >/dev/null || ! command -v fdtput >/dev/null; then
    apt-get download qemu-system-arm device-tree-compiler libfdt1
    for package in qemu-system-arm*.deb device-tree-compiler*.deb libfdt1*.deb; do
        dpkg-deb -x "$package" tools
    done
fi
bash "$repo/lab/packages.sh"
dpkg-deb -x debs/linux-image-[0-9]*.deb kernel
dpkg-deb -x busybox-static*.deb bb
bash "$repo/lab/virt.sh"
bash "$repo/lab/build.sh"
