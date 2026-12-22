#!/bin/bash
# Sin argumentos prueba todas las configuraciones en serie.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export LAB_DIR=${LAB_DIR:-"$here/../.lab-qemu/arm64"}
[[ -f $LAB_DIR/base.img ]] || { echo 'Ejecuta antes bash lab/prepare.sh' >&2; exit 1; }
if (( $# == 0 )); then
    set -- pi3-512m pi3-1 pi4-1 pi4-2 pi4-4 pi4-8 pi5-2 pi5-4 pi5-8 pi5-16
fi
report=$(mktemp "$LAB_DIR/resultados.XXXXXX")
echo "Resumen en $report"
failed=0
for profile; do
    echo "Probando $profile"
    if bash "$here/run.sh" "$profile"; then
        printf '%s PASS\n' "$profile" | tee -a "$report"
    else
        printf '%s FAIL\n' "$profile" | tee -a "$report"
        failed=1
    fi
done
exit "$failed"
