#!/bin/bash
set -euo pipefail
grep -q 'systemd.unit=lab-confitura.service' /proc/cmdline || exit 1
cd /lab
umask 077
export PYTHONUNBUFFERED=1 # Muestra cada comprobación al pasar, también si se agota el tiempo.
trap 'echo LAB_FAIL line=$LINENO; journalctl -u dbus.service -u confitura.service -u confitura-executor.service -u confitura-format.service -u confitura-app.service -u confitura-backup.service -u confitura-backup-daily.service -u confitura-update.service -u confitura-recover.service -u smbd.service -n 40 --no-pager; systemctl --no-block poweroff' ERR
printf 'LAB_MODEL %s\n' "$(tr -d '\0' </proc/device-tree/model)"
grep MemTotal /proc/meminfo
uname -r
grep VERSION_CODENAME /etc/os-release
ip link set lo up
date -s "@$(cat epoch)" >/dev/null
if [[ ! -e /lab/installed ]]; then
    echo LAB_INSTALL
    export DEBIAN_FRONTEND=noninteractive
    if grep -q lab.update /proc/cmdline; then
        # Clave de ensayo con la que se firman las versiones que publica lab/update.py.
        openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out release.key
        openssl pkey -in release.key -pubout -out deploy/release.pem
    fi
    bash deploy/install.sh 2>&1 | tee /run/install.log | grep --line-buffered -v 'Código'
    echo LAB_HTTPS
    if grep -q lab.update /proc/cmdline; then
        touch /lab/installed
        date +%s >epoch # Sin esto, el segundo arranque sería anterior al certificado.
        echo LAB_REBOOT
        python3 check.py update # Termina con un corte brusco, sin apagar.
        exit 1
    fi
    python3 check.py setup
    echo LAB_REINSTALL
    bash deploy/install.sh > /run/repeat.log 2>&1
    python3 check.py repeat
    date +%s >epoch
    touch /lab/installed
    sync
    echo LAB_REBOOT
    if grep -q virt /proc/device-tree/model; then
        python3 check.py cut # Termina con un corte brusco, sin apagar.
    fi
    systemctl --no-block reboot
else
    for _ in {1..60}; do
        if systemctl is-active --quiet confitura.service; then break; fi
        sleep 1
    done
    systemctl is-active confitura.service
    systemctl is-enabled confitura.service confitura-executor.service confitura-executor.socket
    if grep -q lab.update /proc/cmdline; then
        python3 check.py recovered
    else
        python3 check.py reboot
    fi
    echo LAB_PASS
    systemctl --no-block poweroff
fi
