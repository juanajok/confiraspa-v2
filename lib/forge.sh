# shellcheck shell=bash
# lib/forge.sh — Modo manifiesto de install.sh (F0 de DESIGN_FORGE.md).
#
# F0 aplica solo la base (hostname y zona horaria) a partir de un manifiesto
# validado y compilado por forge/compile_manifest.py, y deja persistido el plan
# de apps, roles de disco y backups pendientes. No ejecuta etapas.
#
# Recuperación: los dos ajustes convergen por sí mismos, así que el contrato es
# «volver a ejecutar converge». El marcador de estado solo se confirma después
# de verificar; un corte antes del marcador se resuelve reejecutando el mismo
# manifiesto. Un manifiesto distinto sobre un equipo ya inicializado se rechaza.
#
# Requiere lib/utils.sh y lib/validators.sh cargados, REPO_ROOT y DRY_RUN.

# Códigos de salida del modo manifiesto (DESIGN_FORGE.md §F0).
readonly FORGE_EXIT_INVALID=2
readonly FORGE_EXIT_PRECONDITION=3
readonly FORGE_EXIT_APPLY=4

# Rutas del host. install.sh las desasigna antes de cargar esta librería para
# que el entorno heredado no pueda redirigirlas; los tests las fijan antes de
# cargarla para trabajar sobre un árbol temporal.
FORGE_STATE_DIR="${FORGE_STATE_DIR:-/var/lib/confiraspa/forge}"
FORGE_HOSTS_FILE="${FORGE_HOSTS_FILE:-/etc/hosts}"
FORGE_ZONEINFO_DIR="${FORGE_ZONEINFO_DIR:-/usr/share/zoneinfo}"
FORGE_CLOUD_CFG_DIR="${FORGE_CLOUD_CFG_DIR:-/etc/cloud}"

forge_state_file() { printf '%s/state.json\n' "${FORGE_STATE_DIR}"; }

# Devuelve 0 si el host es un equipo gestionado por un manifiesto (existe marcador).
forge_is_managed_host() { [[ -f "$(forge_state_file)" ]]; }

forge_check_dependencies() {
    require_system_commands python3 jq install mv
    # SECURITY: -I aísla el intérprete (sin PYTHONPATH, sin site de usuario ni cwd).
    if ! python3 -I -c 'import yaml' >/dev/null 2>&1; then
        log_error "Falta el módulo python3-yaml (requisito del modo manifiesto)."
        log_error "Instálalo con: apt-get install python3-yaml"
        return "${FORGE_EXIT_PRECONDITION}"
    fi
}

# cloud-init gestiona el hostname si está instalado, no está deshabilitado y
# ninguna configuración fija preserve_hostname: true. En ese caso F0 no compite
# con él: solo verifica (ver F1 en DESIGN_FORGE.md).
forge_is_cloud_init_managed() {
    command -v cloud-init >/dev/null 2>&1 || return 1
    [[ -e "${FORGE_CLOUD_CFG_DIR}/cloud-init.disabled" ]] && return 1
    local cfg
    for cfg in "${FORGE_CLOUD_CFG_DIR}/cloud.cfg" "${FORGE_CLOUD_CFG_DIR}"/cloud.cfg.d/*.cfg; do
        [[ -f "${cfg}" ]] || continue
        if grep -qE '^[[:space:]]*preserve_hostname:[[:space:]]*true([[:space:]]|$)' "${cfg}"; then
            return 1
        fi
    done
    return 0
}

forge_current_hostname() {
    local name=""
    # Fallo de hostnamectl (sin systemd/D-Bus) → se lee /etc/hostname.
    name="$(hostnamectl --static 2>/dev/null)" || name=""
    if [[ -z "${name}" && -r /etc/hostname ]]; then
        name="$(< /etc/hostname)"
    fi
    printf '%s\n' "${name}"
}

forge_current_timezone() {
    local tz=""
    # Fallo de timedatectl → se deriva del enlace /etc/localtime.
    tz="$(timedatectl show -p Timezone --value 2>/dev/null)" || tz=""
    if [[ -z "${tz}" && -L /etc/localtime ]]; then
        tz="$(readlink /etc/localtime)"
        tz="${tz#*zoneinfo/}"
    fi
    printf '%s\n' "${tz}"
}

forge_hosts_has_name() {
    local name="$1"
    grep -qE "^127\.0\.1\.1[[:space:]]+${name}([[:space:]]|$)" "${FORGE_HOSTS_FILE}" 2>/dev/null
}

# Compila el manifiesto en un directorio privado nuevo. Lee UNA sola copia:
# el manifiesto se copia primero y se compila la copia.
# Uso: forge_compile <manifiesto> <dir_salida_vacío>
forge_compile() {
    local manifest="$1" out_dir="$2" rc=0

    if [[ ! -f "${manifest}" || -L "${manifest}" ]]; then
        log_error "El manifiesto no existe o no es un fichero regular: ${manifest}"
        return "${FORGE_EXIT_INVALID}"
    fi
    install -m 0600 -- "${manifest}" "${out_dir}/manifest.input"
    mkdir -m 0700 "${out_dir}/compiled"

    # stdin cerrado: el compilador nunca pregunta nada.
    python3 -I "${REPO_ROOT}/forge/compile_manifest.py" \
        --manifest "${out_dir}/manifest.input" \
        --catalog "${REPO_ROOT}/forge/catalog.json" \
        --zoneinfo "${FORGE_ZONEINFO_DIR}" \
        --out "${out_dir}/compiled" < /dev/null > /dev/null 2> "${out_dir}/compile.err" || rc=$?

    if [[ ${rc} -ne 0 ]]; then
        # El compilador solo emite nombres de campo, nunca valores de entrada.
        local line
        while IFS= read -r line; do
            log_error "${line}"
        done < "${out_dir}/compile.err"
        [[ ${rc} -eq ${FORGE_EXIT_INVALID} ]] && return "${FORGE_EXIT_INVALID}"
        log_error "Fallo interno del compilador del manifiesto (exit ${rc})."
        return "${FORGE_EXIT_APPLY}"
    fi
}

forge_log_plan() {
    local plan="$1"
    log_info "Huella del plan: $(jq -r '.fingerprint' "${plan}")"
    log_info "Base: hostname=$(jq -r '.base.hostname' "${plan}") zona=$(jq -r '.base.timezone' "${plan}")"
    local item
    while IFS= read -r item; do
        log_info "  Rol pendiente de vincular: ${item}"
    done < <(jq -r '.pending.storage_roles[] | "\(.role) → \(.path)"' "${plan}")
    while IFS= read -r item; do
        log_info "  App pendiente: ${item}"
    done < <(jq -r '.pending.apps[] | "\(.id) (roles: \(.requires_roles | join(",") | if . == "" then "-" else . end); credenciales: \(.requires_credentials | length))"' "${plan}")
    if [[ "$(jq -r '.pending.backup != null' "${plan}")" == "true" ]]; then
        log_info "  Backup pendiente: $(jq -r '.pending.backup | "\(.schedule) · retención \(.retention) · rol \(.destinations[0].role)"' "${plan}")"
    else
        log_info "  Backup: deshabilitado"
    fi
}

# Si cloud-init gestiona el hostname, el manifiesto tiene que coincidir con él.
forge_check_hostname_owner() {
    local hostname="$1"
    forge_is_cloud_init_managed || return 0
    [[ "$(forge_current_hostname)" == "${hostname}" ]] && return 0
    log_error "cloud-init gestiona el hostname de este equipo y no coincide con el manifiesto."
    log_error "Usa en el manifiesto el nombre actual, fija 'hostname:' en user-data (lo hace Forge en F1)"
    log_error "o 'preserve_hostname: true'."
    return "${FORGE_EXIT_PRECONDITION}"
}

# Un .env sin marcador no es una instalación previa si es la plantilla que deja
# bootstrap.sh sin editar, o el que Forge iba a publicar (corte antes del
# marcador). Cualquier otro contenido se trata como configuración legacy.
forge_has_legacy_env() {
    local compiled_env="$1"
    [[ -e "${REPO_ROOT}/.env" ]] || return 1
    cmp -s -- "${REPO_ROOT}/.env" "${REPO_ROOT}/.env.example" && return 1
    cmp -s -- "${REPO_ROOT}/.env" "${compiled_env}" && return 1
    return 0
}

# Decide si se puede aplicar. Solo lee: también se ejecuta en dry-run, y todo
# rechazo ocurre antes de publicar nada. Devuelve 0 = aplicar, 10 = ya confirmado y
# verificado (nada que hacer), o FORGE_EXIT_PRECONDITION.
forge_preflight() {
    local fingerprint="$1" hostname="$2" timezone="$3" compiled_env="$4"
    local state_file
    state_file="$(forge_state_file)"

    if [[ -f "${state_file}" ]]; then
        local prev_fp prev_status
        prev_fp="$(jq -r '.fingerprint // ""' "${state_file}")"
        prev_status="$(jq -r '.status // ""' "${state_file}")"
        if [[ "${prev_fp}" != "${fingerprint}" ]]; then
            log_error "Este equipo ya se inicializó con otro manifiesto (huella distinta)."
            log_error "Cambiar la configuración de un equipo gestionado requiere operaciones tipadas, no reaplicar Forge."
            return "${FORGE_EXIT_PRECONDITION}"
        fi
        if [[ "${prev_status}" == "confirmado" ]] && forge_verify "${hostname}" "${timezone}" quiet; then
            return 10
        fi
        log_info "Generación previa con la misma huella en estado '${prev_status}': se reaplica el plan."
    elif forge_has_legacy_env "${compiled_env}"; then
        log_error "Hay una configuración legacy (${REPO_ROOT}/.env) sin marcador de Forge."
        log_error "Importar una instalación existente requiere su propio diseño; no se sobrescribe."
        return "${FORGE_EXIT_PRECONDITION}"
    fi
    forge_check_hostname_owner "${hostname}"
}

# Publica <src> en <dst> de forma atómica: temporal en el mismo directorio y
# renombrado. Hace backup del destino previo si existe.
forge_publish_file() {
    local src="$1" dst="$2" mode="$3" backup="${4:-backup}"
    local tmp="${dst}.forge-tmp"
    [[ "${backup}" == "backup" ]] && create_backup "${dst}"
    execute_cmd "install -m ${mode} -- $(printf '%q' "${src}") $(printf '%q' "${tmp}")" \
        "Preparando $(basename "${dst}")" || return "${FORGE_EXIT_APPLY}"
    execute_cmd "mv -f -- $(printf '%q' "${tmp}") $(printf '%q' "${dst}")" \
        "Publicando $(basename "${dst}")" || return "${FORGE_EXIT_APPLY}"
}

forge_publish() {
    local compiled="$1"
    # SECURITY: el estado de Forge (plan, manifiesto normalizado) solo para root.
    execute_cmd "install -d -m 0700 -- $(printf '%q' "${FORGE_STATE_DIR}") $(printf '%q' "${FORGE_STATE_DIR}/projections")" \
        "Preparando directorio de estado de Forge" || return "${FORGE_EXIT_APPLY}"

    # SECURITY: .env con modo 0600 (puede recibir credenciales en fases posteriores).
    forge_publish_file "${compiled}/env" "${REPO_ROOT}/.env" 0600 || return $?
    forge_publish_file "${compiled}/normalized.json" "${FORGE_STATE_DIR}/manifest.normalized.json" 0600 || return $?
    forge_publish_file "${compiled}/plan.json" "${FORGE_STATE_DIR}/plan.json" 0600 || return $?
    # Desviación consciente del diseño: en F0 las proyecciones JSON del núcleo se
    # guardan en el estado de Forge y NO sustituyen configs/static/ (ficheros
    # versionados en el repo). Se publicarán cuando cada etapa entre en el modo
    # manifiesto con una forma de indicar a los scripts su directorio de config.
    local projection
    for projection in "${compiled}"/projections/*.json; do
        forge_publish_file "${projection}" "${FORGE_STATE_DIR}/projections/$(basename "${projection}")" 0600 || return $?
    done
}

forge_apply_hostname() {
    local hostname="$1" current
    current="$(forge_current_hostname)"

    if forge_is_cloud_init_managed; then
        forge_check_hostname_owner "${hostname}" || return $?
        log_info "Hostname gestionado por cloud-init y coherente con el manifiesto."
        return 0
    fi

    if [[ "${current}" != "${hostname}" ]]; then
        execute_cmd "hostnamectl set-hostname $(printf '%q' "${hostname}")" \
            "Fijando hostname: ${hostname}" || return "${FORGE_EXIT_APPLY}"
    else
        log_info "Hostname ya es '${hostname}'."
    fi

    if ! forge_hosts_has_name "${hostname}"; then
        create_backup "${FORGE_HOSTS_FILE}"
        # El hostname está validado como etiqueta DNS [a-z0-9-]: seguro en sed y en el comando.
        if grep -qE '^127\.0\.1\.1[[:space:]]' "${FORGE_HOSTS_FILE}" 2>/dev/null; then
            execute_cmd "sed -i 's/^127\.0\.1\.1[[:space:]].*/127.0.1.1\t${hostname}/' $(printf '%q' "${FORGE_HOSTS_FILE}")" \
                "Actualizando 127.0.1.1 en $(basename "${FORGE_HOSTS_FILE}")" || return "${FORGE_EXIT_APPLY}"
        else
            execute_cmd "printf '127.0.1.1\t%s\n' $(printf '%q' "${hostname}") >> $(printf '%q' "${FORGE_HOSTS_FILE}")" \
                "Añadiendo 127.0.1.1 a $(basename "${FORGE_HOSTS_FILE}")" || return "${FORGE_EXIT_APPLY}"
        fi
    fi
}

forge_apply_timezone() {
    local timezone="$1"
    if [[ "$(forge_current_timezone)" != "${timezone}" ]]; then
        execute_cmd "timedatectl set-timezone $(printf '%q' "${timezone}")" \
            "Fijando zona horaria: ${timezone}" || return "${FORGE_EXIT_APPLY}"
    else
        log_info "Zona horaria ya es '${timezone}'."
    fi
}

# Verifica los ajustes base. Con un tercer argumento no registra errores.
forge_verify() {
    local hostname="$1" timezone="$2" quiet="${3:-}" ok=0
    if [[ "$(forge_current_hostname)" != "${hostname}" ]]; then
        [[ -z "${quiet}" ]] && log_error "Verificación: el hostname no es el del manifiesto."
        ok=1
    fi
    if ! forge_is_cloud_init_managed && ! forge_hosts_has_name "${hostname}"; then
        [[ -z "${quiet}" ]] && log_error "Verificación: falta 127.0.1.1 ${hostname} en $(basename "${FORGE_HOSTS_FILE}")."
        ok=1
    fi
    if [[ "$(forge_current_timezone)" != "${timezone}" ]]; then
        [[ -z "${quiet}" ]] && log_error "Verificación: la zona horaria no es la del manifiesto."
        ok=1
    fi
    return "${ok}"
}

# Escribe el marcador de estado de forma atómica.
# Uso: forge_write_state <huella> <confirmado|requiere_intervencion> <fase>
forge_write_state() {
    local fingerprint="$1" status="$2" phase="$3" work_dir="$4"
    local release=""
    # La versión es informativa: un checkout sin git no debe impedir el marcador.
    release="$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null)" || release="desconocida"
    jq -n --arg fp "${fingerprint}" --arg st "${status}" --arg ph "${phase}" \
          --arg rel "${release}" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
          '{fingerprint: $fp, status: $st, phase: $ph, release: $rel, updated_at: $ts}' \
          > "${work_dir}/state.json" || return "${FORGE_EXIT_APPLY}"
    # El marcador se reescribe en cada ejecución: sin copia .bak (no es config).
    forge_publish_file "${work_dir}/state.json" "$(forge_state_file)" 0600 nobackup
}

# Punto de entrada. Uso: forge_run_manifest <manifiesto>
forge_run_manifest() {
    local manifest="$1" work_dir rc=0
    forge_check_dependencies || return $?

    work_dir="$(mktemp -d)"
    _forge_run "${manifest}" "${work_dir}" || rc=$?
    rm -rf -- "${work_dir}"
    return "${rc}"
}

_forge_run() {
    local manifest="$1" work_dir="$2" rc=0

    log_section "Manifiesto: validación y compilación"
    forge_compile "${manifest}" "${work_dir}" || return $?

    # _forge_run se invoca en un contexto `|| rc=$?`, donde set -e no actúa:
    # cada paso que puede fallar se comprueba explícitamente.
    local compiled="${work_dir}/compiled" fingerprint hostname timezone
    fingerprint="$(< "${compiled}/fingerprint")" || return "${FORGE_EXIT_APPLY}"
    hostname="$(jq -er '.system.hostname' "${compiled}/normalized.json")" || return "${FORGE_EXIT_APPLY}"
    timezone="$(jq -er '.system.timezone' "${compiled}/normalized.json")" || return "${FORGE_EXIT_APPLY}"
    if [[ ! "${fingerprint}" =~ ^[0-9a-f]{64}$ ]]; then
        log_error "Huella del plan con formato inesperado."
        return "${FORGE_EXIT_APPLY}"
    fi
    forge_log_plan "${compiled}/plan.json"

    forge_preflight "${fingerprint}" "${hostname}" "${timezone}" "${compiled}/env" || rc=$?
    if [[ ${rc} -eq 10 ]]; then
        log_success "El equipo ya está en el estado del manifiesto (generación confirmada y verificada)."
        return 0
    fi
    [[ ${rc} -ne 0 ]] && return "${rc}"

    if [[ "${DRY_RUN}" == "true" ]]; then
        log_info "[DRY-RUN] Hostname actual: '$(forge_current_hostname)' → '${hostname}'."
        log_info "[DRY-RUN] Zona actual: '$(forge_current_timezone)' → '${timezone}'."
        if forge_is_cloud_init_managed; then
            log_info "[DRY-RUN] cloud-init gestiona el hostname: solo se verificaría."
        fi
        log_info "[DRY-RUN] Se publicarían ${REPO_ROOT}/.env y el plan en ${FORGE_STATE_DIR}."
        log_warning "[DRY-RUN] Sin cambios: no se escribe configuración ni se toca el host."
        return 0
    fi

    log_section "Manifiesto: publicación"
    forge_publish "${compiled}" || rc=$?
    if [[ ${rc} -ne 0 ]]; then
        forge_write_state "${fingerprint}" requiere_intervencion publicacion "${work_dir}" || true  # el error original manda
        return "${rc}"
    fi

    log_section "Manifiesto: ajustes base"
    forge_apply_hostname "${hostname}" || rc=$?
    [[ ${rc} -eq 0 ]] && { forge_apply_timezone "${timezone}" || rc=$?; }
    if [[ ${rc} -ne 0 ]]; then
        # Mejor esfuerzo: si tampoco se puede escribir el marcador, el error
        # original es el que debe ver el operador (y reejecutar converge).
        forge_write_state "${fingerprint}" requiere_intervencion ajustes_base "${work_dir}" || true
        return "${rc}"
    fi

    if ! forge_verify "${hostname}" "${timezone}"; then
        forge_write_state "${fingerprint}" requiere_intervencion verificacion "${work_dir}" || true  # ver arriba
        return "${FORGE_EXIT_APPLY}"
    fi

    forge_write_state "${fingerprint}" confirmado completado "${work_dir}" || return "${FORGE_EXIT_APPLY}"
    log_success "Base aplicada y verificada. Apps, discos y backups quedan pendientes del alta."
}
