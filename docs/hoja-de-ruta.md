# Confitura 0.1.0

El objetivo de la primera versión pública es preparar un servidor doméstico desde Raspberry Pi OS, completar el alta en el navegador y administrar sus servicios sin editar archivos a mano.

El [tablero de hitos](https://github.com/juanajok/confiraspa-v2/milestones) recoge el progreso. Cada incidencia incluye criterios de aceptación. Los hitos de Confiraspa se mantienen por separado.

| Tarea | Hito | Entrega |
| --- | --- | --- |
| [#29](https://github.com/juanajok/confiraspa-v2/issues/29) | [alpha.1](https://github.com/juanajok/confiraspa-v2/milestone/7) | Mostrar hardware, CPU, temperatura y memoria en Horizonte |
| [#30](https://github.com/juanajok/confiraspa-v2/issues/30) | [alpha.1](https://github.com/juanajok/confiraspa-v2/milestone/7) | Mostrar red y estado de los servicios |
| [#31](https://github.com/juanajok/confiraspa-v2/issues/31) | [alpha.1](https://github.com/juanajok/confiraspa-v2/milestone/7) | Conectar el sol de Horizonte al diagnóstico y al historial |
| [#32](https://github.com/juanajok/confiraspa-v2/issues/32) | [alpha.1](https://github.com/juanajok/confiraspa-v2/milestone/7) | Automatizar las pruebas del panel y la API en integración continua |
| [#33](https://github.com/juanajok/confiraspa-v2/issues/33) | [alpha.2](https://github.com/juanajok/confiraspa-v2/milestone/8) | Inventariar discos, particiones y montajes |
| [#34](https://github.com/juanajok/confiraspa-v2/issues/34) | [alpha.2](https://github.com/juanajok/confiraspa-v2/milestone/8) | Configurar funciones y montajes persistentes con confirmación |
| [#35](https://github.com/juanajok/confiraspa-v2/issues/35) | [alpha.3](https://github.com/juanajok/confiraspa-v2/milestone/9) | Compartir el catálogo de Forge con el panel |
| [#36](https://github.com/juanajok/confiraspa-v2/issues/36) | [alpha.3](https://github.com/juanajok/confiraspa-v2/milestone/9) | Ejecutar trabajos autorizados desde la API y la CLI |
| [#37](https://github.com/juanajok/confiraspa-v2/issues/37) | [alpha.3](https://github.com/juanajok/confiraspa-v2/milestone/9) | Validar el ciclo de una primera aplicación con Samba |
| [#38](https://github.com/juanajok/confiraspa-v2/issues/38) | [beta.1](https://github.com/juanajok/confiraspa-v2/milestone/10) | Completar el asistente de primer arranque |
| [#39](https://github.com/juanajok/confiraspa-v2/issues/39) | [beta.1](https://github.com/juanajok/confiraspa-v2/milestone/10) | Programar copias y comprobar restauraciones |
| [#40](https://github.com/juanajok/confiraspa-v2/issues/40) | [beta.1](https://github.com/juanajok/confiraspa-v2/milestone/10) | Actualizar Confitura con verificación y recuperación |
| [#41](https://github.com/juanajok/confiraspa-v2/issues/41) | [rc.1](https://github.com/juanajok/confiraspa-v2/milestone/11) | Auditar privilegios y validar la candidata en hardware real |
| [#42](https://github.com/juanajok/confiraspa-v2/issues/42) | [0.1.0](https://github.com/juanajok/confiraspa-v2/milestone/12) | Preparar la distribución de Confitura 0.1.0 |

## Orden de trabajo

La primera alfa se centra en el estado del equipo y el diagnóstico. El inventario de discos precede a los cambios de almacenamiento. Antes de habilitar operaciones privilegiadas en el panel o en la CLI hay que completar y probar el ejecutor de #36. Esto incluye aplicar cambios de montaje o formateo de #34, cuya interfaz de revisión puede desarrollarse antes.

Las pruebas de [QEMU](../lab/README.md) complementan la [validación en placas físicas](pruebas-fisicas.md). Para cada candidata se documentarán los perfiles probados, los resultados y las limitaciones. Crear un hito no publica una versión.
