# Diseño del ejecutor

Diseño para [#36](https://github.com/juanajok/confiraspa-v2/issues/36) y para la segunda parte de [#34](https://github.com/juanajok/confiraspa-v2/issues/34). **Las cuatro entregas están implementadas**: el ejecutor, la aplicación de montajes, el volumen compartido y el formateo. Después se añadió la [instalación de Samba](#instalar-samba), primera parte de [#37](https://github.com/juanajok/confiraspa-v2/issues/37), su [gestión](#gestionar-samba) y los [ajustes del equipo](#ajustes-del-equipo). Amplía el paso «Aplicación» de la [arquitectura](arquitectura.md) y sustituye al [spike](../spike/README.md) como referencia.

## Decisiones tomadas

| Decisión | Elegido | Alternativa descartada |
| --- | --- | --- |
| Un solo disco para varias funciones | Biblioteca y Descargas pueden compartir volumen. Copias necesita otro disco físico. | Permitir también Copias, con un aviso. Una avería se llevaría los originales y las copias. |
| Formatear desde el navegador | Fuera del alcance inicial. Después, solo discos sin contenido reconocible, con confirmación reforzada y aviso de pérdida irreversible. Los demás, por SSH. | Cualquier disco no protegido, con confirmación reforzada. Más cómodo, pero un fallo de seguridad del panel permitiría borrar discos con datos. |
| Trabajo nuevo mientras hay otro en marcha | Rechazarlo. | Una cola. El segundo cambio se aplicaría sobre un estado que el propietario no ha revisado. |

## Alcance

Hay seis operaciones que modifican el equipo. La primera es aplicar los montajes que muestra la [vista previa](arquitectura.md#vista-previa-de-montajes), también con un volumen compartido. El [formateo](#formatear) es la segunda e [instalar Samba](#instalar-samba), la tercera. La cuarta es [gestionar lo instalado](#gestionar-samba) , la quinta, [cambiar los ajustes del equipo](#ajustes-del-equipo) y la sexta, [actualizar Confitura](#actualizar-confitura).

Quedan fuera la ejecución de scripts de Confiraspa, los comandos libres y la edición de `.env`.

## Procesos e identidades

```text
Navegador ──HTTPS──> confitura.service            usuario confitura-panel, sin root
                          │
                          │  /run/confitura-executor.sock   root:confitura-panel 0660
                          ▼
sudo confitura ────> confitura-executor.service   root, sin red
                          │
                          ▼
                     systemd monta y desmonta
```

- `confitura-executor.socket` crea el socket con sus permisos. El ejecutor comprueba además la identidad del proceso que se conecta (`SO_PEERCRED`) y solo acepta a root y a `confitura-panel`.
- El ejecutor usa solo la biblioteca estándar de Python. Así, un fallo en aiohttp no afecta al proceso con privilegios.
- Arranca con el equipo, aunque nadie abra el panel, para revisar los trabajos interrumpidos.
- Si el ejecutor no responde, el panel sigue funcionando en modo de lectura.

### Aislamiento

| Ajuste | Motivo |
| --- | --- |
| `ProtectSystem=strict` con escritura en `/etc`, `/media`, `/srv`, `/run/lock` y su estado | `fstab` se sustituye con un cambio de nombre, que exige escribir en `/etc`. Los bloqueos compartidos están en `/run/lock`. |
| Sin `CAP_SYS_ADMIN` | El ejecutor no monta. Pide a systemd que inicie `media-Biblioteca.mount`. Un montaje hecho dentro del aislamiento no se vería en el resto del equipo. |
| `CAP_LINUX_IMMUTABLE` y `CAP_DAC_READ_SEARCH` | Proteger las carpetas de destino y comprobar si están vacías. |
| `RestrictAddressFamilies=AF_UNIX` y `PrivateNetwork=yes` | No necesita red. |
| `PrivateDevices=yes` | Los montajes no requieren abrir discos. El formateo va en una [unidad separada](#pasos) con acceso a dispositivos. |

Este aislamiento limita los errores, pero **no contiene a un atacante que controle el ejecutor**: quien escribe en `/etc` como root puede hacerse con el equipo. La protección real es una lista de operaciones corta y bien validada.

### Si el panel queda comprometido

El ejecutor no puede distinguir una petición del propietario de otra fabricada por un panel comprometido. Podría reasignar volúmenes ext4 no protegidos o retirar montajes de Confitura. No podría elegir rutas, opciones de montaje ni comandos. Tampoco formatear un disco con contenido reconocible: eso se reserva para SSH.

También podría instalar Samba o cambiar su contraseña y, con ella, leer y modificar Biblioteca desde la red. Podría también detenerlo, actualizarlo o desinstalarlo. No podría elegir otro paquete, otra carpeta ni otra configuración, ni borrar sus datos.

También podría actualizar Confitura, pero solo a una versión firmada y más nueva que la instalada.

También podría desactivar la copia diaria, reducir las copias que se conservan y pedir otras. Con la contraseña de Samba cambiada podría dañar la Biblioteca y copiarla ya dañada. Por eso el ejecutor conserva siempre la primera copia de cada uno de los últimos siete días. **Pasado ese plazo sin que nadie lo note, no quedaría ninguna copia buena.**

[Resultado de la auditoría de privilegios](auditoria.md).

## Protocolo

Cada conexión lleva una petición y una respuesta, en una línea JSON de hasta 16 KiB y con 5 segundos para enviarla. La petición tiene `op` y `args`, y las que crean un trabajo añaden `request_id`. Una clave desconocida, ausente o de otro tipo se rechaza.

| Operación | Argumentos | Efecto |
| --- | --- | --- |
| `storage.apply` | `roles`, `plan_id` | Crea un trabajo y devuelve su identificador |
| `storage.format` | `disk`, `issued`, `format_id`, `confirm` | Crea un trabajo que [formatea un disco](#formatear) |
| `app.install` | `app`, `plan_id`, `password` | Crea un trabajo que [instala Samba](#instalar-samba) o cambia su contraseña |
| `app.manage` | `app`, `action` | Inicia, detiene, actualiza o desinstala (`start`, `stop`, `update`, `remove`) |
| `backup.configure` | `enabled`, `keep` | Crea un trabajo que activa o desactiva la [copia diaria](#copias-locales) |
| `backup.run` | Ninguno | Crea un trabajo que copia y comprueba |
| `backup.check` | `copy` | Crea un trabajo que comprueba una copia |
| `backup.status` | Ninguno | Programación y último resultado, sin tocar los discos |
| `backup.list` | Ninguno | Lo anterior y las copias guardadas |
| `job.get` | `id` | Estado de un trabajo |
| `job.list` | Ninguno | Los 50 últimos |

- **`plan_id`** es el SHA-256 de la selección, los montajes y las líneas que vio el propietario. El ejecutor vuelve a leer los discos y a calcular el plan con el mismo código. Si el resultado difiere, el trabajo termina con `plan_changed` sin aplicar nada y hay que revisarlo de nuevo.
- **`request_id`** lo genera el navegador. Si se pierde la conexión y se repite la petición, devuelve el trabajo ya creado. El mismo identificador con otra operación u otro resumen se rechaza.

### API y terminal

| Ruta | Respuesta |
| --- | --- |
| `POST /api/v1/storage/plan` | La actual, con `plan_id` |
| `POST /api/v1/storage/apply` | 202 con el trabajo, 409 si hay otro en marcha, 503 si el ejecutor no responde |
| `POST /api/v1/storage/format/plan` | Datos del disco, `issued` y `format_id`, o el motivo del rechazo |
| `POST /api/v1/storage/format` | Como `apply`, y 403 si la contraseña no es correcta |
| `POST /api/v1/apps/plan` | Carpeta, usuario, avisos y `plan_id`, o el motivo del rechazo |
| `POST /api/v1/apps/install` | Como `apply`, y 422 si la contraseña no sirve o es la del panel |
| `POST /api/v1/apps/manage` | Como `apply` |
| `GET /api/v1/backup` | Estado y copias guardadas, 503 si el ejecutor no responde |
| `POST /api/v1/backup/configure`, `run` y `check` | Como `apply` |
| `GET /api/v1/jobs` y `GET /api/v1/jobs/{id}` | Trabajos, con sesión |

Por SSH, `sudo confitura trabajos` muestra el historial. `sudo confitura montajes` muestra la asignación actual. Con `--biblioteca`, `--descargas` o `--copias` y un UUID, o con `--quitar`, muestra el plan, pide confirmación y lo envía por el mismo socket. Ninguno de los dos escribe por su cuenta.

## Trabajos

Se guardan en SQLite, en `/var/lib/confitura-executor`, con permisos 0700 y propiedad de root. El panel los consulta a través del socket.

| Campo | Contenido |
| --- | --- |
| `id`, `request_id`, `operation`, `origin` | Identificación y origen (`panel` o `terminal`) |
| `state` | `running`, `succeeded` o `failed` |
| `step` | Paso actual, de una lista fija |
| `error`, `recovery` | Código de error de una lista fija, y `not_needed`, `restored`, `manual`, `repeat`, `password`, `running` o `disk` |
| `summary` | Funciones, rutas y UUID, o el disco formateado |
| `created_at`, `finished_at` | Fechas |

No existe el estado «pendiente» porque no hay cola. Se conservan los 200 últimos trabajos.

**Secretos.** El trabajo nunca guarda la salida de los comandos ni líneas de `fstab` ajenas a Confitura. El panel traduce los códigos de error a textos propios. La contraseña de Samba tampoco entra en el resumen: solo pasa por un archivo en memoria que se [borra al leerlo](#contraseña).

**Exclusión.** Cada trabajo toma también los bloqueos del instalador de Confitura y del `install.sh` de Confiraspa. Así no coinciden dos escrituras de `fstab` ni una actualización reinicia el ejecutor a medias. Los dos están en `/run/lock`, donde cualquier usuario puede crear archivos. `/etc/tmpfiles.d/confitura.conf` los crea al arrancar a nombre de root, para que nadie más pueda ocuparlos. Al arrancar, la revisión de trabajos interrumpidos espera a que quede libre. Una edición manual no usa bloqueos y se detecta comparando el archivo justo antes de sustituirlo. Queda un margen mínimo entre la comparación y la sustitución.

## Aplicar los montajes

| Paso | Qué hace | Si falla |
| --- | --- | --- |
| 1. Revisar | Toma los bloqueos, lee los discos, recalcula el plan y compara `plan_id` | No hay cambios |
| 2. Guardar | Copia `fstab` al estado del ejecutor (0600) y anota los resúmenes del original y del nuevo | No hay cambios |
| 3. Preparar carpetas | Desmonta lo que cambia de sitio, crea las carpetas y las protege | Vuelve a montar lo anterior |
| 4. Escribir | Crea un archivo temporal en `/etc` con los mismos permisos, lo sincroniza y sustituye `fstab` si nadie lo ha tocado | Vuelve a montar lo anterior |
| 5. Montar | `systemctl daemon-reload` e inicio de cada unidad `.mount` | Recupera |
| 6. Verificar | Comprueba que cada ruta tiene montado el UUID esperado con `nosuid,nodev` | Recupera |

- **Recuperar** significa desmontar lo nuevo, restaurar `fstab`, recargar systemd y volver a montar lo anterior. Si `fstab` ya no coincide con el que escribió el ejecutor, no lo sobrescribe: marca `manual` e indica dónde está la copia.
- **Disco ocupado.** Si un volumen no se puede desmontar, el trabajo falla. No se fuerza el desmontaje ni se cierran procesos.
- **Discos grandes.** systemd puede revisar el sistema de archivos antes de montar y tardar varios minutos. El trabajo muestra «Comprobando el disco» y espera hasta 30 minutos, sin bloquear la consulta de su estado.
- **Validación de `fstab`.** El código que genera las líneas garantiza su formato y el paso 6 comprueba el resultado. No se usa `findmnt --verify`: falla si falta cualquier disco ajeno, incluso con `nofail`, y no detecta campos sobrantes.
- **Montajes manuales.** Un volumen montado sin Confitura se rechaza en la vista previa, porque al recuperar no se podría volver a montar igual. Hay que desmontarlo antes de asignarlo.
- **Copias.** Se conservan las de los 10 últimos cambios en `/var/lib/confitura-executor/storage`, legibles solo por root.
- **Repetición.** Si no hay cambios y todo está montado, el trabajo solo verifica. Si un disco configurado no está montado, lo monta sin tocar `fstab`.

### Interrupciones

Tras un corte de luz o un reinicio, el ejecutor busca trabajos en marcha y compara `fstab` con los resúmenes guardados.

| `fstab` actual | Acción |
| --- | --- |
| El original | Vuelve a montar lo anterior si hace falta y marca `failed`, sin cambios |
| El nuevo | Repite los pasos 5 y 6. Si salen bien marca `succeeded`. Si no, recupera |
| Otro | No toca nada y marca `failed` con recuperación `manual` |

Las líneas llevan `nofail`, por lo que un disco ausente no impide arrancar.

## Evitar escrituras en la SD

Si falta el disco, `/media/Biblioteca` es una carpeta normal de la SD y un servicio podría llenarla. Hay dos protecciones:

1. **Carpeta inmutable.** Antes de montar, el ejecutor aplica `chattr +i` a la carpeta vacía. Sin disco, ni siquiera root puede crear archivos dentro por descuido. Con el disco montado no afecta, porque la marca está en la carpeta que queda debajo. Protege también a los scripts de Confiraspa.
2. **Dependencia del servicio.** Cada aplicación declara `RequiresMountsFor=` para no arrancar sin su disco, y `BindsTo=` para detenerse si se desconecta. Samba es la primera.

La primera forma parte de esta entrega. Requiere que la raíz admita la marca, como ext4. Si no la admite, el trabajo falla antes de escribir `fstab`.

Al retirar una función, su carpeta se conserva vacía y protegida. Para borrarla hay que ejecutar antes `sudo chattr -i`.

## Un disco para Biblioteca y Descargas

El volumen se monta una sola vez:

```text
/srv/confitura/datos/
├── Biblioteca/
└── Descargas/
```

- **Enlaces duros.** Sonarr, Radarr y Transmission usarán directamente esas rutas. Así pueden enlazar una descarga en la biblioteca sin duplicarla.
- **Compatibilidad.** `/media/Biblioteca` y `/media/Descargas` se mantienen como montajes `bind` para el resto de las aplicaciones. Entre ellas no funcionan los enlaces duros, aunque compartan disco: Linux responde [`EXDEV`](https://man7.org/linux/man-pages/man2/link.2.html). Ninguna aplicación que necesite enlazar debe recibir las rutas de `/media`.
- **Catálogo.** Las rutas de estas aplicaciones dependerán de si el disco es compartido. Hay que resolverlo con [#35](https://github.com/juanajok/confiraspa-v2/issues/35) antes de instalarlas.
- **Discos ya usados por una función.** Sus archivos están en la raíz del volumen y no aparecerían en la nueva carpeta. La vista previa rechaza el cambio hasta que el propietario los mueva. Si el disco no estaba montado, lo comprueba el ejecutor tras montarlo y deshace el cambio. Confitura no mueve datos.
- **Carpetas del disco.** El ejecutor crea `Biblioteca` y `Descargas` si faltan y rechaza un enlace simbólico con ese nombre, que llevaría el montaje a otra carpeta del equipo. Si el cambio falla después, pueden quedar vacías en el disco. Al retirar una función no se borran. Si la raíz del disco no pertenece a root, el ejecutor no puede crearlas y hay que hacerlo antes a mano.
- **Orden.** El volumen se monta antes que sus `bind` y se desmonta después. Si cambia el disco compartido, los `bind` se vuelven a montar aunque sus líneas sean iguales.
- **Quitar una de las dos funciones.** El volumen sigue en `/srv/confitura/datos` y la otra función conserva su carpeta. Si se retiran las dos y después se asigna una sola, `/media` muestra la raíz del disco, con las dos carpetas dentro.
- **Copias.** La vista previa rechaza cualquier volumen del mismo disco físico que Biblioteca o Descargas, aunque sea otra partición.

## Formatear

`storage.format` prepara un disco completo: una tabla GPT, una partición y ext4. **No tiene vuelta atrás**, así que la recuperación se limita a detectar un formateo interrumpido y ofrecer repetirlo.

### Qué discos admite

Solo los que no tienen contenido reconocible: ni tabla de particiones, ni volúmenes, ni otra firma conocida. Rechaza además los discos protegidos, montados, de solo lectura, en uso por otra capa o con identificador ambiguo. Los que tienen contenido se preparan [por SSH](instalacion.md#formatear-un-disco).

«Sin contenido reconocible» no garantiza que el disco esté vacío. Un volumen cifrado sin cabecera parece un disco sin usar. La pantalla nunca lo llama «vacío» y pide siempre la misma confirmación.

La vista previa usa los datos que publica udev. Antes de escribir, la unidad lee el disco directamente con `wipefs` y busca también sistemas de archivos en las posiciones donde suele empezar la primera partición. Así detecta muchas tablas de particiones borradas, no todas.

### Confirmación

- El propietario escribe los cuatro últimos caracteres del número de serie y su contraseña. La pantalla muestra modelo, capacidad y serie.
- El panel comprueba la contraseña, con el mismo límite de intentos que el acceso. No la envía al ejecutor. Desde la terminal basta con `sudo` y el número de serie.
- La confirmación caduca a los 5 minutos. Deja de valer si cambian el nombre, el tamaño, la serie o el contenido del disco.
- Un panel comprometido podría saltarse la contraseña, porque el ejecutor no la ve. Aun así solo podría formatear discos sin contenido reconocible.

### Pasos

| Paso | Qué hace | Si falla |
| --- | --- | --- |
| 1. Revisar | El ejecutor lee los discos y comprueba caducidad, resumen y número de serie | No hay cambios |
| 2. Formatear | Guarda la petición e inicia `confitura-format.service`, que repite las comprobaciones, crea la tabla y el sistema de archivos | No hay cambios, o `repeat` si ya había empezado a escribir |
| 3. Verificar | Comprueba que el disco tiene una sola partición ext4 | `repeat` |

- **Unidad propia.** `confitura-format.service` es la única con acceso a los discos y con `CAP_SYS_ADMIN`, necesaria para releer la tabla de particiones. No escucha peticiones: lee la que deja el ejecutor y la borra antes de actuar. Iniciada a mano o repetida no hace nada.
- **Disco equivocado.** La unidad mantiene abierto el disco mientras trabaja, para que el núcleo no dé su nombre a otro que se conecte.
- **Interrupciones.** La partición se llama `confitura-incompleto` hasta que tiene sistema de archivos. Si el disco se queda así, se puede volver a formatear. Tras un corte, el ejecutor nunca repite el formateo: espera a la unidad si sigue en marcha y mira cómo ha quedado el disco.
- **Límite de tiempo.** 30 minutos.

## Instalar Samba

`app.install` instala el paquete de Debian, comparte Biblioteca y crea una sola cuenta, `familia`. Si Confitura ya instaló Samba, repetirlo cambia la contraseña y rehace la configuración.

### Qué se comparte

- Solo **Biblioteca**, con lectura y escritura. Copias no se comparte: un equipo infectado podría cifrarla.
- Siempre con contraseña. No hay invitados, impresoras ni NetBIOS. Se escucha en el puerto 445 y se aceptan solo redes privadas.
- Los archivos nuevos pertenecen al grupo `confitura-datos`, para que otras aplicaciones puedan usarlos. Confitura ajusta la carpeta principal cada vez que arranca Samba, para que sirva también un disco nuevo, y no cambia los permisos de lo que ya había. La vista previa avisa si algo puede quedar en solo lectura.
- Si Samba se instaló por otro medio, no se toca.
- Si UFW está activo, la vista previa avisa. Confitura no modifica el cortafuegos.

### Contraseña

Tiene de 10 a 64 caracteres ASCII, para poder teclearla en cualquier televisor. Debe ser distinta de la del panel, porque se guarda en más equipos. El panel lo comprueba con el mismo límite de intentos que el acceso, y la terminal, que no conoce esa contraseña, no puede hacerlo.

El ejecutor la deja en `/run/confitura-app`, en memoria y legible solo por root. La unidad borra el archivo antes de actuar y pasa la contraseña a `smbpasswd` por la entrada estándar. No aparece en argumentos, registros ni historial.

### Pasos de la instalación

| Paso | Qué hace | Si falla |
| --- | --- | --- |
| 1. Revisar | Comprueba `plan_id`, disco montado, puerto 445 libre, cuenta y espacio | No hay cambios |
| 2. Descargar | Actualiza los índices, simula la instalación y descarga los paquetes | No hay cambios de configuración |
| 3. Instalar | Escribe **antes** la configuración propia, porque Debian arranca Samba al instalarlo | `restored` si no quedó ningún paquete. Si no, `repeat` |
| 4. Configurar | Valida la configuración, crea la cuenta y prepara la carpeta | `repeat` |
| 5. Arrancar y verificar | Habilita `smbd`, lo inicia y comprueba el puerto | `repeat` |

- **`repeat`** significa que los paquetes se quedan, Samba está detenido y no arranca con el equipo. Se puede repetir la instalación.
- Si Samba ya funcionaba y falla un cambio de contraseña, se recupera la configuración anterior y sigue en marcha. `password` avisa de que la contraseña puede ser ya la nueva.
- La configuración que hubiera antes se guarda en `/etc/samba/smb.conf.antes-de-confitura`, con un número si ya había otra copia distinta.
- Una instalación que obligue a quitar otros paquetes se cancela.
- **Interrupciones.** Tras un corte, el ejecutor espera a la unidad si sigue en marcha. Si no, le pide que termine los paquetes a medias con `dpkg --configure -a` y deje Samba detenido. La instalación no continúa sola, porque la contraseña ya no existe.
- **Unidad propia.** `confitura-app.service` es la única que instala paquetes. APT necesita root, red y escribir en el sistema, así que su aislamiento es mínimo. El ejecutor sigue sin red. La protección es una lista fija de aplicaciones y los repositorios firmados del equipo.
- **Disco en uso.** Con Samba en marcha no se puede cambiar el disco de Biblioteca. Si se desconecta, Samba se detiene. Vuelve cuando el disco se monta otra vez, también si al arrancar el equipo tarda en aparecer. Antes de arrancar se comprueba que `/media/Biblioteca` muestra ese disco y no otra carpeta del equipo, a la que podría llevar un enlace guardado en él.

## Gestionar Samba

`app.manage` solo actúa sobre un Samba instalado por Confitura. Usa la misma unidad que la instalación.

| Acción | Qué hace | Si falla |
| --- | --- | --- |
| `stop` | Detiene Samba y lo deshabilita. No vuelve al reiniciar ni al montar el disco | `manual` si no se detiene |
| `start` | Comprueba el disco, lo habilita, lo inicia y verifica el puerto | `repeat`: queda detenido |
| `update` | Actualiza los índices, descarga e instala la versión nueva. Si estaba detenido, sigue detenido | Sin cambios si falla la descarga. Después termina los paquetes a medias: `running` si sigue en marcha y `manual` si no se pueden completar |
| `remove` | Lo detiene y ejecuta `apt-get remove`, nunca `purge` | `repeat`: queda detenido |

- **Qué se conserva al desinstalar.** Los archivos, `/etc/samba`, `/var/lib/samba` y la cuenta `familia`. Los paquetes auxiliares también se quedan. Al reinstalar hay que elegir una contraseña.
- **Otros programas.** Si alguno depende de Samba, la desinstalación se rechaza antes de cambiar nada.
- **Interrupciones.** Se terminan los paquetes a medias. Una actualización cortada deja Samba en marcha si lo estaba. `disk` indica que volverá cuando se monte su disco. Una desinstalación que ya había quitado el paquete se da por terminada.
- La versión anterior no se guarda. Una actualización que empeore Samba no se puede deshacer desde Confitura.

## Instalar Transmission

Usa los mismos pasos, trabajos y unidad que Samba. Cambia lo siguiente.

- **Disco.** Necesita Descargas. Con Transmission en marcha no se puede cambiar su disco, y se detiene si se desconecta.
- **Cuenta.** La crea el paquete, `debian-transmission`. Confitura la añade a `confitura-datos` y prepara `torrents`, `torrents/completos` y `torrents/temp` sin seguir enlaces ni tocar lo que contienen.
- **Ajustes.** `settings.json` es JSON: la marca de Confitura va en la unidad complementaria. Se detiene el servicio antes de escribirlo, porque al pararse lo reescribe. Se conservan los ajustes que Confitura no decide.
- **Contraseña.** Se guarda ya cifrada, con el formato SHA-1 con sal del programa, en un archivo que solo leen su cuenta y su grupo. La interfaz va por HTTP.
- **Aislamiento.** La interfaz permite cambiar carpetas y configurar un programa que se ejecute al terminar. La unidad deja el sistema de solo lectura (`ProtectSystem=strict`) salvo Descargas y sus propios ajustes. Cada instalación desactiva el programa al terminar.
- **Red.** Puerto 9091 con contraseña y solo desde redes privadas. No se abren puertos en el router.
- **Contraseña anterior.** Si falla un cambio y estaba en marcha, se recuperan los ajustes anteriores y su contraseña.

## Copias locales

Cada copia es una carpeta con fecha en `/media/Backup/Confitura`, legible solo por root. Dentro está la Biblioteca completa. Lo que no ha cambiado se enlaza con la copia anterior y no ocupa otra vez.

| Decisión | Motivo |
| --- | --- |
| Carpetas con fecha en lugar de un espejo | Un borrado o un archivo dañado en la Biblioteca no alcanza las copias anteriores |
| Descargas queda fuera | Se puede volver a descargar |
| De las aplicaciones solo se copian `Backups/scheduled` de Prowlarr, Sonarr, Radarr y Lidarr | Son copias que hace la propia aplicación. Copiar una base de datos abierta puede dejarla incoherente |
| Se conservan 7 copias, de 1 a 60 a elección, y siempre la primera de cada uno de los últimos siete días | Es la retención del [catálogo](../forge/catalog.json) |

### Pasos

| Paso | Qué hace | Si falla |
| --- | --- | --- |
| 1. Revisar | Comprueba que Biblioteca y Copias están en dos volúmenes montados, distintos de la SD | No hay cambios |
| 2. Copiar | rsync copia a una carpeta provisional, que recibe su nombre definitivo al terminar. Después retira las copias que sobran | `kept`: se conservan las anteriores |
| 3. Comprobar | Restaura una muestra en una carpeta temporal y la compara con los originales | `copied`: la copia existe, sin comprobar |

- **Qué significa «comprobada».** Se han restaurado hasta 50 archivos al azar, con un máximo de 1 GiB, y uno más grande si lo hay, de hasta 20 GiB. Los que no habían cambiado desde la copia tenían el mismo contenido, fecha, permisos y propietario que el original. No demuestra que toda la copia sea correcta. La muestra cambia cada día.
- **Archivos editados después.** No sirven para comparar. Si toda la muestra ha cambiado, la copia queda sin comprobar.
- **Diferencias.** Si algo no coincide, se marcan todas las copias que comparten ese archivo. La marca es definitiva y la copia siguiente no enlaza con ellas: copia todo de nuevo. El dañado puede ser el original, así que conviene revisar los dos.
- **Datos activos.** La unidad no puede escribir en la Biblioteca. La carpeta temporal está en el disco de Copias y se borra al terminar.
- **Biblioteca vacía.** No se copia, para que un disco equivocado no desplace las copias buenas.
- **Archivos que no se pueden leer.** Si queda alguno sin copiar, la copia no se guarda y el diario de la unidad indica cuál. Las tuberías, los sockets y los dispositivos se omiten.
- **Retención.** Elegir menos de siete copias no libera antes las de la última semana. Nunca se borran la última copia comprobada ni la última que no coincidía, aunque queden fuera del límite.
- **Espacio.** Si queda menos de 1 GiB no se copia. Antes se retiran las copias que sobran y, si hace falta, los restos de copias interrumpidas.
- **Interrupciones.** Tras un corte, el trabajo consta como interrumpido y no se repite solo. La copia siguiente aprovecha lo ya copiado.
- **Reloj.** Si la fecha retrocede, la copia recibe un nombre posterior a la última para conservar el orden. El panel muestra la fecha real.
- **Exclusión.** Mientras se copia no se admiten otros trabajos ni instalaciones. La primera copia puede durar horas, con un máximo de 24. Se detiene con `sudo systemctl stop confitura-backup.service`.
- **Programación.** `confitura-backup-daily.timer` pide la copia a las 04:00, o al encender si el equipo estaba apagado. Si hay otro trabajo en marcha espera hasta tres horas. Si faltan los discos lo intenta cuatro veces en media hora.
- **Unidad propia.** `confitura-backup.service` puede leer cualquier archivo, pero solo escribe en el disco de Copias y en el estado del ejecutor. No tiene red ni acceso directo a los discos.

Una copia en casa no protege de un robo o un incendio. Las copias en la nube siguen pendientes.

## Ajustes del equipo

`system.settings` recibe `{"hostname": "servidor", "timezone": "Europe/Madrid"}`. El nombre admite de 1 a 63 letras sin tilde, números y guiones, sin empezar ni acabar en guion y no solo números. La zona debe figurar en `zone.tab` o ser la actual.

1. Cambia la zona con `timedatectl`.
2. Sustituye en `/etc/hosts` la línea `127.0.1.1`, donde Debian guarda el nombre. El resto no se toca. Antes guarda una copia en `/var/lib/confitura-executor/settings`.
3. Cambia el nombre con `hostnamectl`, comprueba el resultado y reinicia Avahi, si está en marcha, para anunciar el nombre nuevo.

- **Si algo falla** se recuperan los valores anteriores. **Un corte** se resuelve al arrancar repitiendo el cambio, que no tiene efectos añadidos.
- El ejecutor no gana permisos: systemd hace el cambio y `/etc` ya era accesible para sustituir `fstab`.
- **cloud-init.** Si la tarjeta se preparó con `manage_etc_hosts: true`, cloud-init puede volver a escribir `/etc/hosts` con el nombre antiguo al reiniciar. El nombre del equipo no cambia, pero `sudo` puede avisar de que no lo resuelve. No se ha probado en una placa.

## Actualizar Confitura

`update.check` busca versiones en las releases de GitHub y `update.install` recibe `{"version": "0.1.0-beta.2"}`. El ejecutor no tiene red y no puede sustituirse a sí mismo, así que entrega el trabajo a `confitura-update.service`. [Cómo se publica una versión](publicar.md).

| Paso | Qué hace |
| --- | --- |
| `check` | Exige una versión más nueva que la instalada y 200 MB libres |
| `download` | Descarga por HTTPS el paquete y su firma, con un tamaño máximo |
| `verify` | Comprueba la firma ECDSA con la clave de la versión instalada, extrae solo archivos corrientes y confirma que dentro va la versión pedida |
| `save` | Detiene Confitura, toma los bloqueos y copia programa, unidades, `/etc/confitura` y las bases de datos del panel y del historial |
| `install` | Ejecuta el instalador del paquete con `--actualizar` |
| `start` | Espera tres respuestas seguidas del panel y del ejecutor |

Las aplicaciones, los discos y `fstab` no se tocan. Al terminar hay que volver a entrar en el panel.

- **El ejecutor se detiene a mitad.** Al arrancar, el nuevo encuentra el trabajo en marcha, espera a que la unidad suelte el bloqueo y lee el resultado.
- **Antes de `save`**, un fallo no cambia nada ni detiene Confitura. **Después**, se devuelve la copia y se comprueba que la versión anterior responde.
- **Si se va la luz**, `confitura-recover.service` restaura la copia al arrancar, antes que el panel y el ejecutor. Esa unidad solo existe durante el cambio y ejecuta una copia del código guardada antes de empezar: no depende de los archivos a medio escribir. La misma recuperación actúa si la unidad se detiene o agota sus 30 minutos, y arranca lo que se había parado.
- **Si la propia recuperación falla**, la copia se conserva y se reintenta en el siguiente arranque. No se admite otra actualización hasta entonces. Repetir el instalador a mano la intenta primero y, si no puede, instala encima.
- **El certificado se conserva** mientras no haya caducado, aunque la IP haya cambiado. Si ha caducado se crea otro y hay que comprobar la huella nueva por SSH.
- **Una versión antigua se rechaza** aunque esté firmada. Volver a una versión anterior a mano exige repetir la instalación por SSH.
- **Lo que no detecta.** Una versión que responde pero funciona mal se da por buena. La copia se borra al terminar.
- GitHub ve la dirección IP de la Raspberry al buscar y al descargar. Confitura no busca por su cuenta: solo cuando se pide.

## Pruebas

| Nivel | Qué comprueba |
| --- | --- |
| Unitarias, en CI | Validación del protocolo, tamaños y tiempos, `plan_id`, repetición de peticiones, exclusión, ausencia de secretos y recuperación tras interrumpir cada paso |
| QEMU, con systemd | Panel aceptado y `nobody` rechazado, montaje visible en todo el equipo, reinicio, disco ausente sin escrituras en la SD, disco ocupado, línea que no monta y apagado brusco entre los pasos 4 y 5. Samba, con un cliente SMB real |
| Placa física | Disco USB y NVMe, desconexión en caliente, corte de alimentación y acceso a Samba desde Windows, macOS y un móvil |

El [laboratorio](../lab/README.md) cubre todos los casos de QEMU de la tabla con un disco desechable. Las [pruebas en placa física](pruebas-fisicas.md) están pendientes.

## Riesgos

| Riesgo | Mitigación |
| --- | --- |
| `fstab` dañado | Sustitución atómica, copia previa, líneas con `nofail` y recuperación al arrancar |
| Disco equivocado | UUID único, disco de la vista previa, protección del arranque y nueva lectura antes de escribir |
| Formatear un disco con datos | Solo discos sin contenido reconocible, lectura directa antes de escribir y confirmación con serie y contraseña |
| Error en el código con privilegios | Pocas operaciones declaradas, biblioteca estándar, argumentos en lista y sin shell |
| Instalar paquetes desde el panel | Lista fija, repositorios del equipo, unidad propia y cancelación si hay que quitar algo |
| Paquete de Confitura manipulado | Firma comprobada con la clave de la versión instalada antes de abrirlo |
| Versión nueva que no arranca o corte a mitad | Copia previa, comprobación del panel y del ejecutor, y recuperación automática también al arrancar |
| Acceso a Biblioteca desde la red | Contraseña obligatoria y distinta de la del panel, solo redes privadas |
| Conflicto con Confiraspa | Bloqueo compartido y rechazo de rutas o volúmenes que ya gestione |
| Quitar Confitura deja montajes activos | El bloque de `fstab` está delimitado y funciona sin Confitura. La retirada manual se documentará |

## Entregas

1. **Ejecutor sin cambios en el equipo.** Socket, identidades, protocolo, trabajos y terminal, con una operación de prueba que solo existe en los tests. Cubre los criterios de #36.
2. **Aplicar montajes.** `storage.apply`, recuperación, carpeta inmutable y botón «Aplicar» en Horizonte.
3. **Compartir volumen** entre Biblioteca y Descargas.
4. **Formatear.** Con la entrega 2, completa los criterios de #34.

Cada entrega va en su propia PR y se puede retirar sin afectar a las anteriores.
