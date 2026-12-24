#!/usr/bin/env bash
# tests/test_zascarr.sh — scripts/30-services/zascarr.sh frente a un bootstrap
# de ZascArr SIMULADO que devuelve cada código del contrato BL-INST1 (§5).
#
# No toca el sistema: ZASCARR_ROOT apunta a un directorio temporal, git,
# docker, systemctl y mountpoint son stubs en PATH, y las funciones de lib/
# con efectos (validate_root, wait_for_service, check_disk_space,
# ensure_package) se sustituyen tras cargar el script.
#
# Uso: bash tests/test_zascarr.sh
#
# SC2016: las aserciones se pasan entre comillas simples a propósito, para
#         evaluarlas (eval) después de cada ejecución, no al escribirlas.
# SC2329: los stubs y helpers se invocan desde el script cargado o vía eval.
# shellcheck disable=SC2016,SC2329

set -euo pipefail

REAL_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="${REAL_REPO}/scripts/30-services/zascarr.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
fail=0

# --- Confiraspa aislado: lib/ real, .env de prueba (nunca el .env real) -----
CONFI="${TMP}/confi"
mkdir -p "${CONFI}"
ln -s "${REAL_REPO}/lib" "${CONFI}/lib"

LIB_DIR="${TMP}/media/WD Elements/Tebeos"     # con espacio a propósito
DL_DIR="${TMP}/media/DiscoDuro/torrents/completos"
BK_DIR="${TMP}/media/Backup"
mkdir -p "${LIB_DIR}" "${DL_DIR}" "${BK_DIR}"

write_env() {
    cat > "${CONFI}/.env" <<EOF
DIR_COMICS="${LIB_DIR}"
DIR_TORRENTS="${DL_DIR}"
PATH_BACKUP="${BK_DIR}"
ARR_USER="media"
ARR_GROUP="media"
EOF
    # Líneas extra (overrides por caso)
    local line
    for line in "$@"; do
        printf '%s\n' "${line}" >> "${CONFI}/.env"
    done
}

# --- Stubs de comandos externos ---------------------------------------------
BIN="${TMP}/bin"
mkdir -p "${BIN}"
CALLS="${TMP}/calls.log"

cat > "${BIN}/systemctl" <<'EOF'
#!/usr/bin/env bash
echo "systemctl $*" >> "${CALLS}"
if [[ "$1" == "is-enabled" ]]; then
    echo "${FAKE_TIMER_STATE:-disabled}"
    [[ "${FAKE_TIMER_STATE:-disabled}" == "enabled" ]]
    exit
fi
exit 0
EOF
cat > "${BIN}/mountpoint" <<'EOF'
#!/usr/bin/env bash
exit "${FAKE_MOUNTPOINT_RC:-0}"
EOF
cat > "${BIN}/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "${CALLS}"
exit 0
EOF
# git clone: copia el fixture del repo de ZascArr al destino.
cat > "${BIN}/git" <<'EOF'
#!/usr/bin/env bash
echo "git $*" >> "${CALLS}"
if [[ "$1" == "clone" ]]; then
    [[ "${FAKE_GIT_RC:-0}" -eq 0 ]] || exit "${FAKE_GIT_RC}"
    dest="${@: -1}"
    cp -a "${FIXTURE_REPO}" "${dest}"
fi
exit 0
EOF
chmod +x "${BIN}"/*

# --- Fixture: repo de ZascArr con bootstrap SIMULADO -------------------------
make_fixture() {
    local dir="$1" with_contract="$2"
    mkdir -p "${dir}/.git" "${dir}/scripts"
    if [[ "${with_contract}" == "yes" ]]; then
        touch "${dir}/scripts/_respuestas.sh"
        cat > "${dir}/bootstrap.sh" <<'EOF'
#!/usr/bin/env bash
# Bootstrap simulado que cumple BL-INST1.
mode=install
for a in "$@"; do
    case "$a" in
        --comprobar) mode=check ;;
        --no-interactivo) : ;;
        *) exit 2 ;;
    esac
done
{
    printf 'bootstrap %s args=%s\n' "${mode}" "$*"
    printf 'env LIBRARY=%s\n' "${ZASCARR_LIBRARY_DIR:-<unset>}"
    printf 'env DOWNLOADS=%s\n' "${ZASCARR_DOWNLOADS_DIR:-<unset>}"
    printf 'env LOCALE=%s\n' "${ZASCARR_LOCALE:-<unset>}"
    printf 'env USER=%s GROUP=%s\n' "${ZASCARR_USER:-<unset>}" "${ZASCARR_GROUP:-<unset>}"
    printf 'env REF=%s\n' "${ZASCARR_REF:-<unset>}"
} >> "${CALLS}"
if [[ "${mode}" == "check" ]]; then exit "${FAKE_CHECK_RC:-0}"; fi
exit "${FAKE_INSTALL_RC:-0}"
EOF
    else
        # Bootstrap anterior a BL-INST1: ignora opciones e instala siempre.
        cat > "${dir}/bootstrap.sh" <<'EOF'
#!/usr/bin/env bash
echo "bootstrap LEGACY args=$*" >> "${CALLS}"
exit 0
EOF
    fi
    cat > "${dir}/scripts/instalar_backup.sh" <<'EOF'
#!/usr/bin/env bash
echo "instalar_backup args=$* mount=${BACKUP_OFFSITE_MOUNT:-} dir=${BACKUP_OFFSITE_DIR:-}" >> "${CALLS}"
exit 0
EOF
}

FIXTURE_REPO="${TMP}/fixture-repo"
make_fixture "${FIXTURE_REPO}" yes

# Prepara ZASCARR_ROOT según el estado: installed | cloned | empty | legacy-installed | legacy-cloned
setup_root() {
    local state="$1"
    ZROOT="${TMP}/opt-$RANDOM$RANDOM"
    mkdir -p "${ZROOT}"
    case "${state}" in
        installed)        make_fixture "${ZROOT}/zascarr" yes; echo "DB_PASSWORD=x" > "${ZROOT}/.env" ;;
        cloned)           make_fixture "${ZROOT}/zascarr" yes ;;
        legacy-installed) make_fixture "${ZROOT}/zascarr" no;  echo "DB_PASSWORD=x" > "${ZROOT}/.env" ;;
        legacy-cloned)    make_fixture "${ZROOT}/zascarr" no ;;
        empty)            : ;;
    esac
}

# Ejecuta main en un subshell aislado. Deja el código en RC y las llamadas en CALLS.
run_script() {
    : > "${CALLS}"
    RC=0
    (
        export PATH="${BIN}:${PATH}" CALLS FIXTURE_REPO
        export REPO_ROOT="${CONFI}" LOG_FILE="${TMP}/run.log"
        export ZASCARR_ROOT="${ZROOT}" ZASCARR_LOCK_FILE="${TMP}/zascarr.lock"
        unset ZASCARR_REF ZASCARR_LOCALE DIR_COMICS DIR_TORRENTS
        # shellcheck source=/dev/null
        source "${SCRIPT}"
        validate_root()      { :; }
        check_disk_space()   { return 0; }
        ensure_package()     { echo "ensure_package $1" >> "${CALLS}"; }
        wait_for_service()   { echo "wait_for_service $1:$2" >> "${CALLS}"; return "${FAKE_HEALTH_RC:-0}"; }
        main "$@"
    ) >"${TMP}/out.log" 2>&1 || RC=$?
}

ok()   { echo "OK   $1"; }
ko()   { echo "FAIL $1"; fail=1; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; echo "     calls:"; sed 's/^/       /' "${CALLS}"; fi; }
called()     { grep -qF -- "$1" "${CALLS}"; }
not_called() { ! grep -qF -- "$1" "${CALLS}"; }

# Reinicia los dobles a sus valores por defecto antes de cada caso.
reset_fakes() {
    export FAKE_CHECK_RC=0 FAKE_INSTALL_RC=0 FAKE_TIMER_STATE=disabled FAKE_MOUNTPOINT_RC=0 FAKE_HEALTH_RC=0 FAKE_GIT_RC=0
    write_env
}

# =============================================================================
# ADOPCIÓN (ya instalado)
# =============================================================================
reset_fakes; setup_root installed; run_script
check "adopción rc=0 -> éxito"                           '[[ $RC -eq 0 ]]'
check "adopción: llama a --comprobar --no-interactivo"   'called "bootstrap check args=--comprobar --no-interactivo"'
check "adopción: NUNCA ejecuta el bootstrap real"        'not_called "bootstrap install"'
check "adopción: no clona"                               'not_called "git clone"'
check "adopción: pasa ZASCARR_LIBRARY_DIR exacta (con espacio)" 'called "env LIBRARY=${LIB_DIR}"'
check "adopción: pasa ZASCARR_DOWNLOADS_DIR"             'called "env DOWNLOADS=${DL_DIR}"'
check "adopción: locale por defecto es"                  'called "env LOCALE=es"'
check "adopción: usuario y grupo de ARR_*"               'called "env USER=media GROUP=media"'
check "adopción: sin ZASCARR_REF no la pasa"             'called "env REF=<unset>"'
check "adopción: health check en 127.0.0.1:8000"         'called "wait_for_service 127.0.0.1:8000"'
check "adopción: .env de ZascArr intacto"                '[[ "$(cat "${ZROOT}/.env")" == "DB_PASSWORD=x" ]]'

for drift in 32 35; do
    reset_fakes; export FAKE_CHECK_RC=${drift}; setup_root installed; run_script
    check "adopción: deriva ${drift} -> aviso, rc=0 y sin reinstalar" '[[ $RC -eq 0 ]] && not_called "bootstrap install"'
    check "adopción: deriva ${drift} se registra como WARN"          'grep -q "WARN" "${TMP}/out.log"'
done

for code in 1 2 20 30 31 33 34; do
    reset_fakes; export FAKE_CHECK_RC=${code}; setup_root installed; run_script
    check "adopción: --comprobar sale ${code} -> el script falla (rc=${RC})" '[[ $RC -ne 0 ]] && not_called "bootstrap install"'
done

reset_fakes; export FAKE_CHECK_RC=20; setup_root installed; run_script
check "adopción: código 20 da mensaje de contraseña perdida" 'grep -q "contraseña" "${TMP}/out.log"'

reset_fakes; setup_root installed; run_script --dry-run
check "adopción --dry-run: --comprobar se ejecuta (solo lectura)" 'called "bootstrap check"'
check "adopción --dry-run: nada real"                    'not_called "bootstrap install" && not_called "instalar_backup"'
check "adopción --dry-run: rc=0"                         '[[ $RC -eq 0 ]]'

reset_fakes; write_env 'ZASCARR_REF="0123456789abcdef0123456789abcdef01234567"' 'ZASCARR_LOCALE="en"'
setup_root installed; run_script
check "adopción: pasa ZASCARR_REF fijada"                'called "env REF=0123456789abcdef0123456789abcdef01234567"'
check "adopción: pasa ZASCARR_LOCALE=en"                 'called "env LOCALE=en"'

reset_fakes; setup_root legacy-installed; run_script
check "adopción con bootstrap pre-BL-INST1: no lo ejecuta" 'not_called "bootstrap LEGACY"'
check "adopción con bootstrap pre-BL-INST1: rc=0 (solo health)" '[[ $RC -eq 0 ]] && called "wait_for_service"'

reset_fakes; export FAKE_HEALTH_RC=1; setup_root installed; run_script
check "adopción: ZascArr no responde -> falla"           '[[ $RC -ne 0 ]]'

# =============================================================================
# INSTALACIÓN NUEVA
# =============================================================================
reset_fakes; setup_root cloned; run_script
check "nueva (clon existente): rc=0"                     '[[ $RC -eq 0 ]]'
check "nueva: ejecuta bootstrap --no-interactivo sin --comprobar" 'called "bootstrap install args=--no-interactivo"'
check "nueva: ruta con espacio llega intacta por execute_cmd" 'called "env LIBRARY=${LIB_DIR}"'
check "nueva: no vuelve a clonar"                        'not_called "git clone"'
check "nueva: Docker ya presente -> no instala paquetes" 'not_called "ensure_package docker-ce"'

reset_fakes; setup_root empty; run_script
check "nueva (vacío): clona"                             'called "git clone -q https://github.com/juanajok/zascarr.git"'
check "nueva (vacío): sin REF no hace checkout"          'not_called "checkout"'
check "nueva (vacío): instala"                           'called "bootstrap install" && [[ $RC -eq 0 ]]'

reset_fakes; write_env 'ZASCARR_REF="0123456789abcdef0123456789abcdef01234567"'
setup_root empty; run_script
check "nueva con REF: checkout --detach del SHA"         'called "checkout -q --detach 0123456789abcdef0123456789abcdef01234567"'
check "nueva con REF: pasa ZASCARR_REF al bootstrap"     'called "env REF=0123456789abcdef0123456789abcdef01234567"'

for code in 1 20 30 31 32 33 34 35; do
    reset_fakes; export FAKE_INSTALL_RC=${code}; setup_root cloned; run_script
    check "nueva: bootstrap sale ${code} -> el script falla (rc=${RC})" '[[ $RC -ne 0 ]]'
done

reset_fakes; export FAKE_GIT_RC=128; setup_root empty; run_script
check "nueva: clon fallido -> falla sin ejecutar el bootstrap" '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; setup_root legacy-cloned; run_script
check "nueva con bootstrap pre-BL-INST1: se niega a ejecutarlo" '[[ $RC -ne 0 ]] && not_called "bootstrap LEGACY"'

reset_fakes; setup_root empty; run_script --dry-run
check "nueva --dry-run: no clona ni instala"             'not_called "git clone" && not_called "bootstrap"'
check "nueva --dry-run: rc=0"                            '[[ $RC -eq 0 ]]'

reset_fakes; mkdir -p "${TMP}/notgit/zascarr"; ZROOT="${TMP}/notgit"; run_script
check "nueva: destino existente que no es clon -> no lo toca" '[[ $RC -ne 0 ]] && not_called "git clone"'

# =============================================================================
# VALIDACIÓN (antes de llamar a ZascArr)
# =============================================================================
reset_fakes; write_env 'DIR_COMICS="relativa/Tebeos"'; setup_root installed; run_script
check "DIR_COMICS relativa -> falla sin llamar a ZascArr" '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env 'ZASCARR_REF="main"'; setup_root installed; run_script
check "ZASCARR_REF no-SHA -> falla sin llamar"           '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env 'ZASCARR_REF="0123456"'; setup_root installed; run_script
check "ZASCARR_REF corta -> falla sin llamar"            '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env 'ZASCARR_LOCALE="fr"'; setup_root installed; run_script
check "ZASCARR_LOCALE fr -> falla sin llamar"            '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env 'ARR_USER="Media User"'; setup_root installed; run_script
check "ARR_USER inválido -> falla sin llamar"            '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env "DIR_COMICS=\"${TMP}/no-montado/Tebeos\""; setup_root cloned; run_script
check "DIR_COMICS inexistente (disco sin montar) -> falla sin instalar" '[[ $RC -ne 0 ]] && not_called "bootstrap"'

reset_fakes; write_env "DIR_COMICS=\"${TMP}/no-montado/Tebeos\""; setup_root cloned; run_script --dry-run
check "DIR_COMICS inexistente en --dry-run -> aviso, rc=0" '[[ $RC -eq 0 ]] && grep -q "se pararía" "${TMP}/out.log"'

# =============================================================================
# COPIA DE SEGURIDAD
# =============================================================================
reset_fakes; setup_root installed; run_script
check "backup: timer no habilitado -> instalar_backup --yes" 'called "instalar_backup args=--yes"'
check "backup: destino en PATH_BACKUP"                   'called "mount=${BK_DIR} dir=${BK_DIR}/zascarr/postgres"'

reset_fakes; export FAKE_TIMER_STATE=enabled; setup_root installed; run_script
check "backup: timer enabled -> no repite la copia"      'not_called "instalar_backup" && [[ $RC -eq 0 ]]'

reset_fakes; export FAKE_MOUNTPOINT_RC=1; setup_root installed; run_script
check "backup: disco de copias sin montar -> falla"      '[[ $RC -ne 0 ]] && not_called "instalar_backup"'

# =============================================================================
# ESTÁTICO
# =============================================================================
check "no añade reglas UFW"                              '! grep -qE "^[^#]*\bufw\b" "${SCRIPT}"'
check "no usa curl | sh (get.docker.com)"                '! grep -qE "^[^#]*get\.docker\.com" "${SCRIPT}"'
check "la etapa está en install.sh"                      'grep -q "scripts/30-services/zascarr.sh" "${REAL_REPO}/install.sh"'
check "DIR_COMICS documentada en .env.example"           'grep -q "^DIR_COMICS=" "${REAL_REPO}/.env.example"'

echo ""
if [[ "${fail}" -eq 0 ]]; then
    echo "PASS: todos los asserts."
else
    echo "FAIL: hay asserts en rojo."
fi
exit "${fail}"
