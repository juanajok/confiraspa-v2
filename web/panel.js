'use strict';
const ui = Object.fromEntries([...document.querySelectorAll('[id]')].map(el => [el.id, el]));
let setup = false;
let timer;
let busy = false;
let previous = null;
const fields = ['tiempo', 'ram', 'ramDetalle', 'disco', 'discoDetalle', 'cpu', 'frecuencia',
  'temperatura', 'modelo', 'revision', 'sistema', 'kernel', 'swap', 'zram'];

async function api(path, body) {
  const options = {signal: AbortSignal.timeout(10000)};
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
  ui.estado.hidden = ui.salir.hidden = ui.acciones.hidden = true;
  ui.acceso.hidden = false;
  ui.alta.hidden = !first;
  ui.codigo.required = first;
  ui.clave.autocomplete = first ? 'new-password' : 'current-password';
  ui.parte.textContent = 'Horizonte · Panel local';
  ui.titulo.textContent = first ? 'Empareja tu Raspberry Pi' : 'Inicia sesión';
  ui.detalle.textContent = first
    ? 'El código caduca en 15 minutos. Elige una contraseña de al menos 12 caracteres.'
    : 'Usa la contraseña de administración de Confitura.';
  ui.entrar.textContent = first ? 'Crear cuenta y entrar' : 'Entrar';
  previous = null;
  knownDisks.clear();
  ui.discos.replaceChildren();
  ui.lecturaDiscos.textContent = '';
  ui.funciones.hidden = true;
  clearPlan();
  clearFormat();
  edited.clear();
  jobId = null;
  ui.trabajo.textContent = '';
  for (const role of roles) {
    ui[role].replaceChildren();
    ui[role].value = '';
  }
  networkSample = null;
  ui.diagnostico.hidden = true;
  bands.forEach((_, i) => band(i, '', ''));
  for (const id of ['historial', 'interfaces', 'servicios', 'temporizadores']) ui[id].replaceChildren();
  for (const id of [...fields, 'alarmas', 'calor', 'tension', 'limite']) ui[id].textContent = '';
}

function size(value) {
  const gib = value >= 2 ** 30;
  return (value / (gib ? 2 ** 30 : 2 ** 20)).toLocaleString('es', {maximumFractionDigits: 2})
    + (gib ? ' GiB' : ' MiB');
}

function metric(id, used, total) {
  ui[id].textContent = total ? Math.round(100 * used / total) + ' %' : 'Sin datos';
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
  for (const [name, state] of entries) row(list, name, labels[state]);
  const states = entries.map(([, state]) => state);
  const index = timers ? 3 : 2;
  if (!states.length) row(list, 'Estado', 'Sin datos');
  if (states.includes('failed')) band(index, 'warn', 'Fallo en systemd');
  else if (states.includes('inactive')) band(index, 'warn', 'Hay unidades inactivas');
  else if (!states.length || states.includes('unknown')) band(index, 'unknown', 'Sin datos completos');
  else band(index, 'ok', (timers ? 'APT · ' : '') + states.filter(s => s === 'active').length +
    ' activos' + (states.includes('stopped') ? ' · con paradas solicitadas' : ''));
}

function diagnose(data) {
  ui.diagnostico.hidden = false;
  const heat = data.temperature_c == null ? null : data.temperature_c >= 80;
  const {undervoltage, thermal_limit} = data.alerts || {};
  const alarms = [];
  for (const [id, value, warning] of [['calor', heat, 'Temperatura de 80 °C o más'],
    ['tension', undervoltage, 'Baja tensión'], ['limite', thermal_limit, 'Frecuencia limitada por calor']]) {
    ui[id].textContent = value == null ? 'Sin datos' : value ? 'Alerta' : 'Sin alerta';
    if (value) alarms.push(warning);
  }
  ui.alarmas.textContent = alarms.join(' · ');
  const missing = [heat, undervoltage, thermal_limit].some(v => v == null);
  if (alarms.length) band(0, 'warn', 'Revisar sensores');
  else if (missing) band(0, 'unknown', 'Sin datos completos');
  else band(0, 'ok', 'Sensores sin alertas');
  network(data);
  units(data.services, false);
  units(data.services, true);
  for (const id of bands.slice(1)) {
    if (ui[id].className === 'warn') alarms.push(({enlace: 'Red', unidades: 'Servicios', tareas: 'APT'})[id] + ' · ' + ui[id].textContent);
  }
  row(ui.historial, new Date().toLocaleTimeString('es'), ui.cpu.textContent, ui.ram.textContent,
    ui.temperatura.textContent, alarms.join(' · ') || (bands.some(id => ui[id].className === 'unknown') ? 'Datos parciales' : '—'));
  if (ui.historial.childElementCount > 60) ui.historial.firstElementChild.remove();
}

async function refresh() {
  const data = await api('system');
  ui.estado.hidden = ui.salir.hidden = ui.acciones.hidden = false;
  ui.acceso.hidden = true;
  ui.actualizar.textContent = 'Actualizar';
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
}

const knownDisks = new Map();
const types = {sd: 'SD / microSD', mmc: 'MMC', usb: 'USB', nvme: 'NVMe', other: 'Disco'};
const smartLabels = {unknown: 'Sin datos', unsupported: 'No compatible',
  disabled: 'Desactivado', available: 'Datos disponibles'};

const roles = ['library', 'downloads', 'backup'];
let choices = new Map();
let absent = {};
let pending = null;
let jobId = null;
let formatTarget = null;
let formatting = null;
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
  interrupted: 'El cambio se interrumpió, por ejemplo por un corte de luz.'};
const recoveries = {not_needed: 'No se ha cambiado nada.', restored: 'Se ha recuperado el estado anterior.',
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

function showJob(job) {
  jobId = job.state === 'running' ? job.id : null;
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
  if (job.state === 'succeeded') edited.clear();
  await readDisks();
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
    ui.trabajo.textContent = 'No se puede formatear.\n' + errors.join('\n');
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
  showJob(job);
  // Un montaje normal tarda segundos. Si se alarga, lo sigue la lectura periódica.
  for (let i = 0; i < 20 && jobId; i++) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    if (jobId) await followJob();
  }
  if (job.state !== 'running') await readDisks();
}

function offerVolumes(disks, assigned) {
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
      button.onclick = () => {
        if (busy) return;
        formatTarget = disk.id;
        return run(previewFormat);
      };
      card.append(button);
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

async function start() {
  const session = await api('auth/session');
  if (session.authenticated) await refresh();
  else showForm(session.setup);
}

function lockButtons(value) {
  for (const id of ['formatear', 'cancelarFormateo', 'aplicar', 'previsualizar', 'consultarDiscos', 'entrar', 'actualizar', 'salir']) ui[id].disabled = value;
}

async function run(action) {
  if (busy) return;
  busy = true;
  clearTimeout(timer);
  lockButtons(true);
  try {
    await action();
    ui.aviso.textContent = '';
  } catch (error) {
    previous = null;
    networkSample = null;
    if (!ui.estado.hidden) {
      bands.forEach((_, i) => band(i, 'unknown', 'Sin conexión'));
      ui.alarmas.textContent = '';
    }
    if (error.message === '401' && [refresh, readDisks, previewMounts, applyMounts, previewFormat, formatDisk].includes(action)) {
      showForm(false);
      ui.aviso.textContent = 'Tu sesión ha caducado.';
    } else if (error.message === '401') {
      ui.aviso.textContent = setup ? 'Código incorrecto o caducado. Repite el instalador para renovarlo.' : 'Contraseña incorrecta.';
    } else if (error.message === '403' && action === formatDisk) {
      ui.aviso.textContent = 'Contraseña incorrecta. No se ha formateado nada.';
    } else if (error.message === '409') {
      ui.aviso.textContent = 'Hay otro cambio o una instalación en curso. No se ha aplicado nada.';
    } else if (error.message === '429') {
      ui.aviso.textContent = 'Demasiados intentos. Espera un minuto.';
    } else {
      ui.aviso.textContent = 'No se pudo completar la petición. Los datos no están actualizados.';
      ui.acciones.hidden = false;
      ui.actualizar.textContent = 'Reintentar';
    }
  } finally {
    busy = false;
    lockButtons(false);
    if (!ui.estado.hidden) timer = setTimeout(() => run(refresh), 15000);
  }
}

ui.acceso.onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const body = {password: ui.clave.value};
    if (setup) body.code = ui.codigo.value.trim();
    await api(setup ? 'auth/setup' : 'auth/login', body);
    ui.acceso.reset();
    await refresh();
  });
};
ui.consultarDiscos.onclick = () => run(readDisks);
ui.funciones.onsubmit = event => {
  event.preventDefault();
  return run(previewMounts);
};
for (const role of roles) {
  ui[role].onchange = () => {
    edited.add(role);
    clearPlan();
  };
}
ui.aplicar.onclick = () => run(applyMounts);
ui.formateo.onsubmit = event => {
  event.preventDefault();
  return run(formatDisk);
};
ui.cancelarFormateo.onclick = clearFormat;
ui.salir.onclick = () => run(async () => {
  await api('auth/logout', {});
  showForm(false);
});
ui.actualizar.onclick = () => run(ui.estado.hidden ? start : refresh);
ui.tema.onclick = () => {
  const light = document.documentElement.dataset.theme !== 'light';
  document.documentElement.dataset.theme = light ? 'light' : 'dark';
  ui.tema.textContent = light ? 'Tema oscuro' : 'Tema claro';
};
run(start);
