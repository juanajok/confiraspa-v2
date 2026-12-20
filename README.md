# Confitura

Confitura es un panel local en desarrollo para administrar un servidor doméstico sobre Raspberry Pi OS. El objetivo es ejecutar un script por SSH y elegir los servicios desde el navegador.

## Probar Horizonte

Abre [web/index.html](web/index.html) en tu navegador desde una copia local del repositorio. Funciona sin servidor ni conexión a Internet. En **Asistente**, elige un perfil, ajusta las aplicaciones y revisa el resultado. Puedes desmarcarlas todas para empezar solo con Confitura.

La maqueta utiliza datos ficticios. El alta, los trabajos y la instalación se simulan en el navegador. El cuadro de mando conserva sus datos de ejemplo. Los perfiles de la demo aún no están conectados a Forge.

## Consultar el equipo local

En Linux, desde la raíz del repositorio y con Python 3.9 o posterior, ejecuta como usuario normal

```bash
PYTHONPATH=src python3 -m confitura
```

Muestra en JSON el nombre del equipo, el tiempo encendido, la memoria y el espacio de la raíz. Lee la máquina donde se ejecuta. No abre puertos ni alimenta la demo. Un valor `null` significa que falta la medición.

## Orientarse en el repositorio

- [Arquitectura y próximos pasos](docs/arquitectura.md)
- [Manual de Confiraspa v1.1.0](docs/confiraspa/README.md) y [release](https://github.com/juanajok/confiraspa-v2/releases/tag/v1.1.0). El instalador Bash modifica el sistema y no instala Horizonte.
- [Contrato de Forge](DESIGN_FORGE.md) y [catálogo](forge/catalog.json)
- [Prototipo experimental de ejecución de tareas](spike/README.md)
- [Licencia MIT](LICENSE)

## Comprobaciones locales

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
node --check web/demo.js
bash tests/test_forge_manifest.sh
```

La comprobación de JavaScript requiere Node.js solo en desarrollo. Las pruebas de Forge usan Bash, jq, Python con PyYAML y la base de zonas horarias.
