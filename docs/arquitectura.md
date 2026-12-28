# Arquitectura de Confitura

El propietario instala Raspberry Pi OS, ejecuta un comando por SSH y continúa en el navegador. El primer arranque debe permitir dejar el servidor vacío. Elegir un perfil propone una selección que el propietario revisa antes de aplicarla.

## Qué funciona hoy

| Ruta | Responsabilidad actual | Límite |
| --- | --- | --- |
| [web/](../web/index.html) | Horizonte en HTML y CSS, simulación en `demo.js` | Funciona desde un archivo local. Carece de acceso al equipo. |
| [Panel local](../web/panel.html) | Consulta real por HTTPS con `panel.js` y los estilos de Horizonte | No carga la simulación. |
| [Instalador](../deploy/install.sh) | Despliega la unidad de systemd y prepara el alta | Pendiente de validar en una Pi física. |
| [API](../src/confitura/server.py) | aiohttp sirve los archivos del panel y la API autenticada | Cuenta única en SQLite, sesiones en memoria. Consulta los trabajos al ejecutor. |
| [Ejecutor](../src/confitura/executor.py) | Proceso root separado que aplica los ajustes, montajes, formateos e instalaciones autorizados, guarda el historial y responde por un socket local | Solo modifica el bloque de Confitura en `fstab` y sus montajes. [Formatea](ejecutor.md#formatear) con una unidad aparte y solo discos sin contenido reconocible. |
| [src/confitura/](../src/confitura/system.py) | Lectura local de Linux y salida JSON por terminal | Solo consulta Linux, iproute2 y systemd. |
| [forge/](../forge/catalog.json) | [Catálogo](#catálogo-de-aplicaciones) y compilación del manifiesto v1 | F0 aplica nombre y zona horaria. Deja pendientes servicios, discos y copias. |
| [spike/](../spike/README.md) | Experimento de API, socket Unix y trabajos en SQLite | Los procesos de prueba comparten usuario. Queda fuera del despliegue. |
| [Confiraspa](confiraspa/README.md) | Aprovisionamiento existente por Bash | Conserva las rutas de `bootstrap.sh`, `install.sh`, `lib/`, `configs/` y `scripts/`. |

El flujo por SSH tiene prioridad sobre la preparación de tarjetas con cloud-init. Se conserva el [contrato de Forge](../DESIGN_FORGE.md) para el manifiesto. El [MVP](confiraspa/DESIGN_MVP.md) y el [backlog](confiraspa/BACKLOG.md) recogen las propuestas anteriores.

## Recorrido del producto

1. **Instalación mínima.** El instalador comprueba la plataforma y prepara los usuarios, las unidades de systemd y el panel. Muestra la dirección y un código temporal en la sesión SSH. Ejecutar el instalador otra vez debe conservar la cuenta y la configuración. El flujo completo de Confiraspa instala servicios y por eso queda fuera de este paso.
2. **Alta.** Horizonte y la API Python comparten origen HTTPS. El propietario presenta el código de un solo uso y crea la primera cuenta. La API funciona sin root. Las operaciones de escritura requieren sesión y protección CSRF. Solo el alta está disponible antes del emparejamiento.
3. **Consulta.** La API autenticada ofrece `GET /api/v1/system` mediante el mismo lector que la terminal. La vista real se carga sin `demo.js`. Si una lectura falla muestra «Sin datos». Si se pierde la conexión conserva la hora de la última respuesta y señala que está desactualizada.
4. **Plan.** La API entrega el catálogo de Forge y recibe una selección explícita. El servidor valida identificadores, calcula roles de almacenamiento y muestra requisitos pendientes. Se guarda la configuración deseada por separado de las credenciales y de las mediciones. La revisión debe reflejar exactamente las operaciones que se aplicarán.
5. **Aplicación.** Las acciones autorizadas pasan al ejecutor por un socket Unix con permisos restringidos. El ejecutor vuelve a validar cada operación, la traduce a una invocación fija y serializa los cambios. La web nunca proporciona rutas de scripts, comandos ni contenido de `.env`. Cada cambio tiene un trabajo persistente con resultado y diagnóstico sin secretos. Una operación interrumpida debe poder identificarse al reiniciar. El [diseño del ejecutor](ejecutor.md) desarrolla este paso.

## Primera interfaz de lectura

`python3 -m confitura` con `PYTHONPATH=src` devuelve una instantánea del equipo local. Los tamaños están en bytes. Cualquier campo superior puede valer `null` por separado.

| Campo | Procedencia |
| --- | --- |
| `hostname` | Nombre local del sistema |
| `uptime_seconds` | Segundos enteros del primer campo de `/proc/uptime` |
| `memory` | `total_bytes` y `available_bytes` de MemTotal y MemAvailable en `/proc/meminfo` |
| `root_disk` | `total_bytes` y `used_bytes` del sistema de archivos de la raíz |
| `model`, `revision` | Árbol de dispositivos de la Pi y revisión alternativa en `/proc/cpuinfo` |
| `os`, `kernel` | Nombre de la distribución y versión del kernel |
| `cpu_times` | Contadores acumulados de tiempo total e inactivo en `/proc/stat`, incluida la espera de E/S en el tiempo inactivo |
| `cpu_mhz`, `temperature_c` | Frecuencia de CPU 0 en MHz y sensor térmico de CPU en °C, si están disponibles |
| `swap` | `total_bytes` y `available_bytes` de `/proc/meminfo` |
| `zram` | `total_bytes` y `used_bytes` de los dispositivos ZRAM activos en `/proc/swaps` |
| `interfaces`, `sample_seconds` | `ip -j -s address show` y reloj monotónico del servidor. Cada interfaz incluye índice, nombre, enlace, direcciones y contadores de bytes recibidos y enviados |
| `services` | Estado de servicios y temporizadores consultados con `systemctl list-units --all --output=json` y los archivos de unidades instaladas |
| `alerts` | Alarma de baja tensión de hwmon y estado de limitación térmica de CPU en sysfs |

El navegador calcula el porcentaje de uso de CPU entre dos lecturas válidas. Reinicia la medición tras una desconexión o un cambio de sesión. El valor cero de swap indica que está inactiva. La capacidad de intercambio de ZRAM ya está incluida en el total de swap.

## El sol de Horizonte

Las franjas se leen de arriba abajo. La leyenda da el resultado por escrito. Las rayas indican una incidencia y una franja tenue indica datos incompletos. Un aviso conocido tiene prioridad sobre una lectura ausente.

| Franja | Qué comprueba |
| --- | --- |
| Sistema | Temperatura de CPU desde 80 °C, umbral de aviso del panel. Alarma de baja tensión del [controlador de la Pi](https://github.com/raspberrypi/linux/blob/rpi-6.12.y/drivers/hwmon/raspberrypi-hwmon.c) y limitación térmica activa de cpufreq cuando Linux publica esos sensores. Los kernels actuales de Raspberry Pi OS no publican la segunda en Pi 3, 4 ni 5: el panel la muestra como «No disponible» y el calor se vigila con la temperatura. La frecuencia instantánea por sí sola puede bajar en reposo. |
| Red | Al menos una interfaz distinta de loopback con enlace y dirección IPv4 o IPv6. Incluye interfaces virtuales. No comprueba Internet ni la accesibilidad desde otro equipo. |
| Servicios | Confitura, SSH, Samba, Plex, Transmission, Sonarr y Radarr si están instalados. Se comprueba la unidad de systemd. La respuesta de la aplicación queda fuera de esta prueba. |
| Mantenimiento | Temporizadores de APT para actualización de índices y paquetes. Si la copia diaria está activada, avisa cuando el último intento falla o cuando pasan más de 48 horas sin completar ninguna. |

La consulta de servicios solo lee. Una unidad inactiva se muestra como «Parado por ti» si figura en `/var/lib/confitura/stopped-services`, con un nombre de unidad completo por línea. Ese registro opcional expresa las paradas solicitadas y debe retirarse la entrada al reanudar el servicio. Mientras el ejecutor no gestione servicios, el administrador puede mantenerlo por SSH. Una parada sin registro se muestra como «Inactivo». Un fallo siempre prevalece. Si la consulta falla se muestra «Sin datos».

El tráfico medio requiere dos lecturas del mismo índice y nombre con enlace y contadores crecientes o iguales. Una desconexión, un reinicio de contadores o una nueva sesión reinician la medición. La pestaña conserva hasta 60 lecturas correctas en memoria, unos 15 minutos al ritmo normal. Actualizar manualmente también añade una fila. Recargar, salir o caducar la sesión vacía el historial.

El [panel de lectura](instalacion.md) implementa los tres primeros pasos. La API ofrece `GET /api/v1/auth/session` para identificar el estado del alta. Los POST de `setup`, `login` y `logout` bajo `/api/v1/auth/` requieren JSON, origen HTTPS coincidente y la cabecera `X-Confitura: 1`. No se habilita CORS. El servicio usa aiohttp del sistema para servir HTTP y gestionar peticiones sin un proceso adicional.

## Inventario de almacenamiento

«Consultar discos» solicita `GET /api/v1/storage` con sesión. La lectura se hace bajo demanda para evitar consultas innecesarias cada 15 segundos. El campo `disks` contiene una lista de discos, vacía si no se detecta ninguno. Si falla la consulta vale `null` y la pestaña conserva el resultado anterior con un aviso.

- `lsblk` de util-linux devuelve capacidades en bytes, volúmenes anidados, puntos de montaje y uso disponible. El panel prioriza WWN y recurre al número de serie o al CID de la tarjeta SD. Las particiones muestran PARTUUID y UUID cuando están disponibles.
- Un identificador duplicado o ausente se considera ambiguo. El navegador recuerda hasta 64 identificadores en la pestaña y señala las desconexiones al volver a consultar. Un cambio de nombre del dispositivo conserva la identidad. Una lectura ambigua impide confirmar nuevas desconexiones.
- Se protegen los discos que contengan la raíz, incluso detrás de otras capas, comparando el número de dispositivo y el montaje de `/`. También se protege el disco de arranque montado en `/boot` o `/boot/firmware`, que puede ser distinto. Si la raíz no se puede localizar, todos se muestran protegidos. El ejecutor repite la identificación antes de escribir.
- SMART usa las propiedades [ATA](https://storaged.org/doc/udisks2-api/latest/gdbus-org.freedesktop.UDisks2.Drive.Ata.html) y [NVMe](https://storaged.org/doc/udisks2-api/latest/gdbus-org.freedesktop.UDisks2.NVMe.Controller.html) de UDisks2 si ya está activo. «Datos disponibles» significa que existe una lectura previa. La salud del disco queda sin evaluar. La imagen Lite puede mostrar «Sin datos». El panel no inicia el servicio ni solicita pruebas físicas.

- Cada disco incluye modelo, número de serie y `format_problem`, el motivo por el que no se puede [formatear](ejecutor.md#formatear), o `null`.

## Vista previa de montajes

«Ver cambios» envía la selección a `POST /api/v1/storage/plan`, con sesión y las mismas protecciones que los demás POST. El cuerpo es `{"roles": {"library": {"uuid": "…", "disk": "…"}}}`. Las funciones son `library`, `downloads` y `backup`, con las rutas del [catálogo de Forge](../forge/catalog.json). La respuesta contiene `errors`, `mounts`, `changes` y `plan_id`. **No escribe, monta ni formatea.**

- La API vuelve a consultar los discos y exige que el UUID siga en el disco que se mostró al elegirlo.
- Solo se asignan volúmenes ext4 con UUID único, fuera de discos protegidos y sin montar fuera de Confitura. El campo `unavailable` del inventario indica el motivo del rechazo. Biblioteca y Descargas pueden [compartir volumen](ejecutor.md#un-disco-para-biblioteca-y-descargas). Copias necesita otro disco físico.
- Se rechazan los conflictos con líneas de `/etc/fstab` ajenas a Confitura y las rutas de destino que sean enlaces, tengan otro volumen montado o contengan archivos que quedarían ocultos.
- La selección representa el estado completo de un bloque propio delimitado por `# BEGIN CONFITURA MOUNTS` y `# END CONFITURA MOUNTS`. Una función sin asignar retira su línea. El bloque de Confiraspa se trata como ajeno.
- La respuesta solo incluye líneas de ese bloque, ya que el resto de `fstab` puede contener credenciales.
- Las líneas usan `nofail` para arrancar aunque falte el disco, y `nosuid,nodev`. Para que nada escriba en la SD si falta el disco, el ejecutor deja inmutables las carpetas de destino.
- `GET /api/v1/storage` incluye en `assigned` la asignación guardada. El panel la muestra elegida, también si falta el disco, para no retirarla por descuido.

«Aplicar cambios» envía la misma selección con su `plan_id` y un `request_id` a `POST /api/v1/storage/apply`. El ejecutor recalcula el plan, sustituye `fstab`, monta, verifica y deshace el cambio si algo falla. [Pasos y recuperación](ejecutor.md#aplicar-los-montajes).

## Catálogo de aplicaciones

El panel, la terminal y el compilador de Forge leen el mismo [catálogo](../forge/catalog.json). El instalador lo copia junto a la API. Cada aplicación declara funciones de disco, credenciales, requisitos, origen, puerto, cómo se detecta y las rutas que se conservan al desinstalarla.

- `GET /api/v1/catalog` devuelve categorías, perfiles y aplicaciones, con las que ya están instaladas.
- `POST /api/v1/catalog/plan` recibe `{"apps": ["sonarr"], "backup": false}`. Devuelve la selección efectiva, los discos necesarios y su estado, las credenciales que faltarían y las aplicaciones instaladas que quedan fuera de la selección, que se conservan. Un identificador desconocido responde 400. **No instala nada ni guarda la selección**, de lo que se ocupa el [asistente](#asistente-de-primer-arranque). Cada aplicación lleva `status`: `absent`, `managed` si la instaló Confitura o `foreign` si se instaló por otro medio.
- `POST /api/v1/apps/plan` y `POST /api/v1/apps/install` revisan e instalan una aplicación. `POST /api/v1/apps/manage` la inicia, detiene, actualiza o desinstala. Por ahora solo Samba. [Diseño y límites](ejecutor.md#instalar-samba).

Todas requieren sesión. El catálogo nombra las credenciales, sin pedirlas ni devolver sus valores. Solo `apps/install` recibe una contraseña, que no se guarda en Confitura.

- **Selección vacía.** Es válida y sigue vacía, también al compilar. Es el perfil «Solo Confitura».
- **Dependencias.** Sonarr, Radarr y Lidarr necesitan Transmission. Bazarr necesita Sonarr o Radarr. El panel añade lo que falta e indica quién lo necesita. El compilador no añade nada y rechaza el manifiesto incompleto.
- **Copias.** La copia local es una opción aparte, no una aplicación. rclone queda fuera del catálogo hasta que haya destinos en la nube.
- **`arr_suite`.** Los manifiestos lo siguen admitiendo como alias de Prowlarr, Radarr y Lidarr. Readarr y Whisparr no se ofrecen.

## Copias

`GET /api/v1/backup` devuelve la programación, el destino, el espacio libre, el último resultado y las copias guardadas. `POST /api/v1/backup/configure`, `run` y `check` crean un trabajo. Todas requieren sesión. `GET /api/v1/system` añade `backup`, un resumen que no toca los discos, o `null` si el ejecutor no responde. [Cómo se copia y se comprueba](ejecutor.md#copias-locales).

## Asistente de primer arranque

El asistente muestra de una en una las secciones del panel: ajustes, discos, aplicaciones y revisión. **No tiene operaciones propias.** Cada paso usa la misma vista previa, confirmación y recuperación que fuera de él, y se puede pasar de largo.

- `GET /api/v1/wizard` devuelve `{"step", "apps", "backup", "done"}`. `POST` sustituye ese estado. Lo guarda el panel en `admin.sqlite`, sin pasar por el ejecutor.
- **Cuándo se abre.** El avance se crea con la cuenta y el asistente se abre al entrar hasta que se termina o se salta. Una instalación anterior no tiene avance y no lo abre. Restablecer el acceso conserva el avance.
- **Reanudar.** Se guarda al entrar en cada paso. Cada paso tiene su dirección, como `#asistente/discos`, para poder recargar y usar «Atrás». Un trabajo en marcha se sigue al volver a los discos, las aplicaciones o la revisión.
- **Selección.** Es una intención: guardarla no instala nada. Fuera del asistente aparece marcada al consultar las aplicaciones.
- `GET /api/v1/settings` devuelve nombre, zona y zonas disponibles. `POST` pide el cambio al [ejecutor](ejecutor.md#ajustes-del-equipo).

## Versión de Confitura

- `GET /api/v1/update` devuelve la versión instalada, si puede actualizarse, la última encontrada y cuándo se consultó.
- `POST /api/v1/update/check` busca versiones y `POST /api/v1/update/install` instala la que se indique. Los dos crean un [trabajo del ejecutor](ejecutor.md#actualizar-confitura).
- Al instalar, el panel se reinicia y las sesiones se pierden. Horizonte recarga la página, porque la versión nueva puede traer otra, y muestra el resultado al volver a entrar.

## Trabajos

`GET /api/v1/jobs` devuelve los 50 últimos trabajos y `GET /api/v1/jobs/{id}` uno de ellos, con sesión. Responden 503 si el ejecutor no está disponible, sin afectar al resto del panel. Horizonte sigue el cambio en marcha y muestra el resultado del último.

## Condiciones para conectar las piezas

- **Instalación.** El catálogo ofrece Prowlarr, Radarr y Lidarr por separado, pero `arr_suite.sh` los instala juntos, además de Readarr y Whisparr. No se puede usar tal cual para instalar la selección.
- **Permisos.** Probar API, ejecutor y usuario ajeno con identidades distintas. Verificar el rechazo de operaciones desconocidas y el tratamiento de trabajos interrumpidos antes de autorizar cambios reales.
- **Primera instalación.** En una Pi de prueba, verificar instalación y repetición, emparejamiento, diagnóstico y selección vacía. Después probar el ciclo de un único servicio, incluida la retirada conservando datos. La preparación destructiva de discos requiere una revisión propia con identificación del dispositivo y confirmación explícita.
