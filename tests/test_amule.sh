#!/usr/bin/env bash
# tests/test_amule.sh — elección entre amuleapi y amuleweb en amule.sh.
#
# No requiere root ni aMule: carga las funciones de amule.sh sin ejecutar main,
# simula el binario amuleapi y registra los comandos en vez de ejecutarlos.
#
# Uso: bash tests/test_amule.sh

# Los fragmentos entre comillas simples los expande el bash hijo, no este.
# shellcheck disable=SC2016
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT

# Copia sin .env para no leer credenciales reales.
mkdir -p "${TMP}/repo/configs/static" "${TMP}/bin"
cp -R "${REPO_ROOT}/lib" "${TMP}/repo/"
cp -R "${REPO_ROOT}/configs/static/templates" "${TMP}/repo/configs/static/"
grep -v '^main "\$@"$' "${REPO_ROOT}/scripts/30-services/amule.sh" > "${TMP}/amule_functions.sh"

fail=0
check() {  # check <descripción> <comando...>
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then
        echo "OK   $desc"
    else
        echo "FAIL $desc"
        fail=1
    fi
}

# Uso: run_case <nombre> <texto de amuleapi --help, o vacío si no está instalado>
run_case() {
    local help_text="$2" out="${TMP}/$1"
    mkdir -p "${out}"
    rm -f "${TMP}/bin/amuleapi"
    if [[ -n "${help_text}" ]]; then
        printf '#!/bin/sh\necho "%s"\nexit 1\n' "${help_text}" > "${TMP}/bin/amuleapi"
        chmod +x "${TMP}/bin/amuleapi"
    fi
    env -i PATH="${TMP}/bin:/usr/bin:/bin" HOSTNAME=pi REPO_ROOT="${TMP}/repo" OUT="${out}" \
        AMULE_PASS=FAKE-EC AMULE_WEB_PASS=FAKE-WEB LOG_FILE="${out}/log" \
        bash -c '
            source "$1"
            execute_cmd() {
                echo "$1" >> "${OUT}/commands"
                if [[ "$1" == *--set-admin-pass-stdin* ]]; then cat > "${OUT}/stdin"; fi
                if [[ "$1" == tee* ]]; then cat > "${OUT}/override"; fi
            }
            detect_web_interface
            setup_configs "${OUT}"
            if [[ "${USE_AMULEAPI}" == true ]]; then setup_amuleapi_password; fi
            write_override
        ' _ "${TMP}/amule_functions.sh" 2> "${out}/stderr"
}

# Uso: value <caso> <sección> <clave>
value() {
    awk -F= -v s="[$2]" -v k="$3" '/^\[/ {on = ($0 == s)} on && $1 == k {print $2}' "${TMP}/$1/amule.conf"
}

run_case api "--set-admin-pass-stdin"
run_case old "--set-admin-pass=<str>"
run_case web ""

check "3.2: amuleapi activo"             test "$(value api AmuleApi Enabled)" = 1
check "3.2: amuleweb inactivo"           test "$(value api WebServer Enabled)" = 0
check "3.2: puerto 4711"                 test "$(value api AmuleApi HttpPort)" = 4711
check "3.2: contraseña por stdin"        test "$(cat "${TMP}/api/stdin")" = FAKE-WEB
for case_name in old web; do
    check "${case_name}: amuleweb activo"       test "$(value "${case_name}" WebServer Enabled)" = 1
    check "${case_name}: amuleapi inactivo"     test "$(value "${case_name}" AmuleApi Enabled)" = 0
    check "${case_name}: sin contraseña de API" test ! -e "${TMP}/${case_name}/stdin"
done
for case_name in api old web; do
    check "${case_name}: contraseñas fuera de comandos y log" \
        bash -c '! grep -rqE "FAKE-(EC|WEB)" "$1/commands" "$1/stderr" "$1/log"' _ "${TMP}/${case_name}"
    check "${case_name}: plantilla sin variables pendientes" \
        bash -c '! grep -q "\${" "$1"' _ "${TMP}/${case_name}/amule.conf"
    check "${case_name}: para aMule antes de escribir" \
        bash -c 'test "$(grep -nE "systemctl stop" "$1" | cut -d: -f1)" -lt "$(grep -nE "amule.conf$" "$1" | cut -d: -f1)"' _ "${TMP}/${case_name}/commands"
    check "${case_name}: conserva UMask" grep -qx "UMask=0002" "${TMP}/${case_name}/override"
done

if [[ "$fail" -eq 0 ]]; then
    echo "PASS: todos los asserts."
else
    echo "FAIL: hay asserts en rojo."
fi
exit "$fail"
