#!/usr/bin/env bash
# tests/test_forge_manifest.sh — F0 de Forge (DESIGN_FORGE.md).
#
# 1. Compilador: manifiestos válidos e inválidos (loader YAML restringido,
#    esquema v1, perfiles) y que los errores no filtran valores de entrada.
# 2. lib/forge.sh sobre un árbol temporal, con hostnamectl/timedatectl falsos:
#    dry-run sin efectos, aplicación, reejecución convergente, manifiesto
#    distinto, configuración legacy, corte a mitad y cloud-init.
# 3. install.sh: --manifest y --only son incompatibles.
#
# No necesita root ni toca el host. Uso: bash tests/test_forge_manifest.sh
#
# Los asserts son expresiones entre comillas simples que `check` evalúa con
# eval en el momento: que no se expandan al pasarlas es intencionado (SC2016),
# y las variables que solo se leen dentro de ellas parecen sin uso (SC2034).
# shellcheck disable=SC2016,SC2034
set -euo pipefail

REPO_ROOT_REAL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for c in python3 jq; do
    command -v "$c" >/dev/null 2>&1 || { echo "SKIP: '$c' no disponible"; exit 0; }
done
python3 -I -c 'import yaml' 2>/dev/null || { echo "SKIP: python3-yaml no disponible"; exit 0; }
[[ -f /usr/share/zoneinfo/Europe/Madrid ]] || { echo "SKIP: base IANA no disponible"; exit 0; }

TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
fail=0
ok()   { echo "OK   $1"; }
bad()  { echo "FAIL $1"; fail=1; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

# =============================================================================
# 1. COMPILADOR
# =============================================================================
compile() {  # compile <yaml> → deja rc en $crc y stderr en $TMP/c.err
    rm -rf "$TMP/c" && mkdir "$TMP/c"
    printf '%s' "$1" > "$TMP/m.yaml"
    crc=0
    python3 -I "$REPO_ROOT_REAL/forge/compile_manifest.py" --manifest "$TMP/m.yaml" \
        --catalog "$REPO_ROOT_REAL/forge/catalog.json" --out "$TMP/c" \
        >/dev/null 2>"$TMP/c.err" || crc=$?
}
expect_invalid() {  # expect_invalid <desc> <yaml>
    compile "$2"
    if [[ $crc -eq 2 ]] && ! grep -q 'SECRETO' "$TMP/c.err"; then ok "rechaza: $1"; else bad "rechaza: $1 (rc=$crc: $(cat "$TMP/c.err"))"; fi
}

VALID='schema_version: 1
profile: multimedia
system:
  hostname: confiraspa-salon
  timezone: Europe/Madrid
storage:
  roles:
    - library
    - backup
apps:
  enabled:
    - plex
backup:
  schedule: "0 4 * * *"
  retention: 5
  destinations:
    - type: local
      role: backup
'
compile "$VALID"
check "ejemplo de DESIGN_FORGE.md compila" '[[ $crc -eq 0 ]]'
check "env con asignaciones literales" "grep -qx \"HOSTNAME='confiraspa-salon'\" '$TMP/c/env' && grep -qx \"SSH_PORT='22'\" '$TMP/c/env'"
check "env sin rol downloads no define PATH_DOWNLOADS" "! grep -q '^PATH_DOWNLOADS=' '$TMP/c/env'"
check "salidas en modo 0600" "[[ \$(stat -c %a '$TMP/c/env') == 600 && \$(stat -c %a '$TMP/c/plan.json') == 600 ]]"
check "plan con plex pendiente" "jq -e '.pending.apps[0].id == \"plex\"' '$TMP/c/plan.json' >/dev/null"
check "proyección mounts.json vacía" "jq -e '.puntos_de_montaje == []' '$TMP/c/projections/mounts.json' >/dev/null"
fp1="$(cat "$TMP/c/fingerprint")"
compile 'schema_version: 1
profile: multimedia
backup: {retention: 5, schedule: "0 4 * * *", destinations: [{role: backup, type: local}]}
apps: {enabled: [plex]}
storage: {roles: [backup, library]}
system: {timezone: Europe/Madrid, hostname: confiraspa-salon}
'
check "la huella no depende del orden de claves ni de roles" "[[ \$crc -eq 0 && \"\$(cat '$TMP/c/fingerprint')\" == '$fp1' ]]"

compile 'schema_version: 1
profile: nas_familiar
system: {hostname: no}'
check "'no' sin comillas es cadena, no booleano" "[[ \$crc -eq 0 ]] && jq -e '.system.hostname == \"no\"' '$TMP/c/normalized.json' >/dev/null"
compile 'schema_version: 1
profile: nas_familiar'
check "el perfil aporta backup y roles" "jq -e '.backup.retention == 7 and .storage.roles == [\"library\",\"backup\"]' '$TMP/c/normalized.json' >/dev/null"
compile 'schema_version: 1
profile: nas_familiar
backup: {destinations: []}'
check "backup.destinations: [] deshabilita el backup" "jq -e '.backup == null' '$TMP/c/normalized.json' >/dev/null"

compile 'schema_version: 1
profile: solo_confitura'
check "solo_confitura no añade nada" "jq -e '.apps.enabled == [] and .storage.roles == [] and .backup == null' '$TMP/c/normalized.json' >/dev/null"
compile 'schema_version: 1
profile: todo
apps: {enabled: []}'
check "una selección vacía sigue vacía en cualquier perfil" "[[ \$crc -eq 0 ]] && jq -e '.apps.enabled == []' '$TMP/c/normalized.json' >/dev/null"
compile 'schema_version: 1
profile: descargas
apps: {enabled: [arr_suite, radarr, transmission]}'
check "arr_suite equivale a sus aplicaciones" "jq -e '.apps.enabled == [\"transmission\",\"prowlarr\",\"radarr\",\"lidarr\"]' '$TMP/c/normalized.json' >/dev/null"
for name in $(jq -r '.profiles | keys[]' "$REPO_ROOT_REAL/forge/catalog.json"); do
    compile "schema_version: 1
profile: $name"
    check "el perfil $name compila" '[[ $crc -eq 0 ]]'
done
expect_invalid "dependencia ausente" 'schema_version: 1
profile: descargas
apps: {enabled: [sonarr]}'

expect_invalid "clave duplicada" 'schema_version: 1
profile: todo
profile: todo'
expect_invalid "ancla y alias" 'schema_version: &a 1
profile: todo
x: *a'
expect_invalid "etiqueta explícita" 'schema_version: !!int 1
profile: todo'
expect_invalid "clave de fusión <<" 'schema_version: 1
profile: todo
system:
  <<: {hostname: SECRETO}'
expect_invalid "clave desconocida sin filtrar su nombre" 'schema_version: 1
profile: todo
SECRETO: 1'
expect_invalid "ssh_port ya no existe en v1" 'schema_version: 1
profile: todo
system: {ssh_port: 22}'
expect_invalid "hostname con mayúsculas (sin filtrar el valor)" 'schema_version: 1
profile: todo
system: {hostname: SECRETO}'
expect_invalid "zona horaria con ..'" 'schema_version: 1
profile: todo
system: {timezone: ../SECRETO}'
expect_invalid "zona horaria inexistente" 'schema_version: 1
profile: todo
system: {timezone: Europe/SECRETO}'
expect_invalid "schema_version booleano" 'schema_version: true
profile: todo'
expect_invalid "perfil desconocido" 'schema_version: 1
profile: SECRETO'
expect_invalid "app fuera del catálogo" 'schema_version: 1
profile: todo
apps: {enabled: [SECRETO]}'
expect_invalid "rol requerido ausente" 'schema_version: 1
profile: descargas
storage: {roles: [library]}'
expect_invalid "destino de backup sin su rol" 'schema_version: 1
profile: nas_familiar
storage: {roles: [library]}'
expect_invalid "cron fuera de rango" 'schema_version: 1
profile: nas_familiar
backup: {schedule: "61 4 * * *"}'
expect_invalid "retención fuera de rango" 'schema_version: 1
profile: nas_familiar
backup: {retention: 366}'
expect_invalid "dos documentos" 'schema_version: 1
profile: todo
---
x: 1'
expect_invalid "anidación > 16" "x: $(python3 -c 'print("["*20 + "]"*20)')"
expect_invalid "más de 64 KiB" "$(python3 -c 'print("#" * 70000)')"
expect_invalid "vacío" ''

# =============================================================================
# 2. lib/forge.sh SOBRE UN ÁRBOL TEMPORAL
# =============================================================================
ROOT="$TMP/root"
mkdir -p "$ROOT" "$TMP/bin" "$TMP/cloud"
ln -s "$REPO_ROOT_REAL/forge" "$ROOT/forge"
cp "$REPO_ROOT_REAL/.env.example" "$ROOT/.env.example"

# hostnamectl/timedatectl falsos: execute_cmd usa `bash -c`, así que se
# inyectan por PATH (no como funciones) y guardan el estado en ficheros.
cat > "$TMP/bin/hostnamectl" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  --static) cat "$FAKE_DIR/hostname" ;;
  set-hostname) printf '%s\n' "$2" > "$FAKE_DIR/hostname" ;;
esac
EOF
cat > "$TMP/bin/timedatectl" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  show) cat "$FAKE_DIR/timezone" ;;
  set-timezone) [[ -n "${FAKE_FAIL_TZ:-}" ]] && exit 1; printf '%s\n' "$2" > "$FAKE_DIR/timezone" ;;
esac
EOF
chmod +x "$TMP/bin/hostnamectl" "$TMP/bin/timedatectl"

export FAKE_DIR="$TMP/fake" PATH="$TMP/bin:$PATH" LOG_FILE=/dev/null
reset_host() {
    rm -rf "$FAKE_DIR" "$TMP/state" "$ROOT/.env" "$ROOT/.env.bak."* "$TMP/hosts"* && mkdir -p "$FAKE_DIR"
    echo raspberrypi > "$FAKE_DIR/hostname"
    echo Etc/UTC > "$FAKE_DIR/timezone"
    printf '127.0.0.1\tlocalhost\n127.0.1.1\traspberrypi\n' > "$TMP/hosts"
}

run_forge() {  # run_forge <yaml> [dry] → rc en $frc
    printf '%s' "$1" > "$TMP/manifest.yaml"
    frc=0
    (
        export REPO_ROOT="$ROOT" DRY_RUN="${2:-false}"
        export FORGE_STATE_DIR="$TMP/state" FORGE_HOSTS_FILE="$TMP/hosts" FORGE_CLOUD_CFG_DIR="$TMP/cloud"
        # shellcheck source=../lib/utils.sh
        source "$REPO_ROOT_REAL/lib/utils.sh"
        # shellcheck source=../lib/validators.sh
        source "$REPO_ROOT_REAL/lib/validators.sh"
        # shellcheck source=../lib/forge.sh
        source "$REPO_ROOT_REAL/lib/forge.sh"
        # cloud-init se controla desde el test, no desde el host que lo ejecuta.
        # shellcheck disable=SC2329  # la invoca lib/forge.sh
        forge_is_cloud_init_managed() { [[ -n "${FAKE_CLOUD_INIT:-}" ]]; }
        forge_run_manifest "$TMP/manifest.yaml"
    ) >/dev/null 2>"$TMP/forge.err" || frc=$?
}
state() { jq -r ".$1" "$TMP/state/state.json"; }

reset_host
run_forge "$VALID" true
check "dry-run: rc 0" '[[ $frc -eq 0 ]]'
check "dry-run: no escribe .env ni estado ni toca el host" "[[ ! -e '$ROOT/.env' && ! -e '$TMP/state' ]] && grep -qx raspberrypi '$FAKE_DIR/hostname'"

run_forge "$VALID"
check "aplica: rc 0" '[[ $frc -eq 0 ]]'
check "aplica: hostname, /etc/hosts y zona" "grep -qx confiraspa-salon '$FAKE_DIR/hostname' && grep -qP '^127\.0\.1\.1\tconfiraspa-salon$' '$TMP/hosts' && grep -qx Europe/Madrid '$FAKE_DIR/timezone'"
check "aplica: .env 0600 publicado" "[[ \$(stat -c %a '$ROOT/.env') == 600 ]] && grep -qx \"TIMEZONE='Europe/Madrid'\" '$ROOT/.env'"
check "aplica: marcador confirmado" '[[ "$(state status)" == confirmado ]]'
check "aplica: /etc/hosts respaldado antes de cambiar" "compgen -G '$TMP/hosts.bak.*' >/dev/null"
check "aplica: plan y proyecciones en el estado" "[[ -f '$TMP/state/plan.json' && -f '$TMP/state/projections/mounts.json' ]]"
check "aplica: no toca configs/static del repo" '[[ ! -e "$ROOT/configs" ]]'

ts1="$(state updated_at)"; sleep 1
run_forge "$VALID"
check "reejecución confirmada: rc 0 sin reescribir" "[[ \$frc -eq 0 && \"\$(state updated_at)\" == '$ts1' ]] && ! compgen -G '$ROOT/.env.bak.*' >/dev/null"

run_forge "$(printf '%s' "$VALID" | sed 's/confiraspa-salon/otro-nombre/')"
check "manifiesto distinto sobre equipo inicializado: rc 3" '[[ $frc -eq 3 ]] && grep -qx confiraspa-salon "$FAKE_DIR/hostname"'

reset_host
echo 'HOSTNAME="legacy"' > "$ROOT/.env"
run_forge "$VALID"
check "configuración legacy sin marcador: rc 3 y .env intacto" '[[ $frc -eq 3 ]] && grep -qx "HOSTNAME=\"legacy\"" "$ROOT/.env"'

# bootstrap.sh deja un .env copiado de la plantilla: no es una instalación previa.
reset_host
cp "$ROOT/.env.example" "$ROOT/.env"
run_forge "$VALID" true
check "dry-run tras bootstrap: rc 0" '[[ $frc -eq 0 ]]'
run_forge "$VALID"
check "tras bootstrap (.env = plantilla): aplica" '[[ $frc -eq 0 && "$(state status)" == confirmado ]]'

reset_host
echo 'HOSTNAME="legacy"' > "$ROOT/.env"
run_forge "$VALID" true
check "dry-run con configuración legacy: rc 3 y sin efectos" '[[ $frc -eq 3 && ! -e "$TMP/state" ]]'

# Corte tras publicar .env y antes del marcador: reejecutar converge.
reset_host
run_forge "$VALID"
rm -rf "$TMP/state"
run_forge "$VALID"
check "corte sin marcador con .env ya publicado: converge" '[[ $frc -eq 0 && "$(state status)" == confirmado ]]'

reset_host
FAKE_FAIL_TZ=1 run_forge "$VALID"
check "corte en ajustes base: rc 4 y requiere_intervencion" '[[ $frc -eq 4 && "$(state status)" == requiere_intervencion && "$(state phase)" == ajustes_base ]]'
run_forge "$VALID"
check "reejecutar tras el corte converge" '[[ $frc -eq 0 && "$(state status)" == confirmado ]] && grep -qx Europe/Madrid "$FAKE_DIR/timezone"'

reset_host
FAKE_CLOUD_INIT=1 run_forge "$VALID"
check "cloud-init con otro hostname: rc 3 y no lo cambia" '[[ $frc -eq 3 ]] && grep -qx raspberrypi "$FAKE_DIR/hostname"'
check "cloud-init con otro hostname: no publica .env ni estado" '[[ ! -e "$ROOT/.env" && ! -e "$TMP/state" ]]'
FAKE_CLOUD_INIT=1 run_forge "$VALID" true
check "dry-run con cloud-init y otro hostname: rc 3" '[[ $frc -eq 3 ]]'
FAKE_CLOUD_INIT=1 run_forge "$(printf '%s' "$VALID" | sed 's/confiraspa-salon/raspberrypi/')"
check "corregir el hostname del manifiesto tras el rechazo: aplica" '[[ $frc -eq 0 && "$(state status)" == confirmado ]]'
reset_host
echo confiraspa-salon > "$FAKE_DIR/hostname"
FAKE_CLOUD_INIT=1 run_forge "$VALID"
check "cloud-init coherente: rc 0 sin tocar /etc/hosts" '[[ $frc -eq 0 ]] && ! compgen -G "$TMP/hosts.bak.*" >/dev/null'

reset_host
run_forge 'schema_version: 1
profile: SECRETO'
check "manifiesto inválido: rc 2, sin estado y sin filtrar valores" '[[ $frc -eq 2 && ! -e "$TMP/state" ]] && ! grep -q SECRETO "$TMP/forge.err"'

# =============================================================================
# 3. install.sh
# =============================================================================
irc=0
bash "$REPO_ROOT_REAL/install.sh" --manifest x.yaml --only samba >/dev/null 2>&1 || irc=$?
check "install.sh: --manifest y --only incompatibles" '[[ $irc -eq 1 ]]'

echo ""
if [[ "$fail" -eq 0 ]]; then
    echo "PASS: todos los asserts."
else
    echo "FAIL: hay asserts en rojo."
    exit 1
fi
