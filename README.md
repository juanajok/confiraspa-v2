# Confitura

Confitura es un panel local en desarrollo para administrar un servidor doméstico sobre Raspberry Pi OS. El objetivo es ejecutar un script por SSH y elegir los servicios desde el navegador.

## Instalar el panel de lectura en una Pi de prueba

Desde una copia de esta rama en Raspberry Pi OS con systemd, ejecuta por SSH

```bash
sudo bash deploy/install.sh
```

Abre la dirección HTTPS que muestra la terminal. **Antes de introducir el código, compara la huella SHA-256 del certificado con la impresa por SSH.** Si difieren, detente. Crea la contraseña de administración en el navegador. El código caduca en 15 minutos. Si caduca, o si más adelante olvidas la contraseña, ejecuta `sudo confitura restablecer`.

El panel consulta el equipo, la CPU, la temperatura, la memoria, la swap, ZRAM y el disco cada 15 segundos. El [sol de Horizonte](docs/arquitectura.md#el-sol-de-horizonte) resume sensores, red, servicios y temporizadores de APT. El uso de CPU y el tráfico aparecen tras dos lecturas. El historial conserva hasta 60 muestras en la pestaña. El instalador conserva la cuenta al repetirse y reinicia el servicio. El [inventario de discos](docs/arquitectura.md#inventario-de-almacenamiento) se consulta bajo demanda y permite [asignar volúmenes ext4](docs/instalacion.md#asignar-los-discos) a biblioteca, descargas y copias, con vista previa y recuperación si algo falla. También permite [formatear discos sin contenido reconocible](docs/instalacion.md#formatear-un-disco). La primera vez, un [asistente](docs/instalacion.md#primeros-pasos) guía por el nombre del equipo, los discos y las aplicaciones. Las [copias de la Biblioteca](docs/instalacion.md#copias-de-la-biblioteca) se programan cada día y se comprueban restaurando una muestra. En «Aplicaciones» se elige un perfil y se consulta [qué haría falta para instalarlo](docs/instalacion.md#elegir-aplicaciones). Por ahora solo se instala Samba. [Requisitos, efectos y diagnóstico](docs/instalacion.md).

## Probar la maqueta de Horizonte

Abre [web/index.html](web/index.html) en tu navegador desde una copia local del repositorio. Funciona sin servidor ni conexión a Internet. En **Asistente**, elige un perfil, ajusta las aplicaciones y revisa el resultado. Puedes desmarcarlas todas para empezar solo con Confitura.

La maqueta utiliza datos ficticios. El alta, los trabajos y la instalación se simulan en el navegador. El cuadro de mando conserva sus datos de ejemplo. Los perfiles y las aplicaciones son los del [catálogo de Forge](forge/catalog.json).

## Consultar el equipo local

En Linux, desde la raíz del repositorio y con Python 3.9 o posterior, ejecuta como usuario normal

```bash
PYTHONPATH=src python3 -m confitura
```

Muestra en JSON las lecturas del sistema y los contadores de CPU. Lee la máquina donde se ejecuta. No abre puertos ni alimenta la demo. Un valor `null` significa que falta la medición.

## Orientarse en el repositorio

- [Publicar una versión](docs/publicar.md)
- [Auditoría de privilegios](docs/auditoria.md)
- [Hoja de ruta de Confitura 0.1.0](docs/hoja-de-ruta.md)
- [Arquitectura y próximos pasos](docs/arquitectura.md)
- [Manual de Confiraspa v1.1.0](docs/confiraspa/README.md) y [release](https://github.com/juanajok/confiraspa-v2/releases/tag/v1.1.0). El instalador Bash modifica el sistema y no instala Horizonte.
- [Contrato de Forge](DESIGN_FORGE.md) y [catálogo](forge/catalog.json)
- [Prototipo experimental de ejecución de tareas](spike/README.md)
- [Licencia MIT](LICENSE)

## Laboratorio de Raspberry Pi

El [laboratorio QEMU](lab/README.md) permite ensayar la instalación, la reinstalación y un segundo arranque con Raspberry Pi OS Lite ARM64. Incluye modelos de Pi 3 y 4 y perfiles ARM64 con distintas cantidades de memoria para Pi 4 y 5.

```bash
bash lab/prepare.sh
bash lab/matrix.sh pi3-1 pi4-1 pi5-4
```

## Comprobaciones locales

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
node --check web/demo.js
node --check web/panel.js
node tests/test_panel.js
bash deploy/install.sh --dry-run
systemd-analyze verify deploy/confitura.service deploy/confitura-executor.{service,socket} deploy/confitura-{app,update}.service
bash tests/test_forge_manifest.sh
```

Las pruebas HTTPS requieren aiohttp, OpenSSL y acceso a loopback. La comprobación de JavaScript requiere Node.js solo en desarrollo. Las pruebas de Forge usan Bash, jq, Python con PyYAML y la base de zonas horarias.
