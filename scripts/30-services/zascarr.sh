#!/usr/bin/env bash
# scripts/30-services/zascarr.sh
#
# Instala o adopta ZascArr (gestor de tebeoteca, https://github.com/juanajok/zascarr).
#
# ZascArr NO se instala como el resto de servicios de Confiraspa (binario +
# systemd): corre en Docker Compose (app + PostgreSQL) y tiene su propio
# instalador, bootstrap.sh, con credenciales, migraciones, exposición a la red
# y rollback. Este script NO duplica esa lógica: se apoya en el contrato de
# instalación desatendida BL-INST1 (zascarr: docs/design/especificacion-BL-INST1.md,
# juanajok/zascarr#1456 / #1457).
#
# Dos caminos:
#
#   ADOPCIÓN (ya hay ${ZASCARR_ROOT}/.env y clon):
#     Solo `bootstrap.sh --comprobar --no-interactivo`, que por contrato (R6) no
#     escribe nada. NUNCA se ejecuta el bootstrap real sobre una instalación
#     existente: reconstruye la imagen, migra la BD y recrea el contenedor
#     (corte de servicio). Actualizar es cosa de `update.sh` de ZascArr.
#       0      → coherente con Confiraspa.
#       32/35  → deriva (configuración o versión distinta): se avisa, no se corrige.
#       otro   → error.
#
#   INSTALACIÓN NUEVA:
#     Docker desde el repo apt oficial (si falta) → clon → (checkout de
#     ZASCARR_REF si está fijado) → `bootstrap.sh --no-interactivo`.
#
#   En ambos: health check en 127.0.0.1:8000 y copia de seguridad de la BD
#   (`instalar_backup.sh --yes`) solo si zascarr-backup.timer no está enabled,
#   porque cada ejecución de ese instalador hace otra copia y otra restauración.
#
# Variables de .env (Confiraspa):
#   DIR_COMICS     (obligatoria) biblioteca de tebeos  → ZASCARR_LIBRARY_DIR
#   DIR_TORRENTS   (obligatoria) descargas completadas → ZASCARR_DOWNLOADS_DIR
#   ARR_USER/ARR_GROUP (obligatorias)                  → ZASCARR_USER/ZASCARR_GROUP
#   ZASCARR_LOCALE (opcional, es|en, por defecto es)
#   ZASCARR_REF    (opcional) SHA de 40 caracteres. Vacío = ZascArr sigue main.
#   PATH_BACKUP    (obligatoria) montaje del disco de copias.
#
# RED: ZascArr queda en 127.0.0.1 (por defecto de ZascArr). Este script NO añade
# reglas UFW: Docker publica puertos saltándose UFW, así que una regla no
# protegería nada. Abrir a la LAN es cosa de ZascArr (_exposicion.sh, BL-INST2).

set -euo pipefail
IFS=$'\n\t'

# ===========================================================================
# CABECERA UNIVERSAL
# ===========================================================================
SCRIPT_NAME="$(basename "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_NAME SCRIPT_DIR

if [[ -z "${REPO_ROOT:-}" ]]; then
    REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
    export REPO_ROOT
fi

source "${REPO_ROOT}/lib/utils.sh"
source "${REPO_ROOT}/lib/validators.sh"

if [[ -f "${REPO_ROOT}/.env" ]]; then
    source "${REPO_ROOT}/.env"
fi

# ===========================================================================
# CONSTANTES
# ===========================================================================
# ZASCARR_ROOT es la variable del propio instalador de ZascArr; se respeta si
# viene del entorno (también la usan las pruebas para apuntar a un directorio
# temporal con un bootstrap simulado).
readonly ZASCARR_ROOT="${ZASCARR_ROOT:-/opt/zascarr}"
readonly ZASCARR_REPO_DIR="${ZASCARR_ROOT}/zascarr"
readonly ZASCARR_ENV_FILE="${ZASCARR_ROOT}/.env"
readonly ZASCARR_BOOTSTRAP="${ZASCARR_REPO_DIR}/bootstrap.sh"
readonly ZASCARR_BACKUP_INSTALLER="${ZASCARR_REPO_DIR}/scripts/instalar_backup.sh"
# Fichero que BL-INST1 añade (§10). Junto con la opción en bootstrap.sh, es la
# señal de que el bootstrap entiende el contrato desatendido.
readonly ZASCARR_CONTRACT_MARKER="${ZASCARR_REPO_DIR}/scripts/_respuestas.sh"
readonly ZASCARR_REPO_URL="https://github.com/juanajok/zascarr.git"
readonly ZASCARR_PORT="8000"   # Fijo en docker-compose.yml de ZascArr.
readonly ZASCARR_BACKUP_TIMER="zascarr-backup.timer"
readonly ZASCARR_LOCK_FILE="${ZASCARR_LOCK_FILE:-/var/lock/confiraspa-zascarr.lock}"
# Construir la imagen en la Pi compila dependencias nativas: holgura amplia.
readonly ZASCARR_MIN_DISK_MB="4096"
readonly ZASCARR_HEALTH_TIMEOUT="180"

# Códigos de salida del contrato BL-INST1 (§5). Son contrato: si ZascArr los
# cambia, tiene que cambiar antes su especificación.
readonly RC_USO=2
readonly RC_CREDENCIALES=20
readonly RC_FALTA_RUTA=30
readonly RC_VALOR_INVALIDO=31
readonly RC_CHOQUE_ENV=32
readonly RC_SOLAPAMIENTO=33
readonly RC_RUTAS_NO_COMPROBABLES=34
readonly RC_REF_DISTINTA=35

# Docker: repositorio apt oficial. La huella es la publicada por Docker en
# https://docs.docker.com/engine/install/debian/ ; se comprueba antes de
# instalar la clave.
readonly DOCKER_KEYRING="/etc/apt/keyrings/docker.asc"
readonly DOCKER_REPO_FILE="/etc/apt/sources.list.d/docker.list"
readonly DOCKER_GPG_FINGERPRINT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
readonly -a DOCKER_PACKAGES=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)

# ===========================================================================
# FUNCIONES LOCALES
# ===========================================================================
on_error() {
    local exit_code="${1:-1}"
    local line_no="${BASH_LINENO[0]:-unknown}"
    local source_file="${BASH_SOURCE[1]:-${SCRIPT_NAME}}"
    log_error "Error en '$(basename "${source_file}")' (línea ${line_no}, exit code ${exit_code})."
}

parse_args() {
    DRY_RUN="${DRY_RUN:-false}"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dry-run) DRY_RUN="true" ;;
            *) log_warning "Argumento desconocido: $1" ;;
        esac
        shift
    done
    export DRY_RUN
}

acquire_lock() {
    exec 200>"${ZASCARR_LOCK_FILE}"
    if ! flock -n 200; then
        log_error "Otra ejecución de zascarr.sh está en curso. Espera a que termine."
        exit 1
    fi
}

# ===========================================================================
# VALIDACIÓN DE LA CONFIGURACIÓN DE CONFIRASPA
# Se valida aquí, antes de llamar a ZascArr, para dar el error en términos de
# las variables de Confiraspa. ZascArr vuelve a validar (salida 31).
# ===========================================================================
is_absolute_path() {
    local value="$1"
    [[ "${value}" == /* && "${value}" != *$'\n'* ]]
}

validate_config() {
    validate_var "DIR_COMICS"
    validate_var "DIR_TORRENTS"
    validate_var "ARR_USER"
    validate_var "ARR_GROUP"
    validate_var "PATH_BACKUP"

    local var
    for var in DIR_COMICS DIR_TORRENTS PATH_BACKUP; do
        if ! is_absolute_path "${!var}"; then
            log_error "${var} tiene que ser una ruta absoluta (empieza por /)."
            exit 1
        fi
    done

    for var in ARR_USER ARR_GROUP; do
        if [[ ! "${!var}" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
            log_error "${var} no es un nombre de usuario/grupo válido."
            exit 1
        fi
    done

    ZASCARR_LOCALE="${ZASCARR_LOCALE:-es}"
    if [[ "${ZASCARR_LOCALE}" != "es" && "${ZASCARR_LOCALE}" != "en" ]]; then
        log_error "ZASCARR_LOCALE tiene que ser 'es' o 'en'."
        exit 1
    fi

    # Solo SHA completo: un tag o una rama pueden moverse (BL-INST1 R5).
    ZASCARR_REF="${ZASCARR_REF:-}"
    if [[ -n "${ZASCARR_REF}" && ! "${ZASCARR_REF}" =~ ^[0-9a-f]{40}$ ]]; then
        log_error "ZASCARR_REF tiene que ser un commit completo de 40 caracteres hexadecimales (o estar vacía)."
        exit 1
    fi
}

# Las carpetas tienen que existir ya: si el disco externo no está montado,
# bootstrap.sh crearía la estructura de la biblioteca en la tarjeta SD.
validate_paths_exist() {
    local var
    for var in DIR_COMICS DIR_TORRENTS; do
        if [[ ! -d "${!var}" ]]; then
            if [[ "${DRY_RUN}" == "true" ]]; then
                log_warning "[DRY-RUN] ${var} (${!var}) no existe; una ejecución real se pararía aquí."
                continue
            fi
            log_error "${var} (${!var}) no existe. ¿Está montado el disco? Créala o móntalo y vuelve a ejecutar."
            exit 1
        fi
    done
}

# ===========================================================================
# CONTRATO CON EL BOOTSTRAP DE ZASCARR
# ===========================================================================

# Un bootstrap anterior a BL-INST1 ignora las opciones nuevas y haría una
# instalación completa con rutas por defecto, pisando las del .env (P2 de la
# especificación). Por eso no se llama nunca sin comprobar antes el contrato.
bootstrap_supports_contract() {
    [[ -f "${ZASCARR_BOOTSTRAP}" && -f "${ZASCARR_CONTRACT_MARKER}" ]] \
        && grep -q -- '--no-interactivo' "${ZASCARR_BOOTSTRAP}" \
        && grep -q -- '--comprobar' "${ZASCARR_BOOTSTRAP}"
}

# Rellena el array global BOOTSTRAP_ENV con las respuestas del contrato (§3.2).
# ZASCARR_REF solo se pasa si está fijada; vacía = ZascArr sigue main.
build_bootstrap_env() {
    BOOTSTRAP_ENV=(
        "ZASCARR_ROOT=${ZASCARR_ROOT}"
        "ZASCARR_LIBRARY_DIR=${DIR_COMICS}"
        "ZASCARR_DOWNLOADS_DIR=${DIR_TORRENTS}"
        "ZASCARR_LOCALE=${ZASCARR_LOCALE}"
        "ZASCARR_USER=${ARR_USER}"
        "ZASCARR_GROUP=${ARR_GROUP}"
    )
    if [[ -n "${ZASCARR_REF}" ]]; then
        BOOTSTRAP_ENV+=("ZASCARR_REF=${ZASCARR_REF}")
    fi
}

# Traduce un código del contrato a un mensaje en términos de Confiraspa.
explain_bootstrap_rc() {
    local rc="$1"
    case "${rc}" in
        "${RC_USO}")
            log_error "ZascArr rechazó la llamada (uso incorrecto, código ${rc}). ¿El bootstrap instalado cumple BL-INST1?" ;;
        "${RC_CREDENCIALES}")
            log_error "Hay una base de datos de ZascArr pero su contraseña no está en ${ZASCARR_ENV_FILE} (código ${rc}). Sigue las instrucciones del log; no se ha tocado nada." ;;
        "${RC_FALTA_RUTA}")
            log_error "ZascArr no recibió una ruta obligatoria (código ${rc}). Revisa DIR_COMICS y DIR_TORRENTS en .env." ;;
        "${RC_VALOR_INVALIDO}")
            log_error "ZascArr rechazó un valor de configuración (código ${rc}). El detalle está en el log." ;;
        "${RC_CHOQUE_ENV}")
            log_warning "La configuración de Confiraspa no coincide con la instalada en ZascArr (código ${rc}). No se cambia nada; el detalle (variable y valores) está en el log." ;;
        "${RC_SOLAPAMIENTO}")
            log_error "La biblioteca (DIR_COMICS) y las descargas (DIR_TORRENTS) se solapan (código ${rc}). Corrige .env." ;;
        "${RC_RUTAS_NO_COMPROBABLES}")
            log_error "ZascArr no pudo comprobar las rutas: enlace roto o sin permisos (código ${rc})." ;;
        "${RC_REF_DISTINTA}")
            log_warning "ZascArr está en otro commit que ZASCARR_REF (código ${rc}). No se cambia de versión: usa update.sh de ZascArr o ajusta ZASCARR_REF." ;;
        *)
            log_error "El instalador de ZascArr falló (código ${rc}). Consulta el log." ;;
    esac
}

# Comprobación de solo lectura (BL-INST1 R6): por contrato no instala, no
# escribe el .env, no crea carpetas ni toca Docker. Por eso se ejecuta
# directamente, también en --dry-run, en lugar de pasar por execute_cmd (que
# la saltaría y dejaría el dry-run sin información real).
# Devuelve el código de salida del bootstrap.
run_bootstrap_check() {
    local rc=0
    log_info "Comprobando la instalación de ZascArr (bootstrap.sh --comprobar, solo lectura)..."
    env "${BOOTSTRAP_ENV[@]}" bash "${ZASCARR_BOOTSTRAP}" --comprobar --no-interactivo \
        >> "${LOG_FILE:-/dev/null}" 2>&1 || rc=$?
    return "${rc}"
}

# Instalación real. Pasa por execute_cmd (dry-run y log). La cadena se monta
# con printf %q para que rutas con espacios o caracteres raros lleguen intactas
# a través del `bash -c` de execute_cmd.
run_bootstrap_install() {
    local cmd rc=0
    printf -v cmd '%q ' env "${BOOTSTRAP_ENV[@]}" bash "${ZASCARR_BOOTSTRAP}" --no-interactivo
    execute_cmd "${cmd}" "Ejecutando el instalador de ZascArr (desatendido)" || rc=$?
    return "${rc}"
}

# ===========================================================================
# DOCKER (repositorio apt oficial)
# ===========================================================================
docker_available() {
    command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1
}

docker_repo_distro() {
    # Raspberry Pi OS de 32 bits se identifica como raspbian; el de 64 bits, como debian.
    local id
    id="$(. /etc/os-release && printf '%s' "${ID:-debian}")"
    case "${id}" in
        raspbian) printf 'raspbian' ;;
        *)        printf 'debian' ;;
    esac
}

install_docker_repo() {
    if [[ -f "${DOCKER_REPO_FILE}" && -s "${DOCKER_KEYRING}" ]]; then
        log_info "Repositorio apt de Docker ya configurado."
        return 0
    fi

    local distro codename arch
    distro="$(docker_repo_distro)"
    codename="$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-}")"
    arch="$(dpkg --print-architecture)"
    if [[ -z "${codename}" ]]; then
        log_error "No pude leer VERSION_CODENAME de /etc/os-release."
        exit 1
    fi

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_info "[DRY-RUN] Configuraría el repositorio apt de Docker (${distro} ${codename}, ${arch}) con clave verificada."
        return 0
    fi

    ensure_package "ca-certificates"
    ensure_package "gnupg"

    local tmp_key fingerprint
    tmp_key="$(mktemp)"
    # download_secure no puede fijar un SHA256: Docker rota el fichero de la
    # clave. La verificación es la huella de la clave, que es lo que importa.
    if ! download_secure "https://download.docker.com/linux/${distro}/gpg" "${tmp_key}"; then
        rm -f "${tmp_key}"
        log_error "No pude descargar la clave GPG de Docker."
        exit 1
    fi

    # SECURITY: solo se acepta la clave si su huella es la publicada por Docker.
    fingerprint="$(gpg --show-keys --with-colons "${tmp_key}" 2>/dev/null | awk -F: '/^fpr:/ {print $10; exit}')"
    if [[ "${fingerprint}" != "${DOCKER_GPG_FINGERPRINT}" ]]; then
        rm -f "${tmp_key}"
        log_error "La clave GPG de Docker no tiene la huella esperada. No se configura el repositorio."
        exit 1
    fi

    if ! execute_cmd "install -d -m 0755 /etc/apt/keyrings" "Creando /etc/apt/keyrings" \
        || ! execute_cmd "install -m 0644 '${tmp_key}' '${DOCKER_KEYRING}'" "Instalando la clave de Docker"; then
        rm -f "${tmp_key}"
        log_error "No pude instalar la clave de Docker en ${DOCKER_KEYRING}."
        exit 1
    fi
    rm -f "${tmp_key}"

    local repo_line="deb [arch=${arch} signed-by=${DOCKER_KEYRING}] https://download.docker.com/linux/${distro} ${codename} stable"
    if ! execute_cmd "printf '%s\n' '${repo_line}' > '${DOCKER_REPO_FILE}'" "Añadiendo el repositorio apt de Docker"; then
        log_error "No pude escribir ${DOCKER_REPO_FILE}."
        exit 1
    fi

    # Si el índice no se puede leer, se quita la fuente para no dejar apt roto.
    if ! execute_cmd "apt-get update -qq" "Actualizando índices de APT (Docker)"; then
        log_error "apt-get update falló con el repositorio de Docker; lo retiro."
        # Ya se sale con error; si la limpieza también falla, execute_cmd lo registra.
        execute_cmd "rm -f '${DOCKER_REPO_FILE}' '${DOCKER_KEYRING}'" "Retirando el repositorio de Docker" \
            || log_error "Retira a mano ${DOCKER_REPO_FILE} y ${DOCKER_KEYRING}."
        exit 1
    fi
    # Estado compartido con ensure_package (lib/utils.sh): el índice ya está al día.
    # shellcheck disable=SC2034
    APT_UPDATED=true
}

ensure_docker() {
    if docker_available; then
        log_info "Docker y docker compose ya están instalados; no se tocan."
        return 0
    fi

    log_info "Docker no está instalado: se instala desde el repositorio apt oficial."
    install_docker_repo

    local pkg
    for pkg in "${DOCKER_PACKAGES[@]}"; do
        if ! ensure_package "${pkg}"; then
            log_error "No pude instalar ${pkg}."
            exit 1
        fi
    done
    if ! execute_cmd "systemctl enable --now docker" "Habilitando el servicio docker"; then
        log_error "No pude arrancar el servicio docker."
        exit 1
    fi

    if [[ "${DRY_RUN}" != "true" ]] && ! docker_available; then
        log_error "Docker no responde tras instalarlo."
        exit 1
    fi
}

# ===========================================================================
# CLON
# ===========================================================================
# git clone es una llamada de red fuera de download_secure: está justificada
# porque se necesita el repositorio completo (bootstrap, compose, migraciones)
# y la integridad la da git sobre TLS. Si se fija ZASCARR_REF, el commit queda
# identificado por su hash.
ensure_clone() {
    if [[ -d "${ZASCARR_REPO_DIR}/.git" ]]; then
        log_info "Ya hay un clon de ZascArr en ${ZASCARR_REPO_DIR}; no se vuelve a clonar."
        return 0
    fi

    if [[ -e "${ZASCARR_REPO_DIR}" ]]; then
        log_error "${ZASCARR_REPO_DIR} existe pero no es un clon de git. No lo toco: apártalo y vuelve a ejecutar."
        exit 1
    fi

    # SECURITY: código y configuración de ZascArr son de root y no escribibles
    # por otros (el usuario de servicio lo comparte la suite *arr).
    if ! execute_cmd "install -d -m 0755 -o root -g root '${ZASCARR_ROOT}'" "Creando ${ZASCARR_ROOT}"; then
        log_error "No pude crear ${ZASCARR_ROOT}."
        exit 1
    fi
    # Clon completo, no superficial: ZASCARR_REF puede ser cualquier commit de main.
    if ! execute_cmd "git clone -q '${ZASCARR_REPO_URL}' '${ZASCARR_REPO_DIR}'" "Clonando ZascArr"; then
        log_error "No pude clonar ZascArr. Revisa la conectividad."
        exit 1
    fi

    if [[ -n "${ZASCARR_REF}" ]]; then
        if ! execute_cmd "git -C '${ZASCARR_REPO_DIR}' checkout -q --detach '${ZASCARR_REF}'" \
            "Fijando ZascArr en ${ZASCARR_REF:0:7} (ZASCARR_REF)"; then
            log_error "ZASCARR_REF (${ZASCARR_REF:0:7}) no existe en el clon de ZascArr."
            exit 1
        fi
    fi
}

# ===========================================================================
# COPIA DE SEGURIDAD DE LA BD
# ===========================================================================
ensure_backup() {
    local state
    # is-enabled sale ≠0 cuando la unidad no existe o está deshabilitada; ese
    # caso es justo el que se trata abajo, así que se captura la salida y no
    # el código.
    state="$(systemctl is-enabled "${ZASCARR_BACKUP_TIMER}" 2>/dev/null)" || state="${state:-not-found}"
    if [[ "${state}" == "enabled" ]]; then
        log_info "La copia diaria de ZascArr (${ZASCARR_BACKUP_TIMER}) ya está habilitada."
        return 0
    fi

    if [[ "${DRY_RUN}" != "true" ]]; then
        if [[ ! -f "${ZASCARR_BACKUP_INSTALLER}" ]]; then
            log_error "No encuentro ${ZASCARR_BACKUP_INSTALLER}."
            exit 1
        fi
        if ! mountpoint -q "${PATH_BACKUP}"; then
            log_error "${PATH_BACKUP} no está montado: no se puede instalar la copia de ZascArr. Monta el disco y vuelve a ejecutar."
            exit 1
        fi
    fi

    local cmd
    printf -v cmd '%q ' env \
        "BACKUP_OFFSITE_MOUNT=${PATH_BACKUP}" \
        "BACKUP_OFFSITE_DIR=${PATH_BACKUP}/zascarr/postgres" \
        bash "${ZASCARR_BACKUP_INSTALLER}" --yes
    execute_cmd "${cmd}" "Instalando la copia diaria de la BD de ZascArr (hace una copia y una restauración de prueba)"
}

# ===========================================================================
# FLUJOS
# ===========================================================================
is_installed() {
    [[ -d "${ZASCARR_REPO_DIR}/.git" && -f "${ZASCARR_ENV_FILE}" ]]
}

# Devuelve 0 si la instalación existente es coherente o tiene una deriva
# conocida (32/35, se avisa); ≠0 en cualquier otro caso.
adopt_existing() {
    log_info "ZascArr ya está instalado en ${ZASCARR_ROOT}: modo adopción (no se reinstala ni se toca su .env)."

    if ! bootstrap_supports_contract; then
        log_warning "El bootstrap instalado no cumple BL-INST1 (falta --comprobar/--no-interactivo). No lo ejecuto: solo compruebo que responde."
        return 0
    fi

    local rc=0
    run_bootstrap_check || rc=$?
    case "${rc}" in
        0)
            log_success "La instalación de ZascArr coincide con la configuración de Confiraspa." ;;
        "${RC_CHOQUE_ENV}"|"${RC_REF_DISTINTA}")
            explain_bootstrap_rc "${rc}" ;;
        *)
            explain_bootstrap_rc "${rc}"
            return "${rc}" ;;
    esac
}

install_new() {
    log_info "ZascArr no está instalado: instalación nueva en ${ZASCARR_ROOT}."

    if [[ "${DRY_RUN}" != "true" ]]; then
        if ! check_disk_space "/var/lib" "${ZASCARR_MIN_DISK_MB}"; then
            log_error "Hace falta espacio para la imagen de ZascArr y PostgreSQL."
            exit 1
        fi
    fi

    ensure_docker
    ensure_clone

    if [[ "${DRY_RUN}" == "true" && ! -f "${ZASCARR_BOOTSTRAP}" ]]; then
        log_info "[DRY-RUN] Sin clon no puedo comprobar el contrato; se ejecutaría: bootstrap.sh --no-interactivo"
        return 0
    fi

    if ! bootstrap_supports_contract; then
        log_error "El bootstrap de ZascArr no cumple BL-INST1 (instalación desatendida). No lo ejecuto: usaría rutas por defecto."
        return 1
    fi

    local rc=0
    run_bootstrap_install || rc=$?
    if [[ "${rc}" -ne 0 ]]; then
        explain_bootstrap_rc "${rc}"
        return "${rc}"
    fi
}

post_checks() {
    if ! wait_for_service "127.0.0.1" "${ZASCARR_PORT}" "ZascArr" "${ZASCARR_HEALTH_TIMEOUT}"; then
        log_error "ZascArr no responde en 127.0.0.1:${ZASCARR_PORT}. Revisa: sudo docker compose -f ${ZASCARR_REPO_DIR}/docker-compose.yml --env-file ${ZASCARR_ENV_FILE} logs zascarr"
        return 1
    fi
    log_info "  Web UI: http://127.0.0.1:${ZASCARR_PORT} (solo en esta máquina; abrir a la red se hace desde ZascArr)"
}

# ===========================================================================
# MAIN
# ===========================================================================
main() {
    trap 'on_error "$?"' ERR

    parse_args "$@"
    log_section "ZascArr (tebeoteca digital)"

    validate_root
    require_system_commands git flock grep env systemctl mountpoint
    validate_config
    acquire_lock
    validate_paths_exist

    local -a BOOTSTRAP_ENV=()
    build_bootstrap_env

    # Propagación explícita del código: set -e se desactiva en silencio si
    # quien llama a main usa `||` o `if`, y aquí el código del contrato importa.
    local rc=0
    if is_installed; then
        adopt_existing || rc=$?
    else
        install_new || rc=$?
    fi
    [[ "${rc}" -eq 0 ]] || exit "${rc}"

    post_checks || exit $?
    ensure_backup || exit $?

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_success "ZascArr: ejecución simulada completada."
    else
        log_success "ZascArr operativo."
    fi
}

# Permite cargar las funciones desde las pruebas sin ejecutar main.
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
