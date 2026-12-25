#!/bin/bash
set -euo pipefail
grep -q 'systemd.unit=confitura-lab.service' /proc/cmdline || exit 1
cd /lab
umask 077
export PYTHONUNBUFFERED=1 # Muestra cada comprobación al pasar, también si se agota el tiempo.
trap 'echo LAB_FAIL line=$LINENO; journalctl -u dbus.service -u confitura.service -u confitura-executor.service -u confitura-format.service -u confitura-app.service -u confitura-backup.service -u confitura-backup-daily.service -u smbd.service -n 40 --no-pager; systemctl --no-block poweroff' ERR
printf 'LAB_MODEL %s\n' "$(tr -d '\0' </proc/device-tree/model)"
grep MemTotal /proc/meminfo
uname -r
grep VERSION_CODENAME /etc/os-release
ip link set lo up
date -s "@$(cat epoch)" >/dev/null
if [[ ! -e /lab/installed ]]; then
    echo LAB_INSTALL
    export DEBIAN_FRONTEND=noninteractive
    bash deploy/install.sh 2>&1 | tee /run/install.log | grep --line-buffered -v 'Código'
    echo LAB_HTTPS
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
    systemctl is-enabled confitura.service confitura-executor.service confitura-executor.socket
    for _ in {1..60}; do
        if systemctl is-active --quiet confitura.service; then break; fi
        sleep 1
    done
    systemctl is-active confitura.service
    python3 check.py reboot
    echo LAB_PASS
    systemctl --no-block poweroff
fi
