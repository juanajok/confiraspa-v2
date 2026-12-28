'use strict';
const ui = Object.fromEntries([...document.querySelectorAll('[id]')].map(el => [el.id, el]));
let setup = false;
let timer;
// Acción en curso: {kind, controller}. Entrar y salir interrumpen una lectura, nunca al revés.
// Mientras se aplican montajes o se formatea solo se puede salir.
let task = null;
let previous = null;
let lowMemorySince = null;
const fields = ['tiempo', 'ram', 'ramDetalle', 'disco', 'discoDetalle', 'cpu', 'frecuencia',
  'temperatura', 'modelo', 'revision', 'sistema', 'kernel', 'swap', 'zram'];

async function api(path, body) {
  const {controller} = task;
  // El límite es de cada petición: una acción larga, como aplicar montajes, hace varias.
  const request = new AbortController();
  for (const signal of [controller.signal, AbortSignal.timeout(10000)]) {
    signal.addEventListener('abort', () => request.abort());
  }
  const options = {signal: request.signal};
  if (body) {
    options.method = 'POST';
    options.headers = {'Content-Type': 'application/json', 'X-Confitura': '1'};
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/v1/' + path, options);
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

function showForm(first) {
  setup = first;
  wizard = step = null;
  layout();
  clearSettings();
  clearVersion();
  ui.estado.hidden = ui.salir.hidden = ui.acciones.hidden = true;
  ui.acceso.hidden = false;
  ui.alta.hidden = !first;
  ui.repeticion.hidden = !first;
  ui.olvido.hidden = first;
  ui.codigo.required = ui.repetir.required = first;
  ui.repetir.value = '';
  reveal(false);
  ui.clave.autocomplete = first ? 'new-password' : 'current-password';
  ui.parte.textContent = 'Horizonte · Panel local';
  ui.titulo.textContent = first ? 'Empareja tu Raspberry Pi' : 'Inicia sesión';
  ui.detalle.textContent = first
    ? 'El código caduca en 15 minutos. Elige una contraseña de al menos 12 caracteres; varias palabras juntas son fáciles de recordar.'
    : 'Usa la contraseña de administración de Confitura.';
  enterLabel();
  forget();
  knownDisks.clear();
  ui.discos.replaceChildren();
  ui.lecturaDiscos.textContent = '';
  ui.funciones.hidden = true;
  clearPlan();
  clearFormat();
  clearActionNotices();
  clearCatalog();
  clearCopies();
  edited.clear();
  jobId = null;
  ui.trabajo.textContent = '';
  for (const role of roles) {
    ui[role].replaceChildren();
    ui[role].value = '';
  }
  ui.diagnostico.hidden = true;
  bands.forEach((_, i) => band(i, '', ''));
  for (const id of ['historial', 'interfaces', 'servicios', 'temporizadores']) ui[id].replaceChildren();
  for (const id of [...fields, 'calor', 'tension', 'limite', 'espacio', 'memoria']) ui[id].textContent = '';
  showAlarms([]);
}

function reveal(shown) {
  ui.clave.type = ui.repetir.type = shown ? 'text' : 'password';
  ui.mostrar.textContent = shown ? 'Ocultar contraseña' : 'Mostrar contraseña';
}

function enterLabel() {
  ui.entrar.textContent = setup ? 'Crear cuenta y entrar' : 'Entrar';
}

function forget() {
  previous = null;
  networkSample = null;
  lowMemorySince = null;
}

// Las regiones vivas se anuncian al cambiar: no se reescribe un texto idéntico.
// Los avisos de discos y de «Salir» van junto a sus botones: aquí quedarían fuera de la
// pantalla al bajar por la página.
function notice(text, place = ui.aviso) {
  if (place.textContent !== text) place.textContent = text;
}

function clearActionNotices() {
  notice('', ui.avisoDiscos);
  notice('', ui.avisoCopias);
  notice('', ui.avisoApps);
  notice('', ui.avisoAjustes);
  notice('', ui.avisoVersion);
  notice('', ui.avisoGuia);
  notice('', ui.avisoSalir);
}

let shownAlarms = '';
function showAlarms(texts) {
  if (shownAlarms === texts.join('\n')) return;
  shownAlarms = texts.join('\n');
  ui.alarmas.replaceChildren();
  for (const text of texts) {
    const item = document.createElement('li');
    item.textContent = text;
    ui.alarmas.append(item);
  }
}

function size(value) {
  const gib = value >= 2 ** 30;
  return (value / (gib ? 2 ** 30 : 2 ** 20)).toLocaleString('es', {maximumFractionDigits: 2})
    + (gib ? ' GiB' : ' MiB');
}

function percent(used, total) {
  return total && used != null ? Math.round(100 * used / total) : null;
}

function metric(id, used, total) {
  ui[id].textContent = total ? percent(used, total) + ' %' : 'Sin datos';
  ui[id + 'Detalle'].textContent = total ? size(used) + ' de ' + size(total) : '';
}

function processor(sample) {
  const last = previous;
  previous = sample;
  if (!sample) return 'Sin datos';
  if (!last) return 'Midiendo…';
  const elapsed = sample.total - last.total;
  const idle = sample.idle - last.idle;
  if (elapsed <= 0 || idle < 0 || idle > elapsed) return 'Sin datos';
  return Math.round(100 * (elapsed - idle) / elapsed) + ' %';
}

function swapUsage(sample) {
  if (!sample) return 'Sin datos';
  if (sample.total_bytes === 0) return 'Inactiva';
  const used = sample.used_bytes ?? sample.total_bytes - sample.available_bytes;
  return size(used) + ' de ' + size(sample.total_bytes);
}

const bands = ['salud', 'enlace', 'unidades', 'tareas'];
const labels = {active: 'Activo', inactive: 'Inactivo', stopped: 'Parado por ti',
  failed: 'Fallo', unknown: 'Sin datos'};
// Nombre para la familia y consecuencia de que la unidad no funcione.
const names = {
  'confitura.service': ['Panel Confitura', 'Este panel puede dejar de responder.'],
  'ssh.service': ['Acceso remoto (SSH)', 'No podrás entrar en la Raspberry por SSH.'],
  'smbd.service': ['Carpetas compartidas (Samba)', 'No podrás abrir las carpetas desde otros equipos.'],
  'plexmediaserver.service': ['Plex', 'No podrás ver tu biblioteca en Plex.'],
  'transmission-daemon.service': ['Transmission', 'Sus descargas están detenidas.'],
  'amule-daemon.service': ['aMule', 'Sus descargas están detenidas.'],
  'sonarr.service': ['Sonarr', 'No buscará episodios nuevos.'],
  'radarr.service': ['Radarr', 'No buscará películas nuevas.'],
  'confitura-trash.timer': ['Limpieza de la papelera', 'La papelera no se vaciará sola y ocupará cada vez más.'],
  'apt-daily.timer': ['Búsqueda de actualizaciones', 'La Raspberry no comprobará si hay actualizaciones.'],
  'apt-daily-upgrade.timer': ['Instalación de actualizaciones', 'Las actualizaciones automáticas no se instalarán.']
};
const DISK_WARN = 85;
const DISK_URGENT = 95;
const MEMORY_WARN = 90;
const MEMORY_SECONDS = 60;
let networkSample;

function band(index, status, message) {
  ui['b' + (index + 1)].className = status;
  const target = ui[bands[index]];
  target.className = status;
  target.textContent = message;
}

function row(parent, ...values) {
  const table = parent === ui.historial;
  const line = document.createElement(table ? 'tr' : 'div');
  values.forEach((value, i) => {
    const cell = document.createElement(table ? 'td' : i ? 'dd' : 'dt');
    cell.textContent = value;
    line.append(cell);
  });
  parent.append(line);
  return line;
}

function rate(bytes, seconds) {
  const kib = bytes / seconds / 1024;
  return kib >= 1024 ? (kib / 1024).toFixed(1) + ' MiB/s' : kib.toFixed(1) + ' KiB/s';
}

function network({interfaces, sample_seconds: time}) {
  const last = networkSample;
  networkSample = {interfaces, time};
  ui.interfaces.replaceChildren();
  if (!interfaces?.length) {
    const text = interfaces ? 'Sin interfaces externas' : 'Sin datos';
    row(ui.interfaces, 'Enlace', text);
    return band(1, interfaces ? 'warn' : 'unknown', text);
  }
  let online = 0;
  for (const link of interfaces) {
    const prior = last?.interfaces?.find(x => x.index === link.index && x.name === link.name);
    const dt = time - last?.time;
    let traffic = 'Midiendo…';
    if (link.rx == null || link.tx == null) traffic = 'Sin contadores';
    else if (prior?.up && dt > 0 && prior.rx != null && prior.tx != null &&
             link.rx >= prior.rx && link.tx >= prior.tx) {
      traffic = 'Entrada ' + rate(link.rx - prior.rx, dt) + '\nSalida ' + rate(link.tx - prior.tx, dt);
    }
    if (link.up && link.addresses.length) online++;
    row(ui.interfaces, link.name, (link.up ? 'Con enlace' : 'Desconectada') + '\n' +
      (link.addresses.join('\n') || 'Sin dirección') + (link.up ? '\n' + traffic : ''));
  }
  band(1, online ? 'ok' : 'warn', online ? online + ' con enlace e IP' : 'Sin enlace con IP');
}

function units(services, timers) {
  const list = timers ? ui.temporizadores : ui.servicios;
  list.replaceChildren();
  const entries = Object.entries(services || {}).filter(([name]) => name.endsWith(timers ? '.timer' : '.service'));
  const down = [];
  for (const [name, state] of entries) {
    const [label, effect] = names[name] || [name, ''];
    const line = row(list, label, labels[state]);
    if (state !== 'failed' && state !== 'inactive') continue;
    line.className = 'warn';
    const short = label + (state === 'failed' ? ': ha fallado' : ': no está en marcha');
    down.push({name, short, text: (short + '. ' + effect).trim()});
  }
  const states = entries.map(([, state]) => state);
  const index = timers ? 3 : 2;
  if (!states.length) row(list, 'Estado', 'Sin datos');
  if (down.length) band(index, 'warn', down.length === 1 ? down[0].short : down.length + ' necesitan atención');
  else if (!states.length || states.includes('unknown')) band(index, 'unknown', 'Sin datos completos');
  else band(index, 'ok', (timers ? 'APT · ' : '') + states.filter(s => s === 'active').length +
    ' activos' + (states.includes('stopped') ? ' · con paradas solicitadas' : ''));
  return down;
}

function check(id, value, alarm) {
  ui[id].textContent = value == null ? 'Sin datos' : value ? 'Alerta' : 'Sin alerta';
  ui[id].className = value ? 'warn' : '';
  return value ? [alarm] : [];
}

function memoryLow(used, time) {
  if (used == null || used < MEMORY_WARN || time == null) {
    lowMemorySince = null;
    return used == null ? null : false;
  }
  lowMemorySince ??= time;
  return time - lowMemorySince >= MEMORY_SECONDS;
}

function diagnose(data) {
  ui.diagnostico.hidden = false;
  const degrees = data.temperature_c;
  const heat = degrees == null ? null : degrees >= 80;
  const {undervoltage, thermal_limit} = data.alerts || {};
  const disk = percent(data.root_disk?.used_bytes, data.root_disk?.total_bytes);
  const full = disk == null ? null : disk >= DISK_WARN;
  const memory = percent(data.memory?.total_bytes - data.memory?.available_bytes, data.memory?.total_bytes);
  const low = memoryLow(memory, data.sample_seconds);
  const alarms = [
    ...check('espacio', full, disk >= DISK_URGENT
      ? {short: 'Disco casi lleno (' + disk + ' %)',
        text: 'El disco del sistema está casi lleno (' + disk + ' %). Libera espacio cuanto antes: las aplicaciones pueden dejar de funcionar.'}
      : {short: 'Queda poco espacio (' + disk + ' %)',
        text: 'Queda poco espacio en el disco del sistema (' + disk + ' % ocupado). Borra o mueve archivos que no necesites.'}),
    ...check('memoria', low, {short: 'Memoria casi agotada (' + memory + ' %)',
      text: 'La memoria lleva más de un minuto casi agotada (' + memory + ' %). La Raspberry puede ir lenta. Cierra alguna aplicación que no uses.'}),
    ...check('calor', heat, {short: 'Temperatura alta',
      text: 'La Raspberry está muy caliente (' + degrees?.toLocaleString('es') + ' °C). Despeja la ventilación y comprueba el ventilador, si tiene.'}),
    ...check('tension', undervoltage, {short: 'Recibe poca corriente',
      text: 'La Raspberry recibe poca corriente. Usa el cargador oficial y revisa el cable.'}),
    ...check('limite', thermal_limit, {short: 'Más lenta por el calor',
      text: 'La Raspberry ha bajado su velocidad para no calentarse más. Mejora la ventilación.'})
  ];
  // El kernel actual de Raspberry Pi OS no publica este dato. Su falta no deja el sistema sin
  // diagnóstico: el calor se sigue vigilando con la temperatura.
  if (thermal_limit == null) ui.limite.textContent = 'No disponible';
  ui.disco.className = full ? 'warn' : '';
  ui.ram.className = low ? 'warn' : '';
  if (alarms.length) band(0, 'warn', alarms.length === 1 ? alarms[0].short : alarms.length + ' avisos');
  else if ([full, low, heat, undervoltage].some(v => v == null)) band(0, 'unknown', 'Sin datos completos');
  else band(0, 'ok', 'Sin alertas');
  network(data);
  if (ui.enlace.className === 'warn') {
    alarms.push({short: 'Red: ' + ui.enlace.textContent,
      text: 'La Raspberry no detecta conexión con tu red. Revisa el cable o el wifi.'});
  }
  const down = [...units(data.services, false), ...units(data.services, true)];
  alarms.push(...down);
  const patches = patchHealth(data.patches);
  if (patches) {
    alarms.push(patches);
    band(3, 'warn', ui.tareas.className === 'warn' ? 'Varias tareas necesitan atención' : patches.short);
  }
  const copies = copyHealth(data.backup);
  if (copies) {
    alarms.push(copies);
    band(3, 'warn', ui.tareas.className === 'warn' ? 'Varias tareas necesitan atención' : copies.short);
  }
  const texts = alarms.map(alarm => alarm.text);
  if (down.length) {
    texts.push('Si no lo has parado tú, prueba a reiniciar la Raspberry. Si sigue igual, pide ayuda e indica: ' +
      down.map(unit => unit.name).join(', ') + '.');
  }
  showAlarms(texts);
  row(ui.historial, new Date().toLocaleTimeString('es'), ui.cpu.textContent, ui.ram.textContent,
    ui.temperatura.textContent, alarms.map(alarm => alarm.short).join(' · ') ||
      (bands.some(id => ui[id].className === 'unknown') ? 'Datos parciales' : '—'));
  if (ui.historial.childElementCount > 60) ui.historial.firstElementChild.remove();
}

function patchHealth(patches) {
  if (!patches || patches.enabled == null) return null;
  const line = value => row(ui.temporizadores, 'Parches automáticos', value);
  if (patches.reboot) {
    line('Falta reiniciar').className = 'warn';
    return {short: 'Falta reiniciar', text: 'Hay actualizaciones instaladas que no se aplican hasta reiniciar la Raspberry.'};
  }
  if (!patches.enabled) {
    line('Desactivados').className = 'warn';
    return {short: 'Parches desactivados', text: 'La Raspberry no instala sola los parches de seguridad. Si no lo has decidido tú, repite el instalador de Confitura.'};
  }
  if (patches.late) {
    line('Atrasados').className = 'warn';
    return {short: 'Parches atrasados', text: 'Hace más de tres días que no se buscan parches de seguridad. Comprueba la conexión a internet.'};
  }
  line(patches.last == null ? 'Activados, aún sin ejecutar' : 'Al día');
  return null;
}

// La copia solo avisa si está programada. Sin respuesta del ejecutor no se muestra nada.
function copyHealth(backup) {
  if (!backup) return null;
  const line = value => row(ui.temporizadores, 'Copia local', value);
  if (!backup.enabled) {
    line('Desactivada');
    return null;
  }
  const {error} = backup.last;
  if (!backup.late && !error) {
    line('Al día');
    return null;
  }
  line(backup.late ? 'Atrasada' : 'Último intento fallido').className = 'warn';
  return backup.late
    ? {short: 'Copia local atrasada', text: 'Hace más de dos días que no se completa ninguna copia. Revisa «Copias».'}
    : {short: 'Copia local: ha fallado', text: 'La última copia no terminó bien. ' + (failures[error] || 'Revisa «Copias».')};
}

async function refresh() {
  const data = await api('system');
  ui.estado.hidden = ui.salir.hidden = ui.acciones.hidden = false;
  ui.acceso.hidden = true;
  ui.titulo.textContent = data.hostname || 'Nombre sin datos';
  ui.parte.textContent = 'Última lectura · ' + new Date().toLocaleString('es');
  ui.detalle.textContent = 'Estado del servidor · Lectura cada 15 segundos';
  ui.cpu.textContent = processor(data.cpu_times);
  ui.frecuencia.textContent = data.cpu_mhz == null ? 'Frecuencia sin datos' : data.cpu_mhz + ' MHz · CPU 0';
  ui.temperatura.textContent = data.temperature_c == null ? 'Sin datos' : data.temperature_c.toLocaleString('es') + ' °C';
  ui.modelo.textContent = data.model || 'Sin datos';
  ui.revision.textContent = data.revision || 'Sin datos';
  ui.sistema.textContent = data.os || 'Sin datos';
  ui.kernel.textContent = data.kernel || 'Sin datos';
  ui.swap.textContent = swapUsage(data.swap);
  ui.zram.textContent = swapUsage(data.zram);
  const t = data.uptime_seconds;
  ui.tiempo.textContent = t == null ? 'Sin datos' :
    Math.floor(t / 86400) + ' d ' + Math.floor(t / 3600 % 24) + ' h ' + Math.floor(t / 60 % 60) + ' min';
  metric('ram', data.memory?.total_bytes - data.memory?.available_bytes, data.memory?.total_bytes);
  metric('disco', data.root_disk?.used_bytes, data.root_disk?.total_bytes);
  diagnose(data);
  if (jobId) await followJob();
  if (copyJobId) await followCopy();
  if (restarted) {
    await readVersion();
    restarted = false;
  }
  if (!wizard) {
    wizard = await api('wizard');
    step = hashStep() || (wizard.done ? null : wizard.step);
    if (step) {
      enterStep();
      showAddress();  // Sin ella, «Atrás» saldría del asistente desde el paso siguiente.
    }
  }
  // Un paso que no terminó de cargar se vuelve a intentar con cada lectura.
  if (step && !stepReady) await loadStep();
}

const knownDisks = new Map();
const types = {sd: 'SD / microSD', mmc: 'MMC', usb: 'USB', nvme: 'NVMe', other: 'Disco'};
const smartLabels = {unknown: 'Sin datos', unsupported: 'No compatible',
  disabled: 'Desactivado', available: 'Datos disponibles'};

const roles = ['library', 'downloads', 'backup'];
let choices = new Map();
let absent = {};
let savedRoles = {};
let pending = null;
let jobId = null;
let formatTarget = null;
let formatting = null;
let formatButtons = [];
const edited = new Set();
const steps = {check: 'Revisando los discos', save: 'Guardando una copia de /etc/fstab',
  unmount: 'Desmontando', protect: 'Preparando las carpetas', write: 'Escribiendo /etc/fstab',
  mount: 'Comprobando y montando los discos. Con discos grandes puede tardar varios minutos',
  format: 'Formateando. No desconectes el disco ni apagues el equipo',
  verify: 'Verificando', restore: 'Recuperando el estado anterior'};
const failures = {
  plan_changed: 'Los discos o /etc/fstab han cambiado desde la vista previa. Vuelve a consultarlos.',
  fstab_unreadable: 'No se puede leer /etc/fstab.',
  save_failed: 'No se ha podido guardar la copia de /etc/fstab.',
  disk_busy: 'El disco está en uso. Cierra lo que lo use y repite el cambio.',
  folder_not_empty: 'La carpeta de destino contiene archivos o es un enlace.',
  folder_failed: 'No se ha podido preparar la carpeta de destino.',
  fstab_unusual: '/etc/fstab es un enlace o no pertenece a root.',
  fstab_changed: 'Otro programa ha modificado /etc/fstab durante el cambio.',
  fstab_failed: 'No se ha podido escribir /etc/fstab.',
  mount_failed: 'No se ha podido montar el disco.',
  volume_has_files: 'El disco tiene archivos fuera de las carpetas Biblioteca y Descargas. Muévelos antes de compartirlo.',
  volume_folder_failed: 'No se han podido preparar las carpetas Biblioteca y Descargas dentro del disco.',
  verify_failed: 'El disco montado no es el esperado.',
  format_expired: 'La confirmación ha caducado. Vuelve a empezar.',
  disk_changed: 'El disco ha cambiado desde la confirmación.',
  confirm_mismatch: 'Los caracteres no coinciden con el número de serie.',
  disk_unreadable: 'No se puede leer el disco.',
  disk_has_content: 'El disco tiene contenido que la vista previa no detectaba.',
  format_failed: 'El formateo ha fallado.',
  backup_not_ready: 'Hacen falta la Biblioteca y el disco de Copias, asignados y conectados. Revísalos en «Almacenamiento».',
  backup_same_disk: 'Copias y Biblioteca están en el mismo volumen. Elige otro disco para Copias.',
  backup_folder: 'La carpeta /media/Backup/Confitura no pertenece a root o es un enlace. Hay que revisarla por SSH.',
  source_empty: 'La Biblioteca está vacía.',
  backup_full: 'Falta espacio en el disco de Copias. Libera espacio o usa un disco mayor. Las copias de los últimos siete días no se retiran aunque conserves menos.',
  copy_partial: 'Algunos archivos no se han podido leer o copiar, y la copia no se ha guardado. El diario de confitura-backup.service indica cuáles.',
  copy_failed: 'La copia no ha terminado. Comprueba que los dos discos están bien conectados.',
  copy_missing: 'Esa copia ya no existe.',
  copy_differs: 'Los archivos restaurados no coinciden con los originales. Uno de los dos discos puede estar fallando.',
  nothing_to_compare: 'Los archivos elegidos han cambiado desde la copia y no se ha podido comprobar.',
  check_failed: 'No se ha podido restaurar la muestra.',
  schedule_failed: 'No se ha podido cambiar la programación.',
  interrupted: 'El cambio se interrumpió, por ejemplo por un corte de luz.'};
const recoveries = {not_needed: 'No se ha cambiado nada.', restored: 'Se ha recuperado el estado anterior.',
  kept: 'Las copias anteriores se conservan.',
  copied: 'La copia está hecha, pero sin comprobar.',
  manual_timer: 'Repite el cambio. Si vuelve a fallar, revisa por SSH: sudo systemctl status confitura-backup-daily.timer',
  repeat: 'El disco ha quedado a medias. Hay que repetir el formateo.',
  manual: 'Hay que revisarlo por SSH. La copia de /etc/fstab está en /var/lib/confitura-executor/storage.'};

function clearPlan() {
  pending = null;
  ui.resumenPlan.textContent = ui.cambios.textContent = '';
  ui.cambios.hidden = ui.aplicar.hidden = true;
}

function clearFormat() {
  formatTarget = formatting = null;
  ui.formateo.hidden = true;
  ui.confirmar.value = ui.claveFormateo.value = '';
}

const appSteps = {check: 'Revisando el disco', download: 'Descargando los paquetes', install: 'Instalando los paquetes',
  configure: 'Creando la cuenta y la configuración', start: 'Arrancando', verify: 'Comprobando que responde',
  restore: 'Recuperando el estado', stop: 'Deteniendo', update: 'Instalando la nueva versión',
  remove: 'Quitando los paquetes'};
const appInfo = {
  samba: {name: 'Samba', disk: 'Biblioteca', port: 445, secret: 'Contraseña de las carpetas',
    kept: 'Tus archivos, la configuración y la cuenta se conservan.',
    removal: 'Las carpetas dejarán de verse en la red.'},
  transmission: {name: 'Transmission', disk: 'Descargas', port: 9091, secret: 'Contraseña de Transmission',
    kept: 'Tus descargas y la configuración se conservan.',
    removal: 'Las descargas se detendrán.'}};
const appFailures = ({name, disk, port}) => ({
  plan_changed: 'El disco o ' + name + ' han cambiado desde la vista previa. Vuelve a empezar.',
  app_foreign: name + ' ya está instalado por otro medio. Confitura no lo modifica.',
  disk_missing: 'El disco de ' + disk + ' no está montado.',
  account_exists: 'Ya existe en el equipo un usuario llamado «familia» que no es de Confitura.',
  port_busy: 'Otro programa usa ya el puerto ' + port + '.',
  no_space: 'No hay espacio suficiente en el disco del sistema. Hacen falta 300 MB.',
  packages_unavailable: 'No se encuentran los paquetes de ' + name + ' o entran en conflicto con otros instalados. Revisa la conexión a Internet.',
  download_failed: 'No se han podido descargar los paquetes. Revisa la conexión a Internet. Si el equipo se está actualizando, espera a que termine.',
  install_failed: 'La instalación de los paquetes no ha terminado.',
  config_failed: 'La configuración de ' + name + ' no es la esperada.',
  account_failed: 'No se ha podido preparar la cuenta.',
  folder_failed: 'No se ha podido preparar la carpeta ' + disk + '.',
  start_failed: name + ' no arranca.',
  save_failed: 'No se ha podido guardar la petición.',
  app_absent: name + ' no está instalado.',
  stop_failed: name + ' no se detiene.',
  update_unavailable: 'No se han podido consultar las actualizaciones. Revisa la conexión a Internet. Si el equipo se está actualizando, espera a que termine.',
  update_failed: 'La actualización de los paquetes no ha terminado.',
  remove_blocked: 'Otro programa instalado necesita ' + name + '. Desinstálalo antes.',
  remove_failed: 'No se ha podido desinstalar.',
  interrupted: 'Se interrumpió, por ejemplo por un corte de luz.'});
const appRecoveries = ({name, disk}) => ({not_needed: 'No se ha cambiado nada.', restored: 'Se ha recuperado el estado anterior.',
  repeat: name + ' ha quedado detenido. Puedes repetir la operación.',
  running: name + ' sigue en marcha.',
  disk: name + ' volverá a arrancar cuando se monte el disco de ' + disk + '.',
  password: name + ' sigue en marcha, pero la contraseña puede ser ya la nueva. Repite el cambio.',
  manual: 'Hay que revisarlo por SSH: sudo journalctl -u confitura-app.service -n 50'});
const appActionsDone = ({name, kept}) => ({
  start: ['Iniciando ' + name, name + ' está en marcha', ''],
  stop: ['Deteniendo ' + name, name + ' está detenido', '\nSeguirá así al reiniciar, hasta que lo inicies.'],
  update: ['Actualizando ' + name, name + ' está actualizado', ''],
  remove: ['Desinstalando ' + name, name + ' está desinstalado', '\n' + kept]});
const isAppJob = job => job.operation.startsWith('app.');

function showAppJob(job) {
  notice('', ui.avisoApps);
  const when = job.finished_at && new Date(job.finished_at * 1000).toLocaleString('es');
  const host = location.hostname;
  const id = job.summary?.app === 'transmission' ? 'transmission' : 'samba';
  const info = appInfo[id];
  const ready = id === 'samba' ? '\nEn Windows abre \\\\' + host + '\\Biblioteca y en Mac smb://' + host + '/Biblioteca'
    : '\nAbre http://' + host + ':9091/ en tu navegador.';
  const [doing, done, detail] = appActionsDone(info)[job.summary?.action] || ['Instalando ' + info.name,
    info.name + ' está listo', ready + '\nEl usuario es familia, con la contraseña que has elegido.'];
  if (jobId) ui.trabajoApps.textContent = doing + ' · ' + (appSteps[job.step] || 'Empezando') +
    '…\nPuede tardar varios minutos. No apagues la Raspberry.';
  else if (job.state === 'succeeded') ui.trabajoApps.textContent = done + ' · ' + when + detail;
  else ui.trabajoApps.textContent = doing + ': ha fallado · ' + when +
    '\n' + (appFailures(info)[job.error] || 'Error interno.') + '\n' + appRecoveries(info)[job.recovery];
}

const settingSteps = {check: 'Revisando', zone: 'Cambiando la zona horaria', hosts: 'Cambiando el nombre',
  name: 'Cambiando el nombre', verify: 'Verificando', restore: 'Recuperando los ajustes anteriores'};
const settingFailures = {
  zone_failed: 'No se ha podido cambiar la zona horaria.',
  hosts_failed: 'No se ha podido cambiar /etc/hosts.',
  name_failed: 'No se ha podido cambiar el nombre.'};
const settingRecoveries = {restored: 'Se han recuperado los ajustes anteriores.',
  not_needed: 'No se ha cambiado nada.', manual: 'Los ajustes pueden haber quedado a medias. Repite el cambio.'};
const isSettingsJob = job => job.operation === 'system.settings';

function showSettingsJob(job) {
  notice('', ui.avisoAjustes);
  const when = job.finished_at && new Date(job.finished_at * 1000).toLocaleString('es');
  if (jobId) ui.trabajoAjustes.textContent = (settingSteps[job.step] || 'Empezando') + '…';
  else if (job.state === 'succeeded') ui.trabajoAjustes.textContent = 'Ajustes guardados · ' + when;
  else ui.trabajoAjustes.textContent = 'Los ajustes no se han guardado · ' + when +
    '\n' + (settingFailures[job.error] || 'Error interno.') + '\n' + settingRecoveries[job.recovery];
}

function showJob(job) {
  jobId = job.state === 'running' ? job.id : null;
  if (isAppJob(job)) return showAppJob(job);
  if (isSettingsJob(job)) return showSettingsJob(job);
  if (isVersionJob(job)) return showVersionJob(job);
  notice('', ui.avisoDiscos);
  if (jobId) ui.trabajo.textContent = (steps[job.step] || 'Empezando') + '…';
  else if (job.state === 'succeeded') ui.trabajo.textContent =
    (job.operation === 'storage.format' ? 'Disco formateado' : 'Cambios aplicados') + ' · ' +
    new Date(job.finished_at * 1000).toLocaleString('es');
  else ui.trabajo.textContent = 'El último cambio ha fallado · ' + new Date(job.finished_at * 1000).toLocaleString('es') +
    '\n' + (failures[job.error] || 'Error interno.') + '\n' + recoveries[job.recovery];
}

async function followJob() {
  const {job} = await api('jobs/' + jobId);
  showJob(job);
  if (jobId) return;
  if (job.operation.startsWith('storage.') && job.state === 'succeeded') edited.clear();
  await afterJob(job);
}

async function afterJob(job) {
  if (isSettingsJob(job)) {
    // Tras un fallo se conserva lo escrito para poder repetirlo.
    if (job.state === 'succeeded') await readSettings();
    return;
  }
  if (isVersionJob(job)) return readVersion();
  if (!isAppJob(job)) return readDisks();
  if (ui.catalogo.hidden) return;
  await readCatalog();
  await previewApps();
}

async function applyMounts() {
  if (!pending) return;
  const {job} = await api('storage/apply', pending);
  clearPlan();
  await watchJob(job);
}

async function previewFormat() {
  const id = formatTarget;
  clearFormat();
  const {errors, disk, issued, format_id} = await api('storage/format/plan', {disk: id});
  if (errors.length) {
    notice('No se puede formatear. ' + errors.join(' '), ui.avisoDiscos);
    return;
  }
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  formatting = {disk: id, issued, format_id, request_id: crypto.randomUUID()};
  ui.formateoDisco.textContent = [(types[disk.transport] || disk.transport) + ' · ' + disk.name,
    disk.model || 'Modelo sin datos', size(disk.size_bytes), 'Número de serie ' + disk.serial].join('\n');
  ui.formateoAviso.textContent = (disk.interrupted ? 'Un formateo anterior quedó a medias en este disco.'
    : 'No se reconoce el contenido del disco. Eso no garantiza que no tenga datos: un volumen cifrado o una ' +
      'tabla de particiones borrada dan el mismo resultado.') +
    ' Se borrará todo y no se podrá recuperar. La confirmación caduca a los 5 minutos.';
  ui.formateo.hidden = false;
  ui.confirmar.focus();
}

async function formatDisk() {
  if (!formatting) return;
  const body = {...formatting, confirm: ui.confirmar.value.trim(), password: ui.claveFormateo.value};
  ui.claveFormateo.value = '';
  const {job} = await api('storage/format', body);
  clearFormat();
  await watchJob(job);
}

async function watchJob(job) {
  const own = task;
  showJob(job);
  // Un montaje normal tarda segundos. Si se alarga, lo sigue la lectura periódica.
  for (let i = 0; i < 20 && jobId; i++) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    if (task !== own) return;
    if (jobId) await followJob();
  }
  if (job.state !== 'running') await afterJob(job);
}

function offerVolumes(disks, assigned) {
  savedRoles = assigned;
  choices = new Map();
  for (const disk of disks) {
    for (const v of disk.volumes) {
      if (!v.unavailable) choices.set(v.uuid, {disk: disk.id, label: [v.label || 'Sin etiqueta', v.name,
        v.size_bytes == null ? null : size(v.size_bytes)].filter(Boolean).join(' · ')});
    }
  }
  for (const role of roles) {
    const saved = assigned[role];
    const chosen = edited.has(role) ? ui[role].value : saved?.uuid || '';
    // Sin esta opción, aplicar otro cambio retiraría la función de un disco desconectado.
    absent[role] = saved && !choices.has(saved.uuid) ? saved : null;
    const options = [['', {label: 'Sin asignar'}], ...choices];
    if (absent[role]) options.push([saved.uuid, {label: 'No disponible · ' + saved.uuid}]);
    ui[role].replaceChildren();
    for (const [uuid, {label}] of options) {
      const option = document.createElement('option');
      option.value = uuid;
      option.textContent = label;
      ui[role].append(option);
    }
    ui[role].value = options.some(([uuid]) => uuid === chosen) ? chosen : '';
  }
  ui.sinVolumenes.hidden = choices.size > 0;
  ui.funciones.hidden = false;
}

async function previewMounts() {
  clearPlan();
  const selected = {};
  for (const role of roles) {
    const uuid = ui[role].value;
    if (uuid) selected[role] = {uuid, disk: choices.get(uuid)?.disk || absent[role]?.disk || 'desconectado'};
  }
  const {errors, mounts, changes, plan_id} = await api('storage/plan', {roles: selected});
  if (errors.length) {
    ui.resumenPlan.textContent = 'No se puede preparar el cambio.\n' + errors.join('\n');
    return;
  }
  if (!changes.length && mounts.every(m => m.mounted)) {
    ui.resumenPlan.textContent = 'Sin cambios. Los discos ya están montados.';
    return;
  }
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  pending = {roles: selected, plan_id, request_id: crypto.randomUUID()};
  ui.aplicar.hidden = false;
  if (!changes.length) {
    ui.resumenPlan.textContent = 'Sin cambios en /etc/fstab. Hay discos configurados sin montar.';
    return;
  }
  const folders = mounts.filter(m => m.create).map(m => m.path);
  const shared = mounts.find(m => m.role === 'shared');
  ui.resumenPlan.textContent = 'Vista previa de /etc/fstab. Todavía no se ha aplicado nada.' +
    (shared ? '\nDisco compartido en ' + shared.path + ', con una carpeta para cada función.' : '') +
    (folders.length ? '\nCarpetas que se crearán: ' + folders.join(', ') : '');
  ui.cambios.textContent = changes.join('\n');
  ui.cambios.hidden = false;
}

async function readDisks() {
  ui.lecturaDiscos.textContent = 'Consultando discos…';
  clearPlan();
  clearFormat();
  let disks, assigned;
  try {
    ({disks, assigned} = await api('storage'));
  } finally {
    if (!disks) ui.lecturaDiscos.textContent = 'Consulta fallida. Los datos anteriores pueden estar desactualizados.';
  }
  if (!disks) return;
  ui.discos.replaceChildren();
  formatButtons = [];
  const current = new Set(disks.map(disk => disk.id));
  for (const disk of disks) {
    const card = document.createElement('section');
    const title = document.createElement('h3');
    const list = document.createElement('dl');
    title.textContent = (types[disk.transport] || disk.transport) + ' · ' + disk.name;
    card.append(title, list);
    ui.discos.append(card);
    row(list, 'Capacidad', disk.size_bytes == null ? 'Sin datos' : size(disk.size_bytes));
    row(list, 'Identificador', disk.id || 'Sin identificar');
    if (disk.protected) row(list, 'Protección', disk.system ? 'Disco del sistema' : 'Identificación incompleta');
    row(list, 'SMART', smartLabels[disk.smart] || 'Sin datos');
    for (const v of disk.volumes) {
      const usage = v.used_bytes == null ? 'Uso sin datos' : size(v.used_bytes) + ' en uso';
      row(list, v.name, [v.label, v.filesystem, v.size_bytes == null ? null : size(v.size_bytes),
        v.partuuid && 'PARTUUID ' + v.partuuid, v.uuid && 'UUID ' + v.uuid,
        v.mounts.join(' · ') || 'Sin montar', usage,
        !disk.protected && v.unavailable && 'No asignable · ' + v.unavailable].filter(Boolean).join('\n'));
    }
    if (!disk.volumes.length) row(list, 'Volúmenes', 'Sin detectar');
    if (!disk.protected && disk.format_problem) row(list, 'Formateo', 'No disponible · ' + disk.format_problem);
    if (!disk.format_problem) {
      const button = document.createElement('button');
      button.className = 'btn sec';
      button.textContent = 'Formatear ' + disk.name + '…';
      button.onclick = () => run(() => {
        formatTarget = disk.id;
        return previewFormat();
      }, 'revisarFormateo');
      card.append(button);
      formatButtons.push(button);
    }
    if (disk.id) {
      knownDisks.delete(disk.id);
      knownDisks.set(disk.id, title.textContent);
      if (knownDisks.size > 64) knownDisks.delete(knownDisks.keys().next().value);
    }
  }
  // Una consulta incompleta no demuestra que haya desaparecido un disco.
  if (!current.has(null)) {
    for (const [id, label] of knownDisks) {
      if (current.has(id)) continue;
      const note = document.createElement('p');
      note.textContent = 'Desconectado · ' + label + ' · ' + id;
      ui.discos.append(note);
    }
  }
  offerVolumes(disks, assigned);
  ui.lecturaDiscos.textContent = new Date().toLocaleTimeString('es') + ' · Discos detectados · ' + disks.length;
  if (jobId) return;
  let jobs;
  try {
    ({jobs} = await api('jobs'));
  } catch (error) {
    if (error.message !== '503') throw error;
    ui.trabajo.textContent = 'El ejecutor no responde. Se pueden consultar los discos, pero no aplicar cambios.';
    return;
  }
  const last = jobs.find(job => ['storage.apply', 'storage.format'].includes(job.operation));
  if (last) showJob(last);
  else ui.trabajo.textContent = '';
}

// Copias locales. Una copia puede durar horas: la sigue la lectura periódica.
let copyJobId = null;
let copyRequest = null;
let lastCopy = null;
const copySteps = {check: 'Revisando los discos', schedule: 'Cambiando la programación',
  copy: 'Copiando. La primera vez puede tardar horas. Puedes cerrar esta página',
  restore_test: 'Restaurando una muestra para comprobar la copia'};
const copyResults = {'backup.configure': 'Programación guardada', 'backup.run': 'Copia terminada y comprobada',
  'backup.check': 'La muestra restaurada coincide con los originales'};

function clearCopies() {
  copyJobId = copyRequest = lastCopy = null;
  ui.copias.hidden = true;
  ui.estadoCopias.replaceChildren();
  ui.listaCopias.replaceChildren();
  ui.trabajoCopias.textContent = '';
}

function when(seconds) {
  return new Date(seconds * 1000).toLocaleString('es');
}

function lockCopies() {
  ui.guardarCopias.disabled = ui.copiarAhora.disabled = Boolean(copyJobId);
  ui.comprobarCopia.disabled = Boolean(copyJobId) || !lastCopy;
}

function showCopyJob(job) {
  copyJobId = job.state === 'running' ? job.id : null;
  if (copyJobId) ui.trabajoCopias.textContent = (copySteps[job.step] || 'Empezando') + '…';
  else if (job.state === 'succeeded') ui.trabajoCopias.textContent = copyResults[job.operation] + ' · ' + when(job.finished_at);
  else ui.trabajoCopias.textContent = 'La última operación ha fallado · ' + when(job.finished_at) + '\n' +
    (failures[job.error] || 'Error interno.') + ' ' + (recoveries[job.recovery] || '');
  lockCopies();
}

async function followCopy() {
  const {job} = await api('jobs/' + copyJobId);
  showCopyJob(job);
  if (!copyJobId) await readCopies();
}

function copyState(copy) {
  if (copy.differs) return 'No coincide con los originales · ' + when(copy.differs);
  if (!copy.checked) return 'Sin comprobar';
  return 'Comprobada · ' + copy.checked.files + (copy.checked.files === 1 ? ' archivo restaurado' : ' archivos restaurados') +
    '\n' + when(copy.checked.at);
}

async function readCopies() {
  const data = await api('backup');
  copyRequest = null;
  ui.estadoCopias.replaceChildren();
  ui.listaCopias.replaceChildren();
  row(ui.estadoCopias, 'Copia diaria', data.enabled ? 'A las ' + data.hour : 'Desactivada');
  if (data.problem) row(ui.estadoCopias, 'Discos', failures[data.problem]).className = 'warn';
  row(ui.estadoCopias, 'Destino', data.path);
  if (data.free_bytes != null) row(ui.estadoCopias, 'Espacio libre', size(data.free_bytes));
  row(ui.estadoCopias, 'Última copia', data.last.ok ? when(data.last.ok) : 'Ninguna');
  if (data.last.error) {
    row(ui.estadoCopias, 'Último intento', 'Fallido · ' + when(data.last.at) + '\n' +
      (failures[data.last.error] || 'Error interno.')).className = 'warn';
  }
  for (const copy of data.copies) {
    const line = row(ui.listaCopias, copy.finished ? when(copy.finished) : copy.id, copyState(copy) +
      (copy.files == null ? '' : '\n' + copy.files.toLocaleString('es') + (copy.files === 1 ? ' archivo · ' : ' archivos · ') + size(copy.bytes)));
    if (copy.differs) line.className = 'warn';
  }
  if (!data.copies.length) row(ui.listaCopias, 'Copias', data.problem ? 'Sin datos' : 'Ninguna todavía');
  lastCopy = data.copies[0]?.id || null;
  ui.copiaDiaria.checked = data.enabled;
  ui.conservar.value = data.keep;
  ui.copias.hidden = false;
  if (!copyJobId) {
    const {jobs} = await api('jobs');
    const last = jobs.find(job => job.operation.startsWith('backup.'));
    if (last) showCopyJob(last);
  }
  lockCopies();
}

async function changeCopies(action, body) {
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  const key = JSON.stringify([action, body]);
  // Pasado un rato, pulsar otra vez es pedir una copia nueva.
  if (copyRequest?.key !== key || Date.now() - copyRequest.at > 600000) {
    copyRequest = {key, id: crypto.randomUUID(), at: Date.now()};
  }
  const {job} = await api('backup/' + action, {...body, request_id: copyRequest.id});
  copyRequest = null;
  const own = task;
  showCopyJob(job);
  for (let i = 0; i < 5 && copyJobId; i++) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    if (task !== own) return;
    if (copyJobId) await followCopy();
  }
  if (job.state !== 'running') await readCopies();
}

// Selección de aplicaciones. El servidor calcula qué falta: aquí solo se elige.
let profiles = [];
let appBoxes = new Map();
let profileBoxes = new Map();
let localCopy = null;

let installing = null;
let managing = null;
let installButtons = [];

function clearInstall() {
  installing = null;
  ui.instalacion.hidden = ui.retirada.hidden = true;
  ui.claveApp.value = ui.repetirApp.value = '';
}

function clearAppPlan() {
  clearInstall();
  managing = null;
  installButtons = [];
  ui.resumenApps.textContent = '';
  ui.planApps.hidden = true;
  ui.planApps.replaceChildren();
}

function clearCatalog() {
  clearAppPlan();
  notice('', ui.avisoApps);
  ui.catalogo.hidden = true;
  ui.trabajoApps.textContent = '';
  appBoxes = new Map();
  profileBoxes = new Map();
  localCopy = null;
  ui.perfiles.replaceChildren();
  ui.listaApps.replaceChildren();
}

function option(parent, type, name, text) {
  const label = document.createElement('label');
  const input = document.createElement('input');
  const title = document.createElement('span');
  const detail = document.createElement('small');
  input.type = type;
  if (type === 'radio') input.name = 'perfil';
  input.checked = false;
  title.textContent = name;
  detail.textContent = text;
  label.append(input, title, detail);
  parent.append(label);
  return input;
}

function chosenApps() {
  return [...appBoxes].filter(([, box]) => box.checked).map(([id]) => id);
}

// Una selección ajustada a mano deja de ser la del perfil.
function selectionChanged() {
  clearAppPlan();
  notice('', ui.avisoApps);
  const chosen = chosenApps();
  for (const profile of profiles) {
    profileBoxes.get(profile.id).checked = profile.backup === localCopy.checked &&
      profile.apps.length === chosen.length && profile.apps.every(id => chosen.includes(id));
  }
}

async function readCatalog() {
  const data = await api('catalog');
  // La primera vez se parte de lo que se eligió en el asistente.
  const chosen = localCopy ? chosenApps() : wizard?.apps || [];
  const copy = localCopy ? localCopy.checked : Boolean(wizard?.backup);
  clearCatalog();
  profiles = data.profiles;
  for (const profile of profiles) {
    const box = option(ui.perfiles, 'radio', profile.name, profile.summary);
    profileBoxes.set(profile.id, box);
    box.onchange = () => {
      for (const [id, app] of appBoxes) app.checked = profile.apps.includes(id);
      localCopy.checked = profile.backup;
      selectionChanged();
    };
  }
  const group = title => {
    const heading = document.createElement('h3');
    const list = document.createElement('div');
    heading.textContent = title;
    list.className = 'casillas';
    ui.listaApps.append(heading, list);
    return list;
  };
  for (const category of data.categories) {
    const list = group(category);
    for (const app of data.apps.filter(item => item.category === category)) {
      const box = option(list, 'checkbox', app.name + (app.installed ? ' · Instalada' : ''),
        [app.summary + '.', app.note].filter(Boolean).join(' '));
      box.checked = chosen.includes(app.id);
      box.onchange = selectionChanged;
      appBoxes.set(app.id, box);
    }
  }
  localCopy = option(group('Copias'), 'checkbox', 'Copia local diaria', 'Guarda copias en el disco de la función Copias.');
  localCopy.checked = copy;
  localCopy.onchange = selectionChanged;
  selectionChanged();
  ui.catalogo.hidden = false;
  let jobs;
  try {
    ({jobs} = await api('jobs'));
  } catch (error) {
    if (error.message !== '503') throw error;
    ui.trabajoApps.textContent = 'El ejecutor no responde. Se puede consultar el catálogo, pero no instalar.';
    return;
  }
  const last = jobs.find(isAppJob);
  // Con otro trabajo en marcha se sigue ese, no el último de aplicaciones.
  if (last && (!jobId || last.id === jobId)) showJob(last);
}

const passwordRule = /^[!-~][ -~]{8,62}[!-~]$/;

async function previewInstall(id) {
  clearInstall();
  const {errors, warnings, plan_id, ...app} = await api('apps/plan', {app: id});
  if (errors.length) {
    notice(errors.join(' '), ui.avisoApps);
    return;
  }
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  installing = {app: id, plan_id, request_id: crypto.randomUUID()};
  ui.instalacionTitulo.textContent = app.installed ? 'Cambiar la contraseña de ' + app.name : 'Instalar ' + app.name;
  const reconnect = app.installed ? '\nSe cerrarán las conexiones abiertas.' : '';
  ui.instalacionDetalle.textContent = (id === 'samba'
    ? 'Se compartirá ' + app.share + ' (' + app.path + ') con el usuario ' + app.user +
      '.\nSolo se podrá abrir desde tu red y con contraseña. Las copias no se comparten.' +
      '\nLo que se borre desde la red se guarda 30 días en la carpeta «Papelera de Confitura».'
    : 'Se descargará en ' + app.path + '. La interfaz web, en el puerto ' + app.port + ', pedirá el usuario ' + app.user +
      '.\nSolo se podrá abrir desde tu red. La contraseña viaja sin cifrar: no la uses en otro sitio.' +
      '\nEsas descargas todavía no se ven desde las carpetas compartidas.') + reconnect;
  ui.claveEtiqueta.textContent = appInfo[id].secret;
  ui.instalacionAviso.textContent = warnings.join('\n');
  ui.instalarApp.textContent = app.installed ? 'Cambiar contraseña' : 'Instalar ' + app.name;
  ui.instalacion.hidden = false;
  ui.claveApp.focus();
}

async function installApp() {
  if (!installing) return;
  const password = ui.claveApp.value;
  if (password !== ui.repetirApp.value) {
    notice('Las contraseñas no coinciden.', ui.avisoApps);
    return;
  }
  if (!passwordRule.test(password)) {
    notice('Usa de 10 a 64 caracteres, sin tildes ni eñes y sin espacios al principio ni al final.', ui.avisoApps);
    return;
  }
  const {sent, ...request} = installing;
  // Con otra contraseña es otra petición: el trabajo anterior terminaría bien con la primera.
  if (sent !== undefined && sent !== password) request.request_id = crypto.randomUUID();
  installing = {...request, sent: password};
  const {job} = await api('apps/install', {...request, password});
  clearInstall();
  await watchJob(job);
}

// Repetir la misma acción tras un corte de red devuelve el mismo trabajo.
async function manageApp(app, action) {
  if (managing?.app !== app || managing.action !== action) managing = {app, action, request_id: crypto.randomUUID()};
  const {job} = await api('apps/manage', managing);
  managing = null;
  clearInstall();
  await watchJob(job);
}

const roleStates = {ready: 'Asignado', missing: 'Sin asignar. Elígelo en «Almacenamiento»',
  disconnected: 'Asignado, pero no está conectado', unknown: 'No se han podido consultar los discos'};

async function previewApps() {
  clearAppPlan();
  const {apps, roles, kept, backup} = await api('catalog/plan', {apps: chosenApps(), backup: localCopy.checked});
  const fresh = apps.filter(app => !app.installed);
  const added = apps.filter(app => app.required_by.length);
  const later = fresh.filter(app => !app.status);
  ui.resumenApps.textContent = [
    'Vista previa. No se ha cambiado nada.',
    fresh.length ? 'Se instalarían: ' + fresh.map(app => app.name).join(', ')
      : apps.length ? 'Ya está todo instalado.' : 'Solo Confitura. No se instalaría ninguna aplicación.',
    ...added.map(app => 'Se añade ' + app.name + ' porque hace falta para ' + app.required_by.join(', ') + '.'),
    later.length && 'Confitura todavía no puede instalar: ' + later.map(app => app.name).join(', ') + '.',
    kept.length && 'Se conservan sin cambios: ' + kept.join(', ') + '. Quitar la marca no desinstala nada.',
    backup && 'La copia local se activa en «Copias».'
  ].filter(Boolean).join('\n');
  const card = title => {
    const section = document.createElement('section');
    const heading = document.createElement('h3');
    const list = document.createElement('dl');
    heading.textContent = title;
    section.append(heading, list);
    ui.planApps.append(section);
    return list;
  };
  if (roles.length) {
    const list = card('Discos necesarios');
    for (const role of roles) {
      const line = row(list, role.name, roleStates[role.state] + '\n' + role.path + '\nPara ' + role.needed_by.join(', '));
      if (role.state !== 'ready') line.className = 'warn';
    }
  }
  for (const app of apps) {
    const list = card(app.name);
    if (app.status === 'foreign') row(list, 'Gestión', 'Instalada por otro medio. Confitura no la modifica');
    else if (app.status) {
      const section = ui.planApps.lastElementChild;
      const add = (text, action) => {
        const button = document.createElement('button');
        button.className = 'btn sec';
        button.type = 'button';
        button.textContent = text;
        button.onclick = action;
        installButtons.push(button);
        section.append(button);
      };
      const manage = action => () => run(() => manageApp(app.id, action), 'gestionar');
      const managed = app.status === 'managed';
      if (managed) {
        row(list, 'Estado', app.running ? 'En marcha' : 'Detenida');
        add(app.running ? 'Detener' : 'Iniciar', manage(app.running ? 'stop' : 'start'));
        add('Actualizar', manage('update'));
      }
      add(managed ? 'Repetir o cambiar contraseña…' : 'Instalar ' + app.name + '…',
        () => run(() => previewInstall(app.id), 'revisarInstalacion'));
      if (managed) {
        add('Desinstalar…', () => {
          clearInstall();
          notice('', ui.avisoApps);
          const info = appInfo[app.id];
          ui.retiradaTitulo.textContent = 'Desinstalar ' + info.name;
          ui.retiradaTexto.textContent = info.removal + ' ' + info.kept + ' Si lo instalas otra vez, tendrás que elegir una contraseña.';
          ui.desinstalar.textContent = 'Desinstalar ' + info.name;
          ui.retirada.hidden = false;
          ui.desinstalar.onclick = manage('remove');
          ui.cancelarRetirada.focus();
        });
      }
    }
    row(list, 'Cambio', app.installed ? 'Ninguno. Ya está instalada' : 'Se instalaría desde ' + app.source);
    if (app.note) row(list, 'Ten en cuenta', app.note);
    if (app.credentials.length) row(list, 'Te pedirá', app.credentials.join('\n'));
    row(list, 'Puerto', String(app.port));
    if (app.roles.length) row(list, 'Usa los discos', app.roles.join(', '));
    row(list, 'Al desinstalar se conserva', [...app.data, app.roles.length && 'Tus archivos en los discos']
      .filter(Boolean).join('\n') || 'Nada que conservar');
  }
  ui.planApps.hidden = !apps.length && !roles.length;
}

// Ajustes del equipo.
let savedSettings = null;
let sentSettings = null;
let zoneOffered = false;

function clearSettings() {
  savedSettings = sentSettings = null;
  zoneOffered = false;
  ui.datosAjustes.hidden = true;
  ui.nombre.value = ui.zona.value = '';
  ui.zona.replaceChildren();
  ui.zonaAyuda.textContent = ui.trabajoAjustes.textContent = '';
}

async function readSettings() {
  const {zones, ...saved} = await api('settings');
  savedSettings = saved;
  ui.zona.replaceChildren();
  for (const zone of zones) {
    const option = document.createElement('option');
    option.value = option.textContent = zone;
    ui.zona.append(option);
  }
  ui.nombre.value = saved.hostname || '';
  ui.zona.value = saved.timezone || '';
  ui.zonaAyuda.textContent = '';
  // En el primer arranque se propone la zona de quien lo está configurando.
  const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (step && !wizard.done && !zoneOffered && local !== saved.timezone && zones.includes(local)) {
    ui.zona.value = local;
    ui.zonaAyuda.textContent = 'Es la de este dispositivo. La Raspberry usa ahora ' + (saved.timezone || 'otra') + '.';
  }
  zoneOffered = true;
  ui.datosAjustes.hidden = false;
}

function settingsChanged() {
  return savedSettings !== null && (ui.nombre.value.trim() !== (savedSettings.hostname || '') ||
    ui.zona.value !== (savedSettings.timezone || ''));
}

async function saveSettings() {
  const hostname = ui.nombre.value.trim();
  const timezone = ui.zona.value;
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  if (sentSettings?.hostname !== hostname || sentSettings.timezone !== timezone) {
    sentSettings = {hostname, timezone, request_id: crypto.randomUUID()};
  }
  const {job} = await api('settings', sentSettings);
  sentSettings = null;
  await watchJob(job);
}

// Versión de Confitura. Al instalar otra, el panel se reinicia y cierra la sesión.
let newVersion = null;
let sentVersion = null;
let updating = false;
let restarted = sessionStorage.getItem('reinicio') !== null;
const versionSteps = {check: 'Revisando', download: 'Descargando', verify: 'Comprobando la firma',
  // Desde aquí el ejecutor se reinicia y no hay más pasos hasta el resultado.
  save: 'Instalando la versión nueva y comprobando que responde'};
const versionFailures = {
  offline: 'No se ha podido consultar si hay versiones nuevas. Comprueba la conexión a internet.',
  no_key: 'Esta copia de Confitura no lleva la clave con la que se comprueban las versiones.',
  not_newer: 'Esa versión no es más nueva que la instalada.',
  unfinished: 'La actualización anterior quedó a medias.',
  no_space: 'No hay espacio suficiente en el disco del sistema. Hacen falta 200 MB libres.',
  download_failed: 'No se ha podido descargar la versión nueva.',
  untrusted: 'La firma del paquete no es válida. No se ha instalado.',
  bad_package: 'El paquete está incompleto o no corresponde a esa versión.',
  busy: 'Hay otra instalación en curso.',
  stop_failed: 'No se ha podido detener Confitura para actualizarla.',
  save_failed: 'No se ha podido guardar una copia de la versión instalada.',
  install_failed: 'La versión nueva no se ha podido instalar.',
  unhealthy: 'La versión nueva no responde.',
  interrupted: 'La actualización se interrumpió, por ejemplo por un corte de luz.'};
const versionRecoveries = {not_needed: 'No se ha cambiado nada.',
  restored: 'Se ha recuperado la versión anterior, con tu configuración.',
  manual: 'Reinicia la Raspberry. Si sigue fallando, repite la instalación por SSH.'};
const isVersionJob = job => job.operation.startsWith('update.');

function clearVersion() {
  newVersion = sentVersion = null;
  updating = false;
  ui.datosVersion.hidden = ui.instalarVersion.hidden = true;
  ui.trabajoVersion.textContent = '';
}

async function readVersion() {
  const {version, enabled, available, size: bytes, checked_at} = await api('update');
  newVersion = available;
  ui.versiones.replaceChildren();
  row(ui.versiones, 'Instalada', version || 'Sin datos');
  row(ui.versiones, 'Última consulta', checked_at ? new Date(checked_at * 1000).toLocaleString('es') : 'Todavía no se ha consultado');
  if (checked_at) row(ui.versiones, 'Disponible', available ? available + ' · ' + size(bytes) : 'Ninguna más nueva');
  ui.versionDetalle.textContent = !enabled ? versionFailures.no_key + ' Para actualizar, repite la instalación por SSH.'
    : available ? 'El panel dejará de responder un momento y tendrás que volver a entrar. Tus ajustes, discos y aplicaciones no cambian. Si algo falla, vuelve la versión anterior.' : '';
  ui.buscarVersion.hidden = !enabled;
  ui.instalarVersion.hidden = !enabled || !available;
  ui.instalarVersion.textContent = 'Actualizar a ' + available;
  ui.datosVersion.hidden = false;
  const {jobs} = await api('jobs');
  const last = jobs.find(isVersionJob);
  if (last && !jobId) showVersionJob(last);
}

function showVersionJob(job) {
  jobId = job.state === 'running' ? job.id : null;
  notice('', ui.avisoVersion);
  const install = job.operation === 'update.install';
  updating = install && jobId !== null;
  // Al volver a entrar, también tras recargar a mano, se muestra el resultado.
  if (updating) sessionStorage.setItem('reinicio', '1');
  else sessionStorage.removeItem('reinicio');
  const when = job.finished_at && new Date(job.finished_at * 1000).toLocaleString('es');
  if (jobId) ui.trabajoVersion.textContent = (install ? versionSteps[job.step] || 'Empezando' : 'Consultando las versiones publicadas') +
    '…' + (install ? '\nNo apagues la Raspberry.' : '');
  else if (job.state === 'succeeded') ui.trabajoVersion.textContent = install
    ? 'Confitura se ha actualizado a ' + job.summary.version + ' · ' + when : '';
  else ui.trabajoVersion.textContent = (install ? 'La actualización ha fallado' : 'La consulta ha fallado') + ' · ' + when +
    '\n' + (versionFailures[job.error] || 'Error interno.') + '\n' + versionRecoveries[job.recovery];
}

async function changeVersion(version) {
  // Repetir la petición tras un corte de red devuelve el mismo trabajo.
  if (!sentVersion || sentVersion.version !== version) sentVersion = {version, request_id: crypto.randomUUID()};
  const {job} = await api(version ? 'update/install' : 'update/check', version ? sentVersion : {request_id: sentVersion.request_id});
  sentVersion = null;
  await watchJob(job);
}

// Asistente de primer arranque: muestra de una en una las secciones del panel. El avance se
// guarda en la Raspberry y cada paso tiene su dirección, para poder recargar o volver atrás.
let wizard = null;
let step = null;
let stepReady = false;
const wizardSteps = {
  ajustes: ['Ajustes', 'Pon nombre a tu servidor y elige su hora. Todos los pasos son opcionales: puedes saltar el asistente y empezar solo con Confitura.'],
  discos: ['Discos', 'Elige qué disco guardará cada cosa. Si todavía no has conectado ninguno, sigue adelante.'],
  aplicaciones: ['Aplicaciones', 'Elige un perfil o marca lo que quieras. Aquí no se instala nada todavía. Sin ninguna marca tendrás solo Confitura.'],
  revision: ['Revisión', 'Comprueba cómo ha quedado todo e instala lo que falte. También puedes hacerlo más tarde desde el panel.']};
const stepIds = Object.keys(wizardSteps);

function hashStep() {
  const [, name] = location.hash.split('#asistente/');
  return stepIds.includes(name) ? name : null;
}

function layout() {
  const on = step !== null;
  ui.guia.hidden = ui.guiaPie.hidden = !on;
  ui.lecturas.hidden = ui.historialCaja.hidden = ui.abrirAsistente.hidden = on;
  ui.confitura.hidden = on;
  ui.ajustes.hidden = on && step !== 'ajustes';
  ui.almacen.hidden = on && step !== 'discos';
  ui.aplicaciones.hidden = on && step !== 'aplicaciones' && step !== 'revision';
  ui.eleccion.hidden = step === 'revision';
  ui.consultarAjustes.hidden = ui.consultarCatalogo.hidden = on;  // El paso ya los consulta.
  ui.repaso.hidden = step !== 'revision';
  ui.seccionCopias.hidden = on;  // El asistente no tiene paso de copias.
}

function enterStep() {
  stepReady = false;
  layout();
  const index = stepIds.indexOf(step);
  ui.guiaTitulo.textContent = 'Paso ' + (index + 1) + ' de ' + stepIds.length + ' · ' + wizardSteps[step][0];
  ui.guiaDetalle.textContent = wizardSteps[step][1];
  ui.anterior.hidden = index === 0;
  ui.siguiente.textContent = index === stepIds.length - 1 ? 'Terminar' : 'Continuar';
  ui.saltar.hidden = index === stepIds.length - 1;
  ui.pasos.replaceChildren();
  for (const id of stepIds) {
    const item = document.createElement('li');
    const link = document.createElement('a');
    link.href = '#asistente/' + id;
    link.textContent = wizardSteps[id][0];
    if (id === step) link.ariaCurrent = 'step';
    item.append(link);
    ui.pasos.append(item);
  }
}

async function saveWizard(done) {
  const next = {step: step || wizard.step, done,
    apps: localCopy ? chosenApps() : wizard.apps, backup: localCopy ? localCopy.checked : wizard.backup};
  if (JSON.stringify(next) !== JSON.stringify({step: wizard.step, done: wizard.done,
    apps: wizard.apps, backup: wizard.backup})) wizard = await api('wizard', next);
}

async function loadStep() {
  await saveWizard(wizard.done);
  if (step === 'ajustes') await readSettings();
  if (step === 'discos') await readDisks();
  if (step === 'aplicaciones' || step === 'revision') await readCatalog();
  if (step === 'revision') await review();
  stepReady = true;
}

async function review() {
  const {hostname, timezone} = await api('settings');
  const {disks, assigned} = await api('storage');
  ui.repasoDatos.replaceChildren();
  row(ui.repasoDatos, 'Nombre', hostname || 'Sin datos');
  row(ui.repasoDatos, 'Zona horaria', timezone || 'Sin datos');
  const connected = new Set((disks || []).flatMap(disk => disk.volumes.map(volume => volume.uuid)));
  for (const [role, name] of [['library', 'Biblioteca'], ['downloads', 'Descargas'], ['backup', 'Copias']]) {
    row(ui.repasoDatos, 'Disco de ' + name, !disks ? roleStates.unknown : !assigned[role] ? 'Sin asignar'
      : connected.has(assigned[role].uuid) ? roleStates.ready : roleStates.disconnected);
  }
  await previewApps();
}

// Cambia de paso con la dirección: así funcionan los botones del navegador.
function navigate() {
  if (ui.estado.hidden || !wizard) return;
  const next = hashStep();
  if (next === step) return;
  if (task && exclusive.includes(task.kind)) return showAddress();
  step = next;
  if (!step) {
    layout();
    return;
  }
  enterStep();
  ui.guiaTitulo.focus();
  return run(loadStep, 'paso');
}

function showAddress() {
  history.replaceState(null, '', step ? '#asistente/' + step : location.pathname);
}

async function advance() {
  if (step === 'ajustes' && settingsChanged()) {
    if (!ui.datosAjustes.reportValidity()) return;
    await run(saveSettings, 'ajustar');
    if (settingsChanged()) {
      if (!jobId) notice('Los ajustes no se han guardado. Corrígelos, o sigue sin cambiarlos eligiendo «Discos» en la lista de pasos.', ui.avisoGuia);
      return;
    }
  }
  if (step === 'discos' && !ui.funciones.hidden && roles.some(role => ui[role].value !== (savedRoles[role]?.uuid || ''))) {
    notice('Has elegido discos sin aplicar el cambio. Pulsa «Ver cambios» y después «Aplicar cambios», o déjalos como estaban.', ui.avisoGuia);
    return;
  }
  const next = stepIds[stepIds.indexOf(step) + 1];
  if (next) location.hash = '#asistente/' + next;
  else await leaveWizard();
}

function leaveWizard() {
  return run(async () => {
    await saveWizard(true);
    step = null;
    layout();
    showAddress();
    ui.titulo.focus();
  }, 'terminar');
}

async function start() {
  const session = await api('auth/session');
  if (session.authenticated) await refresh();
  else {
    showForm(session.setup);
    if (restarted) ui.detalle.textContent = 'Confitura se ha reiniciado. Entra otra vez para ver el resultado de la actualización.';
  }
}

const diskActions = ['discos', 'previsualizar', 'aplicar', 'revisarFormateo', 'formatear'];
const copyActions = ['copias', 'programarCopias', 'copiar', 'comprobar'];
const appActions = ['catalogo', 'revisarApps', 'revisarInstalacion', 'instalar', 'gestionar'];
const settingActions = ['ajustes', 'ajustar'];
const versionActions = ['version', 'buscarVersion', 'instalarVersion'];
const wizardActions = ['paso', 'terminar'];
// Cambios en curso: solo se puede salir.
const exclusive = ['aplicar', 'formatear', 'instalar', 'gestionar', 'ajustar', 'programarCopias', 'copiar', 'comprobar', 'buscarVersion', 'instalarVersion'];

function lockButtons(value) {
  for (const id of ['cancelarFormateo', 'previsualizar', 'consultarDiscos', 'actualizar',
    'consultarCopias', 'guardarCopias', 'copiarAhora', 'comprobarCopia',
    'consultarCatalogo', 'revisarApps', 'instalarApp', 'cancelarInstalacion',
    'desinstalar', 'cancelarRetirada', 'consultarAjustes', 'guardarAjustes', 'abrirAsistente',
    'consultarVersion', 'buscarVersion', 'instalarVersion', 'anterior', 'siguiente', 'saltar']) ui[id].disabled = value;
  for (const button of installButtons) button.disabled = value;
  if (!value) lockCopies();
  for (const button of formatButtons) button.disabled = value;
}

function explain(kind, status) {
  if (kind === 'salir') return 'No se ha podido cerrar la sesión. Puede que siga abierta: vuelve a intentarlo.';
  if (kind === 'entrar') {
    if (status === 401) {
      return setup ? 'El código no coincide. Revísalo y usa el último que haya mostrado la terminal.' : 'Contraseña incorrecta.';
    }
    if (status === 410) return 'El código ha caducado. Para obtener otro, ejecuta por SSH: sudo confitura restablecer';
    if (status === 422) return 'Esa contraseña es demasiado fácil de adivinar. Prueba con varias palabras que no tengan relación entre sí.';
    if (status === 429) return 'Demasiados intentos. Espera un minuto y vuelve a probar.';
    return status ? 'La Raspberry ha respondido con un error. Vuelve a intentarlo.'
      : 'La Raspberry no responde. Comprueba que está encendida y vuelve a intentarlo.';
  }
  if (updating && status !== 409) return 'Confitura se está reiniciando con la versión nueva. Puede tardar un par de minutos. No apagues la Raspberry.';
  if (kind === 'aplicar' && pending) {
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha aplicado nada.';
    return (status ? 'La Raspberry no ha confirmado el cambio.' : 'Se ha perdido la conexión al enviar el cambio.') +
      ' Puedes volver a pulsar «Aplicar cambios»: no se aplicará dos veces.';
  }
  if (kind === 'formatear' && formatting) {
    if (status === 403) return 'Contraseña incorrecta. No se ha formateado nada.';
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha formateado nada.';
    if (status === 429) return 'Demasiados intentos. Espera un minuto y vuelve a probar.';
    return (status ? 'La Raspberry no ha confirmado el formateo.' : 'Se ha perdido la conexión al enviar el formateo.') +
      ' Puedes volver a pulsar «Borrar todo y formatear»: no se hará dos veces.';
  }
  if (kind === 'instalar' && installing) {
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha cambiado nada.';
    if (status === 422) return 'Elige otra contraseña: es demasiado fácil o es la misma que la de Confitura. No se ha cambiado nada.';
    if (status === 429) return 'Demasiados intentos. Espera un minuto y vuelve a probar.';
    return (status ? 'La Raspberry no ha confirmado la instalación.' : 'Se ha perdido la conexión al enviar la instalación.') +
      ' Puedes volver a pulsar el botón: no se hará dos veces.';
  }
  if (kind === 'gestionar' && managing) {
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha cambiado nada.';
    return (status ? 'La Raspberry no ha confirmado el cambio.' : 'Se ha perdido la conexión al enviar el cambio.') +
      ' Puedes volver a pulsar el botón: no se hará dos veces.';
  }
  if (copyActions.includes(kind)) {
    if (copyJobId) return 'No se ha podido comprobar cómo va la copia. Sigue en marcha y se volverá a consultar sola.';
    if (kind === 'copias') {
      return status === 503 ? 'El ejecutor no responde. No se pueden consultar las copias.'
        : status ? 'La Raspberry no ha podido consultar las copias. Vuelve a intentarlo.'
        : 'No hay conexión con la Raspberry. Vuelve a intentarlo.';
    }
    if (status === 409) return 'Hay otro cambio o una instalación en curso. Vuelve a intentarlo cuando termine.';
    return (status ? 'La Raspberry no ha confirmado la petición.' : 'Se ha perdido la conexión al enviar la petición.') +
      ' Puedes volver a pulsar el botón: no se hará dos veces.';
  }
  if (kind === 'ajustar' && sentSettings) {
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha cambiado nada.';
    if (status === 400) return 'Ese nombre no vale. Usa letras sin tilde, números y guiones, sin empezar ni acabar en guion. No puede tener solo números.';
    return (status ? 'La Raspberry no ha confirmado el cambio.' : 'Se ha perdido la conexión al enviar el cambio.') +
      ' Puedes volver a intentarlo: no se hará dos veces.';
  }
  if (versionActions.includes(kind) && sentVersion) {
    if (status === 409) return 'Hay otro cambio o una instalación en curso. No se ha cambiado nada.';
    return (status ? 'La Raspberry no ha confirmado la petición.' : 'Se ha perdido la conexión al enviar la petición.') +
      ' Puedes volver a pulsar el botón: no se hará dos veces.';
  }
  if (exclusive.includes(kind) && jobId) return 'No se ha podido comprobar cómo va el cambio. Se volverá a intentar solo.';
  if (diskActions.includes(kind)) {
    return status ? 'La Raspberry no ha podido completar la consulta de los discos. Vuelve a intentarlo.'
      : 'No hay conexión con la Raspberry. Vuelve a intentarlo.';
  }
  if (appActions.includes(kind)) {
    return status ? 'La Raspberry no ha podido consultar las aplicaciones. Vuelve a intentarlo.'
      : 'No hay conexión con la Raspberry. Vuelve a intentarlo.';
  }
  if (settingActions.includes(kind)) {
    return status ? 'La Raspberry no ha podido leer los ajustes. Vuelve a intentarlo.'
      : 'No hay conexión con la Raspberry. Vuelve a intentarlo.';
  }
  if (versionActions.includes(kind)) {
    return status ? 'La Raspberry no ha podido leer la versión. Vuelve a intentarlo.'
      : 'No hay conexión con la Raspberry. Vuelve a intentarlo.';
  }
  if (kind === 'paso') {
    return (status ? 'La Raspberry no ha podido cargar este paso.' : 'No hay conexión con la Raspberry.') +
      ' Se volverá a intentar solo.';
  }
  if (kind === 'terminar') {
    return (status ? 'La Raspberry no ha podido guardar el avance.' : 'No hay conexión con la Raspberry.') +
      ' Vuelve a intentarlo.';
  }
  if (ui.estado.hidden) {
    return status ? 'La Raspberry responde, pero el panel aún no está listo. Se volverá a intentar solo.'
      : 'No se puede conectar con la Raspberry. Puede estar arrancando: se volverá a intentar solo.';
  }
  return (status ? 'La Raspberry responde, pero no ha podido leer su estado.' : 'No hay conexión con la Raspberry.') +
    ' Los datos no están actualizados. Se volverá a intentar solo.';
}

function failed(kind, status) {
  if (kind === 'entrar' && status === 409) {
    // Otra pestaña ha creado la cuenta, o el servidor se ha reiniciado sin ella.
    showForm(!setup);
    return notice(setup ? 'Todavía no hay ninguna cuenta. Créala con el código de la terminal.'
      : 'La cuenta ya está creada. Inicia sesión con tu contraseña.');
  }
  if (status === 401 && kind !== 'entrar' && kind !== 'salir') {
    if (updating) {
      // El panel nuevo puede traer otra página.
      return location.reload();
    }
    showForm(false);
    return notice('Tu sesión ha caducado.');
  }
  if (kind === 'leer' || kind === 'auto') {
    forget();
    if (!ui.estado.hidden) {
      bands.forEach((_, i) => band(i, 'unknown', status ? 'Sin datos' : 'Sin conexión'));
      showAlarms([]);
    }
    ui.acciones.hidden = false;
  }
  notice(explain(kind, status), kind === 'salir' ? ui.avisoSalir
    : diskActions.includes(kind) ? ui.avisoDiscos
    : copyActions.includes(kind) ? ui.avisoCopias
    : appActions.includes(kind) ? ui.avisoApps
    : settingActions.includes(kind) ? ui.avisoAjustes
    : versionActions.includes(kind) ? ui.avisoVersion
    : wizardActions.includes(kind) ? ui.avisoGuia : ui.aviso);
}

// kind: auto (temporizador), leer (Actualizar), entrar, salir o una de diskActions, copyActions o appActions.
async function run(action, kind) {
  if (task) {
    if (kind === 'auto' || (kind === task.kind && kind !== 'paso') || task.kind === 'entrar' || task.kind === 'salir') return;
    if (exclusive.includes(task.kind) && kind !== 'salir') return;
    task.controller.abort();
  }
  const own = task = {kind, controller: new AbortController()};
  // Quien ya usa el paso no debe perder lo escrito porque se recargue.
  if (![...wizardActions, 'auto', 'leer', 'entrar', 'salir'].includes(kind)) stepReady = true;
  clearTimeout(timer);
  // Solo se desactivan durante un cambio: hacerlo en cada lectura quita el foco a quien usa el teclado.
  lockButtons(exclusive.includes(kind));
  enterLabel();
  if (kind === 'entrar') ui.entrar.textContent = 'Comprobando…';
  if (kind === 'leer') ui.actualizar.textContent = 'Actualizando…';
  // La lectura automática no borra los avisos de una acción: puede que aún no se haya leído.
  if (kind !== 'auto') {
    notice('');
    clearActionNotices();
  }
  let retry = false;
  try {
    await action();
    if (task === own) notice('');
  } catch (error) {
    if (task !== own) return;
    retry = own.kind === 'leer' || own.kind === 'auto';
    failed(own.kind, Number(error.message) || 0);
  } finally {
    if (task === own) {
      task = null;
      lockButtons(false);
      enterLabel();
      ui.actualizar.textContent = retry ? 'Reintentar' : 'Actualizar';
      if (!ui.estado.hidden) timer = setTimeout(() => run(refresh, 'auto'), 15000);
      else if (ui.acceso.hidden) timer = setTimeout(() => run(start, 'auto'), 5000);
    }
  }
}

ui.acceso.onsubmit = event => {
  event.preventDefault();
  if (setup && ui.clave.value !== ui.repetir.value) {
    notice('Las dos contraseñas no coinciden. Pulsa «Mostrar contraseña» para revisarlas.');
    ui.repetir.focus();
    return;
  }
  run(async () => {
    const body = {password: ui.clave.value};
    if (setup) body.code = ui.codigo.value;
    await api(setup ? 'auth/setup' : 'auth/login', body);
    ui.acceso.reset();
    reveal(false);
    // La sesión ya está abierta: un fallo a partir de aquí es de lectura.
    ui.acceso.hidden = true;
    ui.titulo.textContent = 'Conectando…';
    ui.detalle.textContent = '';
    task.kind = 'leer';
    await refresh();
  }, 'entrar');
};
ui.mostrar.onclick = () => reveal(ui.clave.type === 'password');
ui.consultarDiscos.onclick = () => run(readDisks, 'discos');
ui.funciones.onsubmit = event => {
  event.preventDefault();
  return run(previewMounts, 'previsualizar');
};
for (const role of roles) {
  ui[role].onchange = () => {
    edited.add(role);
    clearPlan();
    notice('', ui.avisoDiscos);
  };
}
ui.aplicar.onclick = () => run(applyMounts, 'aplicar');
ui.formateo.onsubmit = event => {
  event.preventDefault();
  return run(formatDisk, 'formatear');
};
ui.cancelarFormateo.onclick = () => {
  clearFormat();
  notice('', ui.avisoDiscos);
};
ui.consultarCopias.onclick = () => run(readCopies, 'copias');
ui.ajustesCopias.onsubmit = event => {
  event.preventDefault();
  return run(() => changeCopies('configure', {enabled: ui.copiaDiaria.checked, keep: Number(ui.conservar.value)}), 'programarCopias');
};
ui.copiarAhora.onclick = () => run(() => changeCopies('run', {}), 'copiar');
ui.comprobarCopia.onclick = () => run(() => changeCopies('check', {copy: lastCopy}), 'comprobar');
ui.consultarAjustes.onclick = () => run(readSettings, 'ajustes');
ui.datosAjustes.onsubmit = event => {
  event.preventDefault();
  return run(saveSettings, 'ajustar');
};
// Un reintento automático no debe sustituir lo que se está escribiendo.
ui.nombre.oninput = ui.zona.onchange = () => { stepReady = true; };
ui.abrirAsistente.onclick = () => { location.hash = '#asistente/' + (wizard && !wizard.done ? wizard.step : stepIds[0]); };
ui.anterior.onclick = () => { location.hash = '#asistente/' + stepIds[stepIds.indexOf(step) - 1]; };
ui.siguiente.onclick = advance;
ui.saltar.onclick = leaveWizard;
window.onhashchange = navigate;
ui.consultarCatalogo.onclick = () => run(readCatalog, 'catalogo');
ui.consultarVersion.onclick = () => run(readVersion, 'version');
ui.buscarVersion.onclick = () => run(() => changeVersion(null), 'buscarVersion');
ui.instalarVersion.onclick = () => run(() => changeVersion(newVersion), 'instalarVersion');
ui.instalacion.onsubmit = event => {
  event.preventDefault();
  return run(installApp, 'instalar');
};
ui.cancelarInstalacion.onclick = () => {
  clearInstall();
  notice('', ui.avisoApps);
};
ui.cancelarRetirada.onclick = () => {
  clearInstall();
  notice('', ui.avisoApps);
};
ui.catalogo.onsubmit = event => {
  event.preventDefault();
  return run(previewApps, 'revisarApps');
};
ui.salir.onclick = () => run(async () => {
  await api('auth/logout', {});
  showForm(false);
}, 'salir');
ui.actualizar.onclick = () => run(ui.estado.hidden ? start : refresh, 'leer');
ui.tema.onclick = () => {
  const light = document.documentElement.dataset.theme !== 'light';
  document.documentElement.dataset.theme = light ? 'light' : 'dark';
  ui.tema.textContent = light ? 'Tema oscuro' : 'Tema claro';
};
run(start, 'auto');
