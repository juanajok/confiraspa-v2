# Laboratorio de Confitura

El laboratorio arranca Raspberry Pi OS Lite ARM64 en QEMU sin usar sudo, una SD física ni la red de la máquina anfitriona durante el ensayo. Cada perfil parte de la misma imagen y conserva los cambios en su propio disco qcow2 durante dos arranques.

## Ejecución

En Linux con Bash, usa la raíz del repositorio. La preparación requiere Internet, unos 15 GiB de disco libre, Python 3, QEMU ARM con `raspi4b`, qemu-img, las herramientas de árbol de dispositivos, APT, dpkg-dev, curl, 7z, xz, gzip, cpio, flock y debugfs. El anfitrión de referencia es Ubuntu amd64 con QEMU 10.2.1. Si faltan los binarios ARM de QEMU o fdtput, el preparador intenta extraer los paquetes de la distribución en la caché local. Sus bibliotecas compartidas deben estar disponibles.

```bash
bash lab/prepare.sh
bash lab/matrix.sh pi3-1 pi4-1 pi5-4
```

Usa `bash lab/matrix.sh` para recorrer la matriz completa en serie. Cada arranque tiene un límite de 90 minutos. La emulación por software puede tardar varios minutos por perfil. Tras modificar Confitura vuelve a incorporar los archivos a la imagen antes de repetir las pruebas.

```bash
bash lab/build.sh
bash lab/run.sh pi3-512m
```

`prepare.sh` llama a `lab/packages.sh` para descargar los paquetes ARM64. Si ya tienes la imagen y solo faltan paquetes, basta con ejecutar ese script y `build.sh`.

La ruta predeterminada es `.lab-qemu/arm64/`, excluida de Git. En este repositorio se encuentra en el volumen `/mnt/Datos`. QEMU, APT y los scripts usan el subdirectorio `tmp/` para sus temporales. Para cambiarla exporta `LAB_DIR` con una ruta absoluta a un directorio dedicado en un disco local. Conserva los archivos de la caché juntos. Los discos de ensayo dependen de la imagen base y contienen credenciales aleatorias exclusivas de la prueba. No compartas los discos ni los reutilices en una Pi.

## Perfiles

| Perfil | CPU y máquina | Qué representa |
| --- | --- | --- |
| pi3-512m | Cortex-A53, raspi3b | Límite del kernel de 512 MiB en la Pi 3B emulada |
| pi3-1 | Cortex-A53, raspi3b | Pi 3B con 1 GiB nominal |
| pi4-1 | Cortex-A72, raspi4b | Pi 4B con el primer GiB visible para el kernel |
| pi4-2, pi4-4, pi4-8 | Cortex-A72, virt | 2, 4 y 8 GiB de RAM virtual |
| pi5-2, pi5-4, pi5-8, pi5-16 | Cortex-A76, virt | 2, 4, 8 y 16 GiB de RAM virtual |

Los modelos de placa de [QEMU](https://www.qemu.org/docs/master/system/arm/raspi.html) usan el kernel y el árbol de dispositivos de la imagen de Raspberry Pi. Se desactiva el Bluetooth de la UART para usar la consola serie. La RAM disponible descuenta las reservas. En el modelo raspi4b de este entorno el kernel solo detectó 960 MiB antes de otras reservas.

En los perfiles `virt`, QEMU asigna la memoria solicitada y cuatro CPU. Se usa el kernel ARM64 de Debian con un disco virtio y el sistema de archivos de Raspberry Pi OS. El campo `model` del árbol de dispositivos declara explícitamente la simulación para ejercitar el instalador. Estos perfiles permiten probar software y uso de memoria. No validan el reconocimiento físico de la placa, firmware, GPIO, almacenamiento real, temperaturas, alimentación ni rendimiento.

## Cómo se valida

1. El preparador verifica el SHA-256 de la [imagen oficial del 18 de diciembre de 2026](https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-18/). Los desplazamientos de particiones y el PARTUUID corresponden a esa imagen. APT obtiene los paquetes ARM64 desde Debian Trixie usando el llavero y la lista de paquetes instalados de la imagen. Las versiones de Debian pueden cambiar.
2. En la copia de prueba se configura un repositorio local con esos paquetes. Solo se copian el instalador, la unidad de systemd, los archivos necesarios del panel y el arnés de prueba. Se arranca una unidad de ensayo con systemd, sin cloud-init ni la puesta en marcha normal del escritorio o de la red. Se adaptan fstab, reloj, swap y watchdog, y se omiten tareas de arranque ajenas al panel. Estas modificaciones se limitan a la VM.
3. El invitado ejecuta `deploy/install.sh` y verifica el certificado HTTPS desde loopback, el UID del servicio, el rechazo sin sesión, el alta, el rechazo de una segunda alta, las métricas y el cierre de sesión. También exige que el panel pueda enumerar interfaces y consultar su propia unidad activa mediante D-Bus. Si el kernel admite interfaces dummy, comprueba la IP, los contadores y la desconexión de lab0. El registro indica `LAB_LINK up down` o `LAB_LINK skipped`. Los perfiles `virt` añaden un disco ext4 desechable de 64 MiB. Con él se aplica un montaje, se retira y se provocan un disco ocupado, un montaje imposible y la muerte del ejecutor a mitad del cambio. El registro indica `LAB_APPLY`. Después el disco pasa a ser compartido entre Biblioteca y Descargas y se comprueban los enlaces duros, el disco ocupado y la retirada de una función o de las dos. El registro indica `LAB_SHARED`. Con un segundo disco de 3 GiB sin contenido se prueba el formateo: contraseña y serie incorrectas, una partición cuya tabla se ha borrado, el disco ocupado, la muerte de la unidad y la del ejecutor. El registro indica `LAB_FORMAT`. Ese disco recibe después las copias: se comprueba que la unidad no puede escribir en la Biblioteca, la copia con su restauración de prueba, la programada, la retención y la muerte de la unidad y del ejecutor. El registro indica `LAB_BACKUP`. Para el ejecutor se verifica que `nobody` no puede abrir el socket y que, aun con el grupo del panel, su identidad se rechaza. Unas operaciones que solo existen en `lab/probe.py` comprueban la carpeta protegida, el montaje a través de systemd, la exclusión con el instalador y la recuperación tras matar el proceso. El registro indica `LAB_SANDBOX` y `LAB_EXECUTOR`. Después reinstala y comprueba la misma contraseña. Por último ejecuta `confitura restablecer`, comprueba que la cuenta y la sesión anteriores dejan de valer y crea otra contraseña, que se verifica en el segundo arranque. El registro indica `LAB_RESET`.
   Además comprueba el catálogo: la selección vacía, las dependencias y los discos necesarios. El registro indica `LAB_CATALOG`. También cambia el nombre y la zona horaria, y verifica que el avance del asistente empieza con la cuenta y se conserva al reinstalar, al restablecer el acceso y al reiniciar. El registro indica `LAB_SETTINGS` y `LAB_WIZARD`.
   En los perfiles `virt` instala Samba y lo usa con `smbclient`. Prueba antes la falta de paquetes, el puerto ocupado y la muerte de la unidad a mitad de la instalación. Después comprueba la subida y lectura de archivos, las contraseñas incorrectas, los permisos, que la contraseña no quede en los registros, el cambio de contraseña, la parada al desmontar su disco y el arranque tras el corte. También lo detiene, lo inicia, lo actualiza a una versión de ensayo, corta una actualización, lo desinstala y lo reinstala con los archivos intactos. El registro indica `LAB_SAMBA`. No sustituye a una prueba con Windows, macOS o un móvil.
4. En los perfiles `virt`, la máquina se corta sin apagar mientras aplica un montaje. El registro indica `LAB_CUT`. En el siguiente arranque se comprueba que el cambio se completa, y que al desconectar el disco nada puede escribir en su carpeta de la SD.
5. QEMU vuelve a arrancar con el mismo disco. La unidad de ensayo solicita el servicio, comprueba que está habilitado y activo y repite el acceso. Esto prueba persistencia y arranque bajo systemd. La entrada por SSH, el cortafuegos y el acceso desde otro equipo de la LAN quedan para una prueba física.

## Actualización de Confitura

Los perfiles `virt` tienen un ensayo aparte, porque el completo ya tarda bastante

```bash
bash lab/run.sh pi5-2 actualizar
```

Un servidor HTTPS dentro del invitado hace de GitHub, con una clave de firma creada para el ensayo y paquetes de `deploy/package.sh`. Rechaza un paquete firmado con otra clave, instala uno correcto, comprueba que se conservan la cuenta, el certificado y los ajustes, y recupera la versión anterior cuando la nueva no responde. Por último corta la máquina con el programa y la unidad del panel vacíos, y en el arranque siguiente comprueba que todo ha vuelto. El registro indica `LAB_UPDATE` y `LAB_CUT update`. No prueba GitHub real ni la conexión de una placa.

Para consultar los registros más recientes sin arrancar ninguna máquina usa `python3 lab/report.py`. El resumen incluye la memoria que Linux ha podido utilizar y la última fase confirmada.

Cada ejecución imprime la ruta de `install.log` y `reboot.log`. Busca `LAB_OK setup`, `LAB_OK repeat` y `LAB_OK reboot`. El ejecutor comprueba que la copia de Confitura incluida coincide con el código actual. La matriz registra PASS o FAIL por perfil y devuelve un código distinto de cero si falla alguno. Una prueba del panel puede superar sus comprobaciones aunque el kernel de la máquina virtual avise de periféricos ausentes.

## Resultado del 21 de diciembre de 2026

Los diez perfiles completaron alta, reinstalación y acceso después del reinicio con Raspberry Pi OS Lite Trixie ARM64 y QEMU 10.2.1. En `pi4-2` se repitió el segundo arranque sobre el mismo disco tras interrumpirse el proceso anfitrión. Se usaron los kernels `6.18.65+rpt-rpi-v8` en los modelos de placa y `6.12.117+deb13-arm64` en virt.

El primer ensayo descubrió que el instalador podía abandonar la comprobación de HTTPS mientras Python todavía arrancaba. Se amplió la espera y se repitieron las pruebas con la corrección. La memoria que devolvió la API tras el reinicio fue la siguiente.

| Familia | Perfil y memoria detectada en KiB |
| --- | --- |
| Pi 3 | 512 MiB → 490 024 · 1 GiB → 938 920 |
| Pi 4 | 1 GiB → 938 756 · 2 GiB → 2 019 648 · 4 GiB → 4 012 620 · 8 GiB → 8 127 036 |
| Pi 5 | 2 GiB → 2 019 648 · 4 GiB → 4 012 620 · 8 GiB → 8 127 036 · 16 GiB → 16 355 860 |

## Resultado del 26 de diciembre de 2026

Candidata para [#41](https://github.com/juanajok/confiraspa-v2/issues/41): los diez perfiles pasan el ensayo completo, con sus dos arranques, sobre el commit `4c184b6`. La actualización pasa en `pi5-2` y `pi4-2` sobre `eab0ed6`, que solo cambia ese ensayo respecto del anterior. Kernels y QEMU como en el resultado anterior.

| Perfiles | Alcance |
| --- | --- |
| pi3-512m, pi3-1, pi4-1 | Alta, reinstalación y reinicio. Sin discos, copias ni Samba |
| pi4-2, pi4-4, pi4-8, pi5-2, pi5-4, pi5-8, pi5-16 | Además, montajes, formateo, copias, Samba y conexiones |

Los tiempos son de un anfitrión sin más carga: cerca de una hora por perfil `virt`. **Ejecuta la matriz en serie.** Con dos series a la vez las máquinas van a la mitad de velocidad y fallan sin que el código tenga la culpa: se agota el límite de 90 minutos por arranque, o el panel responde 503 al consultar los trabajos.

Quedan sin cubrir las placas físicas. La [guía de pruebas](../docs/pruebas-fisicas.md) está sin ejecutar.
