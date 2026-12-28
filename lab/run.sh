#!/bin/bash
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "${LAB_DIR:-$repo/.lab-qemu/arm64}"
mkdir -p "$PWD/tmp"
export TMPDIR="$PWD/tmp" TMP="$PWD/tmp" TEMP="$PWD/tmp"
export PATH="$PWD/tools/usr/bin:$PATH"
export LD_LIBRARY_PATH="$PWD/tools/usr/lib/x86_64-linux-gnu"
profile=${1:-pi3-1}
# actualizar prueba solo la actualización de Confitura, con un corte a mitad.
mode=${2:-completo}
[[ $mode == completo || ( $mode == actualizar && $profile != pi3-* && $profile != pi4-1 ) ]] || {
    echo "Uso: run.sh PERFIL [actualizar]. La actualización se prueba en los perfiles virt." >&2; exit 2; }
[[ -O . && $EUID -ne 0 ]] || exit 1
umask 077
exec 8>base.lock
flock -n -s 8 || { echo 'Se está preparando la imagen.' >&2; exit 1; }
for file in deploy/{install.sh,confitura,confitura.service,confitura-executor.service,confitura-executor.socket,confitura-format.service,confitura-app.service,confitura-backup.service,confitura-backup-daily.service,confitura-backup-daily.timer,confitura-update.service,confitura-trash.service,confitura-trash.timer,confitura.conf,52confitura-parches,package.sh} src/confitura/{__init__,__main__,account,apps,backup,catalog,client,executor,formatting,jobs,mounts,release,server,settings,storage,system,transmission,update,wizard,apply}.py src/confitura/VERSION web/{panel.html,panel.css,panel.js,horizonte.css} forge/catalog.json; do
    if ! cmp -s "$repo/$file" "payload/$file"; then
        echo "La imagen no contiene la versión actual de $file. Ejecuta bash lab/build.sh." >&2
        exit 1
    fi
done
case "$profile" in
    pi3-1|pi3-512m) machine=raspi3b; dt=bcm2710-rpi-3-b; early=0x3f201000 ;;
    pi4-1) machine=raspi4b; dt=bcm2711-rpi-4-b; early=0xfe201000 ;;
    pi4-2|pi4-4|pi4-8) machine=virt; cpu=cortex-a72 ;;
    pi5-2|pi5-4|pi5-8|pi5-16) machine=virt; cpu=cortex-a76 ;;
    *) echo "Perfil desconocido: $profile" >&2; exit 2 ;;
esac
name=$profile
if [[ $mode == actualizar ]]; then name=actualizar-$profile; fi
dir=$(mktemp -d "$PWD/$name.XXXXXX")
echo "$dir"
if [[ $machine == virt ]]; then
    args=(-machine virt -cpu "$cpu" -smp 4 -m "${profile#*-}G" -kernel kernel/boot/vmlinuz-* -initrd initrd.img)
    qemu-system-aarch64 "${args[@]}" -machine "dumpdtb=$dir/virt.dtb" -display none -nic none
    fdtput -t s "$dir/virt.dtb" / model "Raspberry Pi ${profile:2:1} (simulated QEMU virt)"
    args+=(-dtb "$dir/virt.dtb")
    drive=none,id=lab
    # Disco de datos desechable para la vista previa de montajes.
    truncate -s 64M "$dir/data"
    /usr/sbin/mkfs.ext4 -q -L lab-datos -U 11111111-1111-4111-8111-111111111111 "$dir/data"
    # Disco sin contenido para el formateo y las copias, que exigen 1 GiB libre.
    truncate -s 3G "$dir/blank"
    # Linux numera los discos virtio en orden inverso. El último debe ser vda, que monta lab/init.
    args+=(-drive "file=$dir/blank,if=none,id=blank,format=raw" -device "virtio-blk-device,drive=blank,serial=lab-blank"
           -drive "file=$dir/data,if=none,id=data,format=raw" -device "virtio-blk-device,drive=data,serial=lab-data"
           -device "virtio-blk-device,drive=lab")
    cmd="console=ttyAMA0 root=/dev/vda2"
else
    cp "$dt-lab.dtb" "$dir/board.dtb"
    args=(-machine "$machine" -kernel Image -dtb "$dir/board.dtb")
    drive=sd
    cmd="earlycon=pl011,mmio32,$early console=ttyAMA1,115200 root=PARTUUID=2956d574-02 rootwait"
    if [[ $profile == pi3-512m ]]; then cmd+=" mem=512M"; fi
    if [[ $profile == pi4-1 ]]; then cmd+=" mem=1G"; fi
fi
if [[ $profile == pi3-512m ]]; then
    mib=512
else
    mib=$(( ${profile#*-} * 1024 ))
fi
cmd+=" rw systemd.unit=lab-confitura.service systemd.show_status=yes systemd.firstboot=no"
for unit in systemd-udev-trigger.service timers.target regenerate_ssh_host_keys.service \
            apparmor.service ldconfig.service rpi-resize.service systemd-binfmt.service \
            systemd-random-seed.service; do
    cmd+=" systemd.mask=$unit"
done
if [[ $mode == actualizar ]]; then cmd+=" lab.update"; fi
cmd+=" cloud-init=disabled fsck.mode=skip panic=5"
qemu-img create -q -f qcow2 -F raw -b "$PWD/base.img" "$dir/disk"
for phase in install reboot; do
    if [[ $phase == reboot ]]; then
        cmd+=" systemd.wants=confitura.service systemd.wants=confitura-executor.service"
        # En una Raspberry la inicia multi-user.target, que el ensayo no usa.
        if [[ $mode == actualizar ]]; then cmd+=" systemd.wants=confitura-recover.service"; fi
        # systemd necesita los UUID al arrancar para montar el disco de datos.
        if [[ $machine == virt ]]; then
            cmd=${cmd/ systemd.mask=systemd-udev-trigger.service/}
            cmd+=" systemd.wants=smbd.service"
        fi
    fi
    log="$dir/$phase.log"
    timeout 5400 nice -n 10 qemu-system-aarch64 "${args[@]}" -accel tcg,thread=single -display none -nic none -monitor none -serial stdio -no-reboot \
        -drive "file=$dir/disk,if=$drive,format=qcow2" -append "$cmd" >"$log" 2>&1
    grep 'LAB_' "$log"
    if grep -q LAB_FAIL "$log"; then exit 1; fi
    # MemTotal descuenta las reservas. Detecta perfiles duplicados o ignorados.
    awk -v expected="$mib" '/LAB_OK / {
        mib=$(NF-1)/1024
        if (mib < expected*0.75 || mib > expected) exit 1
        found++
    } END {if (!found) exit 1}' "$log"
    if [[ $phase == install ]]; then grep -q LAB_REBOOT "$log"; else grep -q LAB_PASS "$log"; fi
done
