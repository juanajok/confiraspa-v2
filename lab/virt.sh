#!/bin/bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "${LAB_DIR:-$repo/.lab-qemu/arm64}"
mkdir -p "$PWD/tmp"
export TMPDIR="$PWD/tmp" TMP="$PWD/tmp" TEMP="$PWD/tmp"
mkdir -p initrd/{bin,dev,sys,proc,root}
cp bb/usr/bin/busybox initrd/bin/
install -m 755 "$repo/lab/init" initrd/init
for driver in crc32c_generic crc16 mbcache jbd2 ext4 virtio_mmio virtio_blk; do
    xz -dc "$(find kernel -name "$driver.ko.xz" -print -quit)" >"initrd/$driver.ko"
done
(cd initrd && find . | cpio --quiet -o -H newc) >initrd.img
