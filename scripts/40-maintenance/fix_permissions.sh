#!/usr/bin/env bash
# scripts/40-maintenance/fix_permissions.sh
# Mantenimiento idempotente de permisos para directorios multimedia.
#
# Este script se ejecuta tanto desde install.sh como desde cron (semanalmente).
# Asegura que todos los directorios multimedia tienen el propietario y permisos
# correctos para que los servicios *Arr, Plex y Samba funcionen sin conflictos.
#
# NOTA: Solo aplica FILE_PERM a ficheros que NO tienen el bit de ejecución.
# Esto evita quitar +x a scripts auxiliares que puedan existir en los
# directorios monitorizados (bug M8 del análisis original).

set -euo pipefail
IFS=$'\n\t'

# Cron ejecuta con PATH mínimo. Asegurar rutas estándar.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# ===========================================================================
# CABECERA UNIVERSAL
# ===========================================================================
readonly SCRIPT_NAME="$(basename "$0")"
readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -z "${REPO_ROOT:-}" ]]; then
    REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
    export REPO_ROOT
fi

source "${REPO_ROOT}/lib/utils.sh"
source "${REPO_ROOT}/lib/validators.sh"

# Cargar .env si no estamos bajo install.sh (ej: ejecución directa desde cron)
if [[ -f "${REPO_ROOT}/.env" ]]; then
    source "${REPO_ROOT}/.env"
fi

# LOG_FILE para ejecución desde cron
if [[ -z "${LOG_FILE:-}" ]]; then
    LOG_FILE="/var/log/permissions_fix.log"
fi

# ===========================================================================
# CONSTANTES
# ===========================================================================
readonly CONFIG_FILE="${REPO_ROOT}/configs/static/permissions.json"
readonly DIR_PERM="775"
readonly FILE_PERM="664"

# Rutas que NUNCA deben procesarse (FIX 20.3).
# NOTA: /media y /mnt NO están aquí a propósito — son padres legítimos de los
# discos del NAS (/media/WDElements, /mnt/...). La profundidad >= 2 ya protege
# contra procesar /media o /mnt en sí.
readonly BLACKLISTED_PATHS=(
    "" "/" "/root" "/home" "/bin" "/etc" "/usr" "/var"
    "/opt" "/tmp" "/boot" "/dev" "/proc" "/sys" "/run"
)

# SECURITY: árboles que gestiona otro instalador y que nunca se procesan, ni
# ellos ni nada por debajo (la lista de arriba solo compara la ruta exacta).
# ZascArr deja su código y su configuración a nombre de root a propósito: el
# usuario de servicio (ARR_USER) lo comparten Sonarr, Transmission…, y un chown
# a ese usuario les dejaría modificar lo que root ejecuta. Sus datos
# (/var/lib/zascarr) tienen propietarios distintos por carpeta (PostgreSQL,
# portadas…) que un chown recursivo rompería.
readonly BLACKLISTED_PREFIXES=(
    "${ZASCARR_ROOT:-/opt/zascarr}"
    "${ZASCARR_DATA_DIR:-/var/lib/zascarr}"
)

# --- Validar que una ruta es segura para chown/chmod recursivo ---
# FIX 20.3: blacklist canónica + realpath (resuelve symlinks) + freno a
# profundidad 0-1 (exige al menos /media/ALGO).
is_safe_path() {
    local dir="${1%/}"
    local resolved
    resolved="$(realpath -m "${dir}" 2>/dev/null)" || {
        log_warning "No se pudo resolver la ruta (realpath): ${dir}. Se omite por seguridad."
        return 1
    }
    [[ -z "${resolved}" ]] && return 1

    local blacklisted
    for blacklisted in "${BLACKLISTED_PATHS[@]}"; do
        if [[ "${resolved}" == "${blacklisted}" ]]; then
            return 1
        fi
    done

    local prefix
    for prefix in "${BLACKLISTED_PREFIXES[@]}"; do
        [[ -z "${prefix}" ]] && continue
        # Mismo criterio que la ruta: el prefijo también se resuelve (symlinks).
        prefix="$(realpath -m "${prefix}" 2>/dev/null)" || return 1
        if [[ "${resolved}" == "${prefix}" || "${resolved}" == "${prefix}/"* ]]; then
            return 1
        fi
    done

    local depth
    depth=$(echo "${resolved}" | tr '/' '\n' | grep -c '.')
    if [[ "${depth}" -lt 2 ]]; then
        return 1
    fi

    return 0
}

# ===========================================================================
# FUNCIONES LOCALES
# ===========================================================================

# --- Error handler ---
on_error() {
    local exit_code="${1:-1}"
    local line_no="${BASH_LINENO[0]:-unknown}"
    local source_file="${BASH_SOURCE[1]:-${SCRIPT_NAME}}"

    log_error "Error en '$(basename "${source_file}")' (línea ${line_no}, exit code ${exit_code})."
}

# --- Parseo de argumentos ---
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

# ===========================================================================
# FUNCIONES DE NEGOCIO
# ===========================================================================

# --- Construir lista de directorios a monitorizar ---
build_directory_list() {
    local -n dirs_ref=$1

    # Directorios del .env (pueden estar vacíos si no se definieron)
    local env_dirs=(
        "${DIR_TORRENTS:-}"
        "${DIR_SERIES:-}"
        "${DIR_MOVIES:-}"
        "${DIR_MUSIC:-}"
        "${DIR_BOOKS:-}"
    )

    local dir
    for dir in "${env_dirs[@]}"; do
        [[ -n "${dir}" ]] && dirs_ref+=("${dir}")
    done

    # Directorios adicionales desde JSON (si existe y jq está disponible)
    if [[ -f "${CONFIG_FILE}" ]] && command -v jq &>/dev/null; then
        while IFS= read -r line; do
            [[ -n "${line}" ]] && dirs_ref+=("${line}")
        # || true: extra_dirs puede no existir en el JSON — fallo esperado y aceptable
        done < <(jq -r '.extra_dirs[]' "${CONFIG_FILE}" 2>/dev/null || true)
    fi
}

# --- Corregir propietarios de un directorio ---
fix_ownership() {
    local dir="$1"
    local target_user="$2"
    local target_group="$3"

    log_info "  -> Verificando propietarios..."

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_info "  [DRY-RUN] Verificaría propietarios en ${dir}"
        return 0
    fi

    # FIX 5.1: find -xdev no cruza mountpoints (chown -R sí lo haría).
    local bad_count
    bad_count=$(find "${dir}" -xdev \( ! -user "${target_user}" -o ! -group "${target_group}" \) 2>/dev/null | wc -l)

    if [[ "${bad_count}" -gt 0 ]]; then
        execute_cmd "find '${dir}' -xdev \( ! -user '${target_user}' -o ! -group '${target_group}' \) -exec chown '${target_user}:${target_group}' {} +" \
            "Corrigiendo ${bad_count} propietarios en ${dir}"
    else
        log_info "     Propietarios correctos."
    fi
}

# --- Corregir permisos de directorios ---
fix_dir_permissions() {
    local dir="$1"

    log_info "  -> Verificando permisos de directorios..."

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_info "  [DRY-RUN] Verificaría permisos de directorios en ${dir}"
        return 0
    fi

    # FIX 20.2: '! -perm -2000' excluye directorios con setgid (2775) — antes
    # '! -perm 775' los incluía y el chmod 775 les quitaba el bit setgid.
    # FIX 5.1: -xdev no cruza mountpoints.
    local bad_count
    bad_count=$(find "${dir}" -xdev -type d ! -perm -2000 ! -perm "${DIR_PERM}" 2>/dev/null | wc -l)

    if [[ "${bad_count}" -gt 0 ]]; then
        execute_cmd "find '${dir}' -xdev -type d ! -perm -2000 ! -perm '${DIR_PERM}' -exec chmod '${DIR_PERM}' {} +" \
            "Corrigiendo ${bad_count} directorios en ${dir} (preservando setgid)"
    else
        log_info "     Directorios correctos."
    fi
}

# --- Corregir permisos de archivos ---
# IMPORTANTE: Solo aplica a ficheros SIN bit de ejecución.
# Esto preserva el +x de scripts auxiliares que puedan existir en
# directorios multimedia (ej: scripts de post-procesamiento de Sonarr).
fix_file_permissions() {
    local dir="$1"

    log_info "  -> Verificando permisos de archivos..."

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_info "  [DRY-RUN] Verificaría permisos de archivos en ${dir}"
        return 0
    fi

    # Solo ficheros que NO son ejecutables y tienen permisos incorrectos.
    # FIX 5.1: -xdev no cruza mountpoints.
    local bad_count
    bad_count=$(find "${dir}" -xdev -type f ! -executable ! -perm "${FILE_PERM}" 2>/dev/null | wc -l)

    if [[ "${bad_count}" -gt 0 ]]; then
        execute_cmd "find '${dir}' -xdev -type f ! -executable ! -perm '${FILE_PERM}' -exec chmod '${FILE_PERM}' {} +" \
            "Corrigiendo ${bad_count} archivos en ${dir}"
    else
        log_info "     Archivos correctos."
    fi
}

# ===========================================================================
# MAIN
# ===========================================================================
main() {
    trap 'on_error "$?"' ERR

    # --- Inicialización ---
    parse_args "$@"
    log_section "Mantenimiento de Permisos (Smart Fix)"

    # --- 1. Validaciones ---
    validate_root
    require_system_commands find chown chmod id wc realpath
    validate_var "ARR_USER" "${ARR_USER:-}"
    validate_var "ARR_GROUP" "${ARR_GROUP:-}"

    local target_user="${ARR_USER:-media}"
    local target_group="${ARR_GROUP:-media}"

    # Validar que el usuario/grupo de destino existe
    if ! id "${target_user}" &>/dev/null; then
        if [[ "${DRY_RUN}" == "true" ]]; then
            log_warning "[DRY-RUN] Usuario '${target_user}' no existe (normal en simulación)."
            log_success "Mantenimiento de permisos finalizado (simulado)."
            return 0
        else
            log_error "Usuario '${target_user}' no existe. ¿Se ejecutó 10-users.sh?"
            exit 1
        fi
    fi

    # --- 2. Construir lista de directorios ---
    local dirs_to_fix=()
    build_directory_list dirs_to_fix

    if [[ ${#dirs_to_fix[@]} -eq 0 ]]; then
        log_warning "No hay directorios configurados para monitorizar."
        return 0
    fi

    log_info "Objetivo: ${target_user}:${target_group} | Dirs: ${DIR_PERM} | Files: ${FILE_PERM}"

    # --- 3. Bucle de mantenimiento ---
    local dir
    for dir in "${dirs_to_fix[@]}"; do
        if [[ ! -d "${dir}" ]]; then
            log_warning "Directorio no encontrado, saltando: ${dir}"
            continue
        fi

        # FIX 20.3: rechazar rutas inseguras (blacklist/depth/realpath) antes de tocar nada.
        if ! is_safe_path "${dir}"; then
            log_error "SEGURIDAD: ruta insegura omitida: ${dir}"
            continue
        fi

        log_subsection "Analizando: ${dir}"

        fix_ownership "${dir}" "${target_user}" "${target_group}"
        fix_dir_permissions "${dir}"
        fix_file_permissions "${dir}"
    done

    log_success "Mantenimiento de permisos finalizado."
}

main "$@"