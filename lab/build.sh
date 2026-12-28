#!/bin/bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "${LAB_DIR:-$repo/.lab-qemu/arm64}"
mkdir -p "$PWD/tmp"
export TMPDIR="$PWD/tmp" TMP="$PWD/tmp" TEMP="$PWD/tmp"
[[ -O . && $EUID -ne 0 ]] || exit 1
umask 077
exec 8>base.lock
flock -n -x 8 || { echo 'Hay máquinas en ejecución.' >&2; exit 1; }
image=2026-12-18-raspios-trixie-arm64-lite.img
export LD_LIBRARY_PATH="$PWD/tools/usr/lib/x86_64-linux-gnu"
export PATH="$PWD/tools/usr/bin:$PATH"
mkdir -p payload/{web,src/confitura,deploy,debs,forge}
cp "$repo"/web/{panel.html,panel.js,panel.css,horizonte.css} payload/web/
cp "$repo"/src/confitura/{__init__,__main__,account,apps,backup,catalog,client,executor,formatting,jobs,mounts,release,server,settings,storage,system,transmission,update,wizard,apply}.py "$repo"/src/confitura/VERSION payload/src/confitura/
cp "$repo"/deploy/{install.sh,confitura,confitura.service,confitura-executor.service,confitura-executor.socket,confitura-format.service,confitura-app.service,confitura-backup.service,confitura-backup-daily.service,confitura-backup-daily.timer,confitura-update.service,confitura-trash.service,confitura-trash.timer,confitura.conf,52confitura-parches,package.sh} payload/deploy/
cp "$repo"/forge/catalog.json payload/forge/
cp "$repo"/LICENSE payload/
cp "$repo"/lab/{check.py,samba.py,transmission.py,update.py,guest.sh,probe.py,slow.py} payload/
for package in debs/*.deb; do
    if [[ $package == */linux-image* ]]; then continue; fi
    name=${package##*/}
    # apt descodifica %3a en las rutas file: y no encontraría el archivo.
    cp "$package" "payload/debs/${name/\%3a/.}"
done
ls payload/debs/samba_*.deb payload/debs/unattended-upgrades_*.deb payload/debs/transmission-daemon_*.deb >/dev/null || { echo 'Faltan paquetes. Ejecuta bash lab/packages.sh.' >&2; exit 1; }
chmod 644 payload/debs/*.deb
# Dos versiones posteriores de ensayo, con todas sus bibliotecas, para probar la actualización.
for lab in lab1 lab2; do
    mkdir -p "payload/$lab"
    for package in debs/*samba4* debs/*4.22*dfsg*; do
        name=${package##*/}
        rm -rf repack
        dpkg-deb -R "$package" repack
        sed -i "/^Version:\|^Depends:\|^Pre-Depends:\|^Breaks:\|^Replaces:\|^Provides:/s/dfsg-\([0-9]*+deb13u[0-9]*\)/dfsg-\1+$lab/g" repack/DEBIAN/control
        dpkg-deb --root-owner-group -Zgzip -z1 -b repack "payload/$lab/${name%%_*}_$lab.deb" >/dev/null
    done
    rm -rf repack
    chmod 644 "payload/$lab"/*.deb
    (cd "payload/$lab" && dpkg-scanpackages . /dev/null >Packages && chmod 644 Packages)
done
date +%s >payload/epoch
(cd payload/debs && dpkg-scanpackages . /dev/null >Packages && chmod 644 Packages)
echo 'deb [trusted=yes] file:/lab/debs ./' >source
echo 'proc /proc proc defaults 0 0' >fstab
chmod 644 fstab # Como en Raspberry Pi OS. El panel lo lee sin root.
: >empty-id
dd if="$image" of=root bs=1M skip=520 status=none
# En una Raspberry la partición se amplía en el primer arranque. Aquí se hace antes.
truncate -s 3500M root
code=0
/usr/sbin/e2fsck -fp root >/dev/null || code=$?
if (( code > 1 )); then exit "$code"; fi
/usr/sbin/resize2fs root 2>/dev/null >/dev/null
{
    echo 'rm /usr/lib/systemd/system.conf.d/40-rpi-enable-watchdog.conf'
    echo 'rm /usr/lib/systemd/system-generators/rpi-swap-generator'
    echo 'rm /etc/machine-id'
    echo 'write empty-id /etc/machine-id'
    echo 'rm /etc/fstab'
    echo 'write fstab /etc/fstab'
    echo 'rm /etc/apt/sources.list'
    echo 'rm /etc/apt/sources.list.d/debian.sources'
    echo 'rm /etc/apt/sources.list.d/raspi.sources'
    echo 'write source /etc/apt/sources.list'
    echo 'write guest.service /etc/systemd/system/lab-confitura.service'
    echo "mkdir /lab"
    find payload -mindepth 1 -type d -printf 'mkdir /lab/%P\n'
    find payload -type f -printf 'write %p /lab/%P\n'
} >commands
install -m 0644 "$repo/lab/guest.service" guest.service
debugfs -w -f commands root >debug.log 2>debug.err
if grep -v '^debugfs ' debug.err; then exit 1; fi
dd if="$image" of=card.new bs=1M count=520 status=none
dd if=root of=card.new bs=1M seek=520 conv=notrunc,sparse status=none
truncate -s 4G card.new
echo ', +' | /usr/sbin/sfdisk --quiet --no-reread --no-tell-kernel -N 2 card.new
mv card.new base.img
: >root
for dt in bcm2710-rpi-3-b bcm2711-rpi-4-b; do
    cp "$dt.dtb" "$dt-lab.dtb"
    fdtput -t s "$dt-lab.dtb" /soc/serial@7e201000/bluetooth status disabled
done
