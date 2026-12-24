# Confiraspa Forge

**Estado.** F0 implementada. F1 a F4 son propuestas previas a la [arquitectura de Confitura](docs/arquitectura.md). El contrato amplía el modelo de configuración de [DESIGN_MVP.md §4](docs/confiraspa/DESIGN_MVP.md#4-modelo-de-configuración-esquema-tipado) para la instalación inicial. Las funciones de producto siguen los hitos de [BACKLOG.md](docs/confiraspa/BACKLOG.md).

## Flujo de instalación

1. El usuario elige un perfil («Solo Confitura», «NAS familiar», «Multimedia», «Descargas» o «Todo»), revisa las aplicaciones, los roles de disco y los ajustes propuestos, y descarga `confiraspa.yaml`. El asistente puede reutilizar la maqueta V3 como página estática y generar el archivo íntegramente en el navegador.
2. En el PC, Raspberry Pi Imager graba una imagen oficial compatible. Forge recibe la partición de arranque ya montada y prepara el primer arranque con el manifiesto y la referencia fija a una release.
3. En la Pi, cloud-init pone en marcha un servicio supervisado por systemd. El servicio descarga y verifica la release, ejecuta `install.sh --manifest` y muestra el estado del arranque en la LAN.
4. El propietario se empareja en la web, crea la cuenta de administración, confirma los discos y aporta las credenciales de los servicios. La web y la CLI solicitan las mismas operaciones al executor.

El manifiesto es la fuente de verdad de la **configuración deseada**. Una vez importado, la copia normalizada que conserva la Pi se actualiza mediante operaciones tipadas. La copia de la SD sirve como entrada inicial y nunca se reaplica automáticamente a una instalación activa. `.env` y `configs/static/*.json` son proyecciones para el núcleo Bash. Las vinculaciones físicas de discos, el estado observado y las credenciales viven en la Pi y se gestionan mediante operaciones específicas.

## Contrato del manifiesto v1

Ejemplo para una instalación que usará una biblioteca multimedia y una copia local:

```yaml
schema_version: 1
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
```

| Campo | Validación y significado en F0 |
|---|---|
| `schema_version` | Entero obligatorio. F0 admite únicamente el valor `1`. |
| `profile` | ID obligatorio de un catálogo incluido en la release: `nas_familiar`, `multimedia`, `descargas` o `todo`. El catálogo entrega los valores omitidos. |
| `system` | `hostname` es una etiqueta DNS ASCII de 1–63 caracteres, en minúsculas, con guiones solo en el interior. `timezone` es un identificador de la base IANA instalada. v1 no incluye `ssh_port`: con un único valor operativo (`22`) no aporta nada, y `schema_version` permite añadirlo cuando tenga semántica propia. Una clave `ssh_port` se rechaza como desconocida. |
| `storage.roles` | Lista sin duplicados de `library`, `downloads` y `backup`. Las rutas se derivan de una tabla fija: `/media/Biblioteca`, `/media/Descargas` y `/media/Backup`. |
| `apps.enabled` | Lista sin duplicados de IDs exactos del catálogo. Cada entrada declara sus requisitos de disco, credenciales y otras apps. Si falta una app requerida se rechaza. `arr_suite` es un alias de `prowlarr`, `radarr` y `lidarr`, y se guarda expandido. Una selección explícita sustituye la lista del perfil. `[]` deja la lista vacía. |
| `backup` | Opcional. Admite una expresión cron de cinco campos numéricos con listas, rangos, pasos y asteriscos dentro de los rangos de cron, retención entera de 1 a 365 y un único destino `{type: local, role: backup}`. Un destino exige que exista ese rol. La ausencia de `backup` deshabilita la programación, salvo que el perfil la declare. `backup: {destinations: []}` la deshabilita expresamente. |

Los perfiles se resuelven desde la release, con precedencia **campo explícito → perfil → valor común**. Las listas se sustituyen completas. El documento normalizado materializa los valores resultantes y conserva el ID del perfil para la interfaz. Una actualización del catálogo no cambia por sí sola una configuración ya instalada. El instalador comprueba que todos los roles requeridos por los servicios seleccionados estén declarados, aunque sigan pendientes de vincular.

El parser acepta un solo documento YAML con objetos, listas, cadenas, enteros y booleanos. Rechaza claves duplicadas o desconocidas, tipos implícitos ajenos al esquema, etiquetas, anclas, alias y claves de fusión. Límites propuestos: 64 KiB de entrada y 16 niveles de anidación. Los campos con semántica todavía pendiente se rechazan con un error que identifica el campo y el motivo. Los errores omiten los valores de entrada y solo nombran campos del esquema.

Estas restricciones **no** las da `yaml.safe_load` por defecto. Comprobado con PyYAML: acepta claves duplicadas (gana la última en silencio), anclas y alias, y convierte `no`, `on`, `off` o `yes` en booleanos (YAML 1.1). El compilador usa un loader propio derivado de `SafeLoader` que:

- rechaza claves duplicadas al construir cada mapeo;
- rechaza nodos con ancla, alias, etiqueta explícita y la clave de fusión `<<`;
- solo resuelve como booleano `true`/`false`, y como entero los literales decimales sin signo `+`, ceros a la izquierda ni separadores. Cualquier otro escalar sin comillas es cadena, y después el esquema valida tipo y formato;
- comprueba el tamaño antes de parsear y la profundidad durante la construcción.

Cada regla tiene su prueba negativa en F0. Consideramos JSON como formato v1, porque `jq` ya está en el núcleo y evitaría el parser. Se mantiene YAML porque el manifiesto también se edita a mano y se revisa en la pantalla de resumen. Como JSON es YAML válido, el asistente puede emitir JSON sin cambiar el contrato.

En el MVP, `system.user/password`, `storage.devices/mounts` y `apps.config` forman parte del modelo operativo. Forge importa un subconjunto deliberado: sin identidad de administrador, UUID o ruta de dispositivo, opciones de montaje, configuración arbitraria de apps, URL de descarga ni secretos. La web completa los campos operativos tras el alta. El destino rclone se añade cuando su configuración tipada y sus credenciales se puedan gestionar en la Pi.

## F0 · Compilar, validar y aplicar la base

### Entrada y selección de efectos

- `install.sh --manifest archivo` funciona sobre una instalación nueva preparada con las dependencias base. Valida y compila antes de cargar `.env` o ejecutar cambios. Aplica hostname y zona horaria mediante `execute_cmd` con valores validados y comprueba el resultado. El hostname cubre `hostnamectl` y la entrada `127.0.1.1` de `/etc/hosts`. La zona horaria se valida contra `/usr/share/zoneinfo` antes de `timedatectl`. Si el host está gestionado por cloud-init, F0 no compite con él: comprueba que el hostname de cloud-init coincide con el del manifiesto y, si no coincide, falla como precondición incumplida en lugar de sobrescribirlo (ver F1). La verificación se repite tras el siguiente arranque, porque los módulos `set_hostname`/`update_hostname` de cloud-init pueden revertir un cambio hecho por fuera. Publica el plan de servicios, almacenamiento y backups pendientes para que el alta pueda continuarlo.
- `install.sh --manifest archivo --dry-run` pasa por el mismo parser y compilador y muestra el plan, sus dependencias pendientes y los destinos que generaría. Puede usar un directorio temporal privado. Sale sin escribir configuración activa, cambiar el host, descargar paquetes ni ejecutar etapas.
- `--manifest` y `--only` son incompatibles. `--only` sigue siendo el mecanismo interno para que el executor invoque una ruta fija de la tabla de operaciones tras validar sus prerrequisitos. Las invocaciones existentes sin manifiesto conservan su semántica. En un equipo gestionado por el manifiesto, la invocación legacy completa debe abortar antes de ejecutar etapas para evitar que se salte el plan.
- En F0, el plan automático se limita a la base. El pipeline actual ejecuta todas las entradas de `STAGES` por defecto. Incluye actualización de paquetes, usuarios, montajes, firewall y cron. Cada etapa adicional deberá incorporarse explícitamente al modo manifiesto después de comprobar sus requisitos y efectos. En particular, el firewall actual configura puertos de varios servicios y el crontab incluye tareas con efectos propios.

Se propone un compilador pequeño en Python con un parser YAML seguro (PyYAML del sistema con las restricciones anteriores). Bash y `jq` sirven para consumir las salidas existentes y un parser de YAML evita tratar el archivo como shell o mantener una gramática propia. **Justificación de la dependencia** (principio 6 de [CLAUDE.md](CLAUDE.md)): hoy el núcleo solo depende de Bash, `jq`, `curl` y coreutils. `python3` y `python3-yaml` se añaden porque escribir a mano un parser YAML restringido en Bash es más arriesgado que adaptar uno maduro. Coste esperado en la imagen de F1: ninguno, porque cloud-init está escrito en Python y depende de `python3-yaml`. Hay que confirmarlo en la imagen fijada (`dpkg -s python3-yaml`) antes de cerrar F0. Fuera de Forge, `install.sh --manifest` comprueba ambas dependencias con `require_system_commands` y un import de prueba, y aborta con un diagnóstico claro si faltan. No las instala por su cuenta. El modo legacy no las necesita. F1 preparará las mismas dependencias en la Pi sin recurrir al flujo interactivo de `bootstrap.sh`, que hoy crea `.env` desde la plantilla y pide editarlo.

### Proyección al núcleo Bash

| Entrada | Salida o efecto |
|---|---|
| `system` | `HOSTNAME` y `TIMEZONE` en `.env`, y `SSH_PORT=22` como valor fijo de la release (lo consume `firewall.sh`), más aplicación y verificación de hostname y zona horaria en el host. La cuenta web se crea durante el emparejamiento. |
| `storage.roles` | `PATH_LIBRARY`, `PATH_DOWNLOADS` y `PATH_BACKUP` para roles declarados, más sus directorios derivados según el catálogo. En F0, `mounts.json` contiene `{"puntos_de_montaje":[]}`. Una operación posterior genera entradas con `label`, `uuid`, `ruta`, `fstype` y `opciones` a partir de una vinculación verificada. |
| `apps.enabled` | Plan persistente de apps deseadas y sus dependencias. Se activa cada app cuando el executor verifica los requisitos y el propietario revisa el plan. |
| `backup` | Plan pendiente. Un proyecto nuevo empieza con listas `jobs` vacías en `backup_rsync.json` y `cloud_backups.json`, y `policies` vacía en `retention.json`. El executor generará jobs desde plantillas de código y registrará el horario en el bloque gestionado cuando el volumen de destino esté montado y verificado. |

El compilador usa una lista fija de variables y serializa asignaciones Bash literales. Construye los JSON con un serializador. Las rutas, los nombres de archivo y los comandos salen de tablas internas. Las variables heredadas que puedan alterar la ejecución se filtran antes de arrancar los scripts. Caso especial: `HOSTNAME` coincide con una variable que Bash define automáticamente, así que `validate_var HOSTNAME` siempre pasa aunque falte en `.env`, y `amule.sh` la consume en su plantilla. El compilador siempre la escribe en `.env`, y el filtro no puede eliminarla. Una verificación de F0 compara el valor cargado con el del manifiesto. Las credenciales y los ejemplos locales de `.env.example` y `configs/static/` quedan fuera de la generación.

### Publicación y recuperación

F0 solo cambia dos ajustes que convergen por sí mismos: aplicarlos dos veces deja el mismo estado. Por eso la recuperación de F0 es **«volver a ejecutar converge»**, sin registro de intención ni generaciones:

1. Bajo el lock del instalador, leer una sola copia del manifiesto, validarla y preparar todas las salidas en un directorio privado. Calcular la huella del plan (manifiesto normalizado + release).
2. Usar una raíz de instalación dedicada y controlada por root. Si ya hay configuración legacy o una instalación inicializada con otro manifiesto (otra huella), abortar con un diagnóstico. La importación de una instalación existente requiere su propio diseño. Verificar límites de ruta y permisos de archivos y directorios antes de abrir o publicar nada.
3. Guardar originales con `create_backup`, publicar cada archivo mediante temporal y renombrado atómico, y proteger `.env` con modo `0600`.
4. Aplicar hostname y zona horaria, verificarlos y escribir al final, también de forma atómica, un marcador de estado con la huella y `confirmado`. Si la ejecución se corta antes del marcador, la siguiente ejecución con el mismo manifiesto vuelve a publicar y aplicar el mismo plan, y converge. Si encuentra un marcador confirmado con la misma huella y los ajustes verificados, termina sin reescribir nada. Un fallo de verificación deja el marcador en `requiere_intervencion` con la fase fallida.

**Aplazado conscientemente.** Hay dos mecanismos que F0 no necesita porque aún no hay etapas, cron ni lectores concurrentes:

- **Registro de intención con restauración de ajustes previos.** Se introduce con la primera etapa del modo manifiesto cuyo efecto no converja solo o sea costoso de repetir (`fstab`, crontab, configuración de servicios), y deberá cumplir la regla de rollback de [CLAUDE.md](CLAUDE.md).
- **Lectores bajo el mismo lock.** Unos 20 scripts cargan `.env` por su cuenta, entre ellos `backup_rsync.sh` y `backup_cloud.sh`, que se lanzan desde cron. Hacer que esperen al lock del instalador implica cambiar `lib/` y todos esos scripts, y además podría bloquear un backup programado. Se diseñará cuando el modo manifiesto incorpore cron. Será un cambio arquitectónico con su propia propuesta, que deberá considerar un lock de lectura compartido (`flock -s`) en lugar del exclusivo.

Los cambios de sistema pasan por `execute_cmd`, con `validate_var` antes de usar variables de entorno en operaciones sensibles. Los diagnósticos usan `lib/utils.sh`. El código de salida distingue entrada inválida, precondición incumplida y fallo de aplicación. El estado persistente identifica la fase fallida y si el reintento es seguro.

### Implementación de F0

- `forge/compile_manifest.py`: el loader restringido, la validación v1 y la resolución de perfiles, sin efectos en el host. Escribe en un directorio privado `normalized.json`, `fingerprint` (sha256 del documento normalizado canónico), `env`, `plan.json` y `projections/`.
- `forge/catalog.json`: perfiles, apps con sus requisitos, roles con rutas fijas y directorios derivados. Lo comparte el [panel de Confitura](docs/arquitectura.md#catálogo-de-aplicaciones). La versión 2 separa `arr_suite`, así que cambia la huella de los manifiestos que lo usan y de los perfiles `descargas` y `todo`.
- `lib/forge.sh`: compila una copia del manifiesto, comprueba si se puede aplicar, publica de forma atómica, aplica y verifica hostname y zona horaria, y escribe el marcador en `/var/lib/confiraspa/forge/state.json`.
- `install.sh --manifest`: no carga `.env`, aplica la base y termina sin ejecutar etapas. En un equipo con marcador, el pipeline completo sin `--only` aborta.
- `tests/test_forge_manifest.sh`: cubre el compilador y el flujo completo sobre un árbol temporal, con `hostnamectl`/`timedatectl` falsos.

Todas las precondiciones se comprueban antes de publicar, y también en `--dry-run`: un rechazo no deja `.env` ni estado. Un `.env` sin marcador solo cuenta como instalación previa si difiere de `.env.example` (la copia que deja `bootstrap.sh`) y del que Forge iba a publicar.

**Desviación consciente:** en F0, las proyecciones JSON (`mounts.json`, `backup_rsync.json`, `cloud_backups.json`, `retention.json`) se publican en el estado de Forge (`/var/lib/confiraspa/forge/projections/`) y **no** sustituyen `configs/static/`, que son ficheros versionados en el repositorio. Pasarán a `configs/static/` cuando cada etapa entre en el modo manifiesto con una forma explícita de indicar a los scripts su directorio de configuración. Ninguna etapa los consume en F0.

### Aceptación de F0

- Un manifiesto válido nuevo genera la configuración prevista, aplica y verifica los ajustes base, y deja los servicios con requisitos pendientes sin arrancar. Se puede ejecutar con stdin cerrado.
- Un manifiesto con un tipo incorrecto, una clave duplicada o desconocida, una cadena que no cumple su formato o un rol requerido ausente se rechaza antes de modificar el host. Ninguna entrada puede introducir una asignación o comando Bash.
- El modo dry-run produce el mismo plan y deja intactos la configuración activa, los montajes, `fstab`, cron y los servicios. Regresiones cubiertas para los usos actuales de `--only` y del modo legacy en su instalación habitual.
- Dos ejecuciones concurrentes excluyen al segundo escritor. Un corte inyectado entre sustituciones de archivos, o entre los ajustes base y el marcador, se resuelve volviendo a ejecutar el mismo manifiesto, que converge al mismo estado verificado. Una segunda ejecución sobre un estado confirmado no reescribe nada. Un manifiesto distinto sobre una configuración existente se rechaza antes de modificar el host.
- El loader rechaza, cada uno con su prueba: clave duplicada, ancla/alias, etiqueta explícita, `<<`, entrada por encima de 64 KiB y anidación por encima de 16 niveles. `no`/`on` sin comillas se leen como cadena, nunca como booleano: `hostname: no` es el hostname `"no"`.
- En un host con cloud-init, el hostname sigue siendo el del manifiesto tras reiniciar.

## F1 · Forge en una Pi real

La base candidata es **Raspberry Pi OS Lite de 64 bits, Trixie**, en una imagen oficial concreta con cloud-init. Raspberry Pi documenta `user-data`, `meta-data` y `network-config` en la partición FAT a partir de la imagen del 24 de noviembre de 2025 y describe la transición desde `firstrun.sh`. F1 fija la imagen por fecha y SHA256 y valida sus archivos de arranque. Bookworm queda fuera de Forge. La compatibilidad del instalador legacy y la compatibilidad de Confiraspa sobre Trixie se verifican por separado. [Raspberry Pi, Cloud-init on Raspberry Pi OS](https://www.raspberrypi.com/news/cloud-init-on-raspberry-pi-os/)

Forge actúa sobre el volumen `bootfs` elegido por el usuario. Escribe `user-data` y `confiraspa.yaml`, conserva `meta-data` y usa Ethernet con DHCP. El hostname del manifiesto se escribe también como `hostname:` en `user-data` (con `manage_etc_hosts` coherente), de modo que cloud-init sea la única fuente del hostname en el primer arranque y en los siguientes, y F0 solo lo verifique. Si el usuario personaliza el hostname con Raspberry Pi Imager, Forge detecta la discrepancia con el manifiesto y pide resolverla antes de escribir. Puede preservar configuración de arranque compatible y debe avisar si encuentra una personalización que entraría en conflicto. La SD carece de contraseñas de Wi-Fi, hashes de contraseñas, credenciales de servicios, claves privadas y tokens de emparejamiento.

El propio paquete de Forge lleva la URL de release, el tag y el SHA256 esperado, procedentes de una publicación de confianza e independientes del manifiesto. El arranque incorpora una copia de confianza del helper `download_secure` con sus dependencias mínimas, porque la release todavía no está disponible. Su envoltorio exige un SHA256 válido y prohíbe aplicar un artefacto con hash ausente o incorrecto. La descarga se verifica antes de extraerla en un directorio privado. Los archivos extraídos se validan para impedir que escriban fuera de ese directorio. La SD forma parte de la cadena de confianza antes del primer arranque porque contiene configuración que cloud-init puede ejecutar.

La unidad de estado arranca en cuanto la Pi tenga red local, antes de depender de una descarga externa. Sirve un estado de solo lectura y sin diagnóstico sensible: preparando, descargando, aplicando, requiere alta o requiere intervención. El estado se conserva entre reinicios. La unidad de aprovisionamiento puede reintentar fallos transitorios de red con un límite y reanudar el plan persistido después de un corte. Un error de validación o integridad espera intervención. El manual indica cómo localizar la Pi por nombre local o IP y cómo diagnosticar la falta de red desde consola.

F1 se acepta en hardware con una SD nueva, un arranque con Internet interrumpido, una comprobación de hash fallida y un corte durante la aplicación. La prueba incluye un disco USB con datos y comprueba que queda intacto, que la página sigue disponible ante el fallo de descarga y que el equipo converge al reiniciar. Hasta F3, el resultado es una Pi preparada para el alta, con diagnóstico local disponible.

## F2 · CLI, executor y actualización

| CLI | Operación compartida con la web |
|---|---|
| `confiraspa app install plex` | `app.install` con `app_id` del catálogo |
| `confiraspa doctor` | `system.doctor`, diagnóstico redactado para la vista Salud |
| `confiraspa snapshot` | `system.snapshot`, copia gestionada de configuración |
| `confiraspa update` | `system.update`, flujo único de actualización de Confiraspa |

CLI y API usan el mismo socket Unix, esquemas, allowlist, jobs y exclusión mutua. La CLI requiere autorización local. La API incorpora autenticación y CSRF en F3. Antes de ofrecer operaciones reales, se prueba el acceso con tres identidades (executor, web y usuario ajeno) y se sustituye el stub de `app.install` del [spike](spike/README.md) por una etapa verificada en un entorno recuperable. Los verbos de prueba se quedan en el spike.

La actualización verifica la release de destino y su compatibilidad, toma un snapshot de configuración con permisos de root, prepara las migraciones ordenadas y verifica la salud antes de confirmar la versión. Los números de migración se publican junto al código y quedan registrados con su huella. Cada migración es idempotente y se marca como aplicada después de verificar su efecto. Si se corta entre el efecto y la marca, el reintento verifica o completa el efecto sin duplicarlo. El registro, la configuración y la versión se recuperan como un conjunto. Ante un fallo, se restaura la configuración y la versión de Confiraspa anterior cuando la operación lo permite, con un estado explícito si hace falta recuperación manual. El snapshot cubre configuración, incluidas sus credenciales bajo acceso restringido. No restaura datos de usuario ni deshace cambios del sistema operativo. Las actualizaciones de seguridad del SO tienen su propio mecanismo y se documentan aparte.

## F3 · Alta web y discos

La web sin root sirve el asistente por HTTPS. La Pi genera el certificado y un secreto de emparejamiento de un solo uso, con caducidad y límite de intentos. El propietario recibe el secreto y la huella del certificado fuera de banda, inicialmente por consola local. Para declarar cumplido el alta sin pantalla ni terminal, F3 debe validar un canal fuera de banda que entregue ambos al propietario sin escribirlos en la SD ni exponerlos por la LAN. Los secretos de Samba, rclone y demás servicios se suministran por campos de solo escritura y se guardan en la Pi. Se omiten de logs, jobs y respuestas.

El manifiesto reserva roles. El propietario asigna cada rol a un dispositivo detectado y elige conservar un volumen existente o preparar uno nuevo. El preview de una preparación muestra la identidad física, capacidad y datos que se perderían. Un disco sin formato todavía puede carecer de UUID de sistema de archivos. En ese caso se usa una identidad del dispositivo obtenida en la Pi, como un identificador persistente con número de serie y topología comprobada. Si la identidad es ambigua, se rechaza el formateo. El `confirm_token` de un solo uso vincula identidad, estado observado, acción y sesión, con caducidad. Bajo lock, el executor revalida el dispositivo y excluye el disco de arranque, discos montados o en uso y cualquier dispositivo sustituido. El UUID del nuevo sistema de archivos se obtiene después del formateo, antes de confirmar la vinculación al rol y generar el montaje. Si falta un montaje requerido, sus servicios y copias quedan pendientes para evitar que escriban en el directorio subyacente de la SD.

## F4 · Identidad y distribución

Temas Mocha y Latte en la web, MOTD y banner SSH con identidad de Confiraspa, y manual de instalación, recuperación, actualizaciones y prueba de restauración. F1 incluye las instrucciones mínimas para instalar y recuperarse. La imagen completa con `pi-gen` (P2.3) reutilizará el manifiesto y el mismo flujo de aprovisionamiento cuando la ruta con imagen oficial esté verificada.
