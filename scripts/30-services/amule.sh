#!/usr/bin/env bash
# scripts/30-services/amule.sh
# v4.2 - Interfaz web con amuleapi si está disponible; amuleweb en caso contrario

set -euo pipefail
IFS=$'\n\t'

# ===========================================================================
# CABECERA UNIVERSAL
# ===========================================================================
SCRIPT_NAME="$(basename "$0")"
# Cabecera universal: SCRIPT_NAME se mantiene aunque este script no lo use.
# shellcheck disable=SC2034
readonly SCRIPT_NAME
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR

if [[ -z "${REPO_ROOT:-}" ]]; then
    REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
    export REPO_ROOT
fi

source "${REPO_ROOT}/lib/utils.sh"
source "${REPO_ROOT}/lib/validators.sh"

[[ -f "${REPO_ROOT}/.env" ]] && source "${REPO_ROOT}/.env"

# --- VARIABLES DE ESTADO GLOBAL (Para que los traps funcionen) ---
TEMP_WORK_DIR=""
RESTORE_CONF=false
USE_AMULEAPI=false

# ===========================================================================
# CONSTANTES
# ===========================================================================
readonly SERVICE_NAME="amule-daemon"
readonly AMULE_USER="amule"
readonly AMULE_HOME="/var/lib/amule"
readonly CONF_DIR="${AMULE_HOME}/.aMule"
readonly TEMPLATE_FILE="${REPO_ROOT}/configs/static/templates/amule.conf"
readonly TARGET_CONF="${CONF_DIR}/amule.conf"
readonly DEFAULT_FILE="/etc/default/amule-daemon"
readonly AMULE_WEB_PORT="4711"
readonly USER_WRAPPER="/usr/share/amule/amuled_user_wrapper.sh"
readonly HOME_WRAPPER="/usr/share/amule/amuled_home_wrapper.sh"
readonly MEDIA_GROUP="${ARR_GROUP:-media}"

export DIR_TORRENTS="${DIR_TORRENTS:-/media/Descargas/torrents/completos}"
export DIR_TORRENTS_TEMP="${DIR_TORRENTS_TEMP:-/media/Descargas/torrents/temp}"

DRY_RUN="${DRY_RUN:-false}"

# ===========================================================================
# MANEJO DE ERRORES Y LIMPIEZA
# ===========================================================================

on_error() {
    local exit_code="${1:-1}"
    log_error "Error en aMule (línea ${BASH_LINENO[0]}, exit code ${exit_code})."
    exit "${exit_code}"
}

# Repone el amule.conf anterior si el script falla después de sustituirlo.
restore_conf() {
    local previous="${TEMP_WORK_DIR}/amule.conf.prev"
    [[ -f "${previous}" ]] || return 0
    log_warning "Restaurando el amule.conf anterior..."
    # amuled reescribe amule.conf al salir: hay que pararlo antes de restaurar.
    if execute_cmd "systemctl stop ${SERVICE_NAME}" "Deteniendo aMule" &&
       execute_cmd "cp -a ${previous} ${TARGET_CONF}" "Restaurando amule.conf" &&
       execute_cmd "systemctl start ${SERVICE_NAME}" "Arrancando aMule con la configuración anterior"; then
        log_info "Configuración anterior restaurada."
    else
        log_error "No se pudo restaurar la configuración anterior de aMule."
    fi
}

cleanup() {
    local exit_code=$?
    if [[ "${exit_code}" -ne 0 && "${RESTORE_CONF}" == true ]]; then
        restore_conf
    fi
    # Usamos :- para evitar error de set -u si la variable está vacía
    if [[ -n "${TEMP_WORK_DIR:-}" && -d "${TEMP_WORK_DIR}" ]]; then
        rm -rf "${TEMP_WORK_DIR}"
    fi
}

# Registramos los traps al principio del script
trap 'on_error "$?"' ERR
trap cleanup EXIT

# ===========================================================================
# FUNCIONES DE APOYO (Mantenemos las que ya tenías que funcionan bien)
# ===========================================================================

ensure_amule_user() {
    if ! id "${AMULE_USER}" &>/dev/null; then
        execute_cmd "useradd --system --home-dir ${AMULE_HOME} --shell /bin/false ${AMULE_USER}" \
            "Creando usuario de sistema: ${AMULE_USER}"
    fi
    assert_system_state "getent group '${MEDIA_GROUP}'" "El grupo ${MEDIA_GROUP} no existe."
    if ! grep -qw "${MEDIA_GROUP}" < <(id -nG "${AMULE_USER}"); then
        execute_cmd "usermod -aG ${MEDIA_GROUP} ${AMULE_USER}" "Añadiendo amule al grupo ${MEDIA_GROUP}"
    fi
}

ensure_directories() {
    for dir in "${AMULE_HOME}" "${CONF_DIR}"; do
        execute_cmd "install -d -o ${AMULE_USER} -g ${AMULE_USER} -m 750 ${dir}" "Asegurando directorio interno: $dir"
    done
    for dir in "${DIR_TORRENTS}" "${DIR_TORRENTS_TEMP}"; do
        execute_cmd "install -d -o ${AMULE_USER} -g ${MEDIA_GROUP} -m 2775 ${dir}" "Asegurando directorio NAS: $dir"
        execute_cmd "chmod g+s ${dir}" "Activando SetGID en $dir"
    done
}

# amuleapi (aMule >= 3.1) sustituye a amuleweb, obsoleto desde esa versión.
detect_web_interface() {
    USE_AMULEAPI=false
    if ! command -v amuleapi &>/dev/null; then
        log_info "amuleapi no está instalado: se usará amuleweb."
        return 0
    fi

    # Solo interesa el texto: algunas versiones devuelven un código distinto de 0 con --help.
    local help_text
    help_text="$(amuleapi --help 2>&1)" || log_debug "amuleapi --help devolvió un código distinto de 0."
    # SECURITY: aMule 3.1 solo acepta la contraseña como argumento, visible en ps.
    if [[ "${help_text}" != *set-admin-pass-stdin* ]]; then
        log_warning "Esta versión de amuleapi no admite contraseñas por stdin (requiere aMule 3.2): se usará amuleweb."
        return 0
    fi
    USE_AMULEAPI=true
    log_info "amuleapi detectado: sustituye a amuleweb en el puerto ${AMULE_WEB_PORT}."
}

# amuled lanza amuleapi con un token temporal, así que no necesita la contraseña EC.
setup_amuleapi_password() {
    # SECURITY: la contraseña viaja por stdin; nunca en argumentos ni en el log.
    printf '%s\n' "${AMULE_WEB_PASS}" | execute_cmd \
        "runuser -u ${AMULE_USER} -- amuleapi --config-dir=${CONF_DIR} --set-admin-pass-stdin" \
        "Estableciendo la contraseña de amuleapi (AMULE_WEB_PASS)"
}

write_override() {
    local override_dir="/etc/systemd/system/${SERVICE_NAME}.service.d"
    local content='[Service]\nUMask=0002\n'
    # La unidad de Debian (aMule >= 3.1) usa 'runuser USUARIO script', que pasa por el
    # shell del usuario y falla con /bin/false. 'runuser -u' no necesita shell.
    if [[ -e "${USER_WRAPPER}" ]]; then
        content+="ExecStart=\nExecStart=/usr/sbin/runuser -u ${AMULE_USER} -- ${HOME_WRAPPER}\n"
    fi
    execute_cmd "mkdir -p ${override_dir}" "Creando directorio de override"
    printf '%b' "${content}" | execute_cmd "tee ${override_dir}/override.conf" "Aplicando override de systemd"
}

setup_configs() {
    local work_dir="$1"
    
    local candidate_default="${work_dir}/amule-daemon.default"
    cat <<EOF > "${candidate_default}"
# Generado por Confiraspa
AMULED_USER="${AMULE_USER}"
AMULED_HOME="${AMULE_HOME}"
EOF
    execute_cmd "cp ${candidate_default} ${DEFAULT_FILE}" "Instalando configuración de demonio"

    local amule_pass_md5 amule_web_pass_md5
    amule_pass_md5=$(printf '%s' "${AMULE_PASS}" | md5sum | awk '{print $1}')
    amule_web_pass_md5=$(printf '%s' "${AMULE_WEB_PASS}" | md5sum | awk '{print $1}')

    export AMULE_HOME DIR_TORRENTS DIR_TORRENTS_TEMP HOSTNAME
    export AMULE_PASS_MD5="${amule_pass_md5}"
    export AMULE_WEB_PASS_MD5="${amule_web_pass_md5}"
    # Solo una interfaz activa: ambas usan el mismo puerto.
    export AMULE_WEBSERVER_ENABLED=1 AMULE_API_ENABLED=0
    if [[ "${USE_AMULEAPI}" == true ]]; then
        AMULE_WEBSERVER_ENABLED=0
        AMULE_API_ENABLED=1
    fi

    local candidate_conf="${work_dir}/amule.conf"
    # Lista SHELL-FORMAT de envsubst: las comillas simples son intencionadas.
    # shellcheck disable=SC2016
    envsubst '${AMULE_HOME} ${DIR_TORRENTS} ${DIR_TORRENTS_TEMP} ${HOSTNAME} ${AMULE_PASS_MD5} ${AMULE_WEB_PASS_MD5} ${AMULE_WEBSERVER_ENABLED} ${AMULE_API_ENABLED}' \
        < "${TEMPLATE_FILE}" > "${candidate_conf}"

    # amuled reescribe amule.conf al salir: si sigue en marcha, pisaría el fichero nuevo.
    execute_cmd "systemctl stop ${SERVICE_NAME}" "Deteniendo aMule para actualizar su configuración"
    if [[ "${DRY_RUN}" != true && -f "${TARGET_CONF}" ]]; then
        create_backup "${TARGET_CONF}"
        cp -a "${TARGET_CONF}" "${work_dir}/amule.conf.prev"
        RESTORE_CONF=true
    fi
    execute_cmd "install -o ${AMULE_USER} -g ${AMULE_USER} -m 600 ${candidate_conf} ${TARGET_CONF}" "Instalando amule.conf"
}

# ===========================================================================
# MAIN
# ===========================================================================
main() {
    validate_root
    require_system_commands install systemctl id jq md5sum envsubst runuser
    # SECURITY: 'raspberry' es la credencial más conocida del ecosistema RPi.
    # Abortar si las contraseñas no están definidas explícitamente en .env.
    validate_var "AMULE_PASS"
    validate_var "AMULE_WEB_PASS"

    log_section "Configuración de Red P2P (aMule)"

    detect_web_interface
    ensure_amule_user
    ensure_directories

    # Asignamos a la variable GLOBAL
    TEMP_WORK_DIR=$(mktemp -d)
    
    setup_configs "${TEMP_WORK_DIR}"

    if [[ "${USE_AMULEAPI}" == true ]]; then
        setup_amuleapi_password
    fi
    write_override

    execute_cmd "systemctl daemon-reload" "Recargando systemd"
    execute_cmd "systemctl enable ${SERVICE_NAME}" "Habilitando servicio"
    execute_cmd "systemctl restart ${SERVICE_NAME}" "Reiniciando aMule con nueva configuración"

    if wait_for_service "localhost" "${AMULE_WEB_PORT}" "aMule Web UI" 30; then
        log_success "aMule operativo en http://$(get_ip_address):${AMULE_WEB_PORT}"
    else
        log_error "aMule no responde."
        exit 1
    fi
}

main "$@"