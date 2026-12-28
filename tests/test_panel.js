// Ejecuta el controlador de Horizonte con una API simulada y los IDs del HTML real.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../web', file), 'utf8');
function element() {
  return {
    children: [],
    append(...items) { this.children.push(...items); },
    focus() { focused = this; },
    replaceChildren() { this.children = []; },
    get lastElementChild() { return this.children.at(-1); },
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return {remove: () => this.children.shift()}; }
  };
}
const elements = [...read('panel.html').matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)]
  .map(([tag, id]) => Object.assign(element(), {id, hidden: tag.includes('hidden'), reset() {}}));
const ui = Object.fromEntries(elements.map(el => [el.id, el]));
let focused;
const calls = [];
const replies = [];
const limits = [];
let wizardReply = {step: 'ajustes', apps: [], backup: false, done: true};
let poll;
let requests = 0;
let reloads = 0;
const stored = {};
const browser = {
  document: {createElement: element, querySelectorAll: () => elements},
  AbortSignal: {timeout() {
    const limit = new AbortController();
    limits.push(limit);
    return limit.signal;
  }},
  crypto: {randomUUID: () => 'peticion-' + ++requests},
  AbortController,
  window: {},
  location: {hostname: '192.168.1.5', pathname: '/', hash: '', reload() { reloads++; }},
  sessionStorage: {getItem: key => stored[key] ?? null, setItem(key, value) { stored[key] = value; }, removeItem(key) { delete stored[key]; }},
  history: {replaceState(state, title, url) { browser.location.hash = url.startsWith('#') ? url : ''; }},
  setTimeout(callback) { poll = callback; },
  clearTimeout() { poll = undefined; },
  async fetch(url, options) {
    // El avance del asistente se lee una vez en cada sesión.
    if (url.endsWith('/wizard') && !options.method) return {ok: true, status: 200, json: async () => wizardReply};
    calls.push({url, options});
    const [status, data, wait] = replies.shift();
    if (options.signal.aborted) throw new Error('AbortError');
    if (wait) await new Promise((_, reject) => options.signal.addEventListener('abort', () => reject(new Error('AbortError'))));
    if (!status) throw new TypeError('Failed to fetch');
    return {ok: status < 300, status, json: async () => data};
  }
};
const alarms = () => ui.alarmas.children.map(item => item.textContent).join('\n');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function test() {
  // Aquí children es un array. En el navegador no lo es y no tiene sus métodos.
  assert.doesNotMatch(read('panel.js'), /\.children\.(?!length)/);
  // La Pi aún arranca: se explica y se reintenta sin intervención.
  replies.push([0]);
  vm.runInNewContext(read('panel.js'), browser);
  await tick();
  assert.match(ui.aviso.textContent, /arrancando/);
  replies.push([200, {setup: true, authenticated: false}]);
  await poll();
  assert.equal(ui.aviso.textContent, '');
  assert.equal(poll, undefined);
  assert.equal(ui.acceso.hidden, false);
  assert.equal(ui.codigo.required, true);
  ui.codigo.value = 'codigo';
  ui.clave.value = 'clave simulada';
  // Una errata al crear la contraseña se detecta antes de enviar nada.
  assert.equal(ui.repeticion.hidden, false);
  assert.equal(ui.repetir.required, true);
  assert.equal(ui.olvido.hidden, true);
  ui.repetir.value = 'clave simulad';
  const quiet = calls.length;
  ui.acceso.onsubmit({preventDefault() {}});
  assert.equal(calls.length, quiet);
  assert.match(ui.aviso.textContent, /no coinciden/);
  assert.equal(focused, ui.repetir);
  assert.equal(ui.clave.type, 'password');
  ui.mostrar.onclick();
  assert.equal(ui.clave.type + ui.repetir.type, 'texttext');
  assert.match(ui.mostrar.textContent, /Ocultar/);
  ui.mostrar.onclick();
  assert.equal(ui.clave.type + ui.repetir.type, 'passwordpassword');
  ui.repetir.value = 'clave simulada';
  for (const [status, message] of [[401, /no coincide/], [410, /confitura restablecer/], [422, /fácil de adivinar/], [429, /Espera un minuto/], [0, /no responde/]]) {
    replies.push([status]);
    ui.acceso.onsubmit({preventDefault() {}});
    assert.equal(ui.entrar.textContent, 'Comprobando…');
    assert.equal(ui.aviso.textContent, '');
    await tick();
    assert.match(ui.aviso.textContent, message);
    assert.equal(ui.entrar.textContent, 'Crear cuenta y entrar');
  }
  replies.push([409]);
  ui.acceso.onsubmit({preventDefault() {}});
  await tick();
  assert.match(ui.aviso.textContent, /ya está creada/);
  assert.equal(ui.alta.hidden, true);
  assert.equal(ui.repeticion.hidden, true);
  assert.equal(ui.repetir.required, false);
  assert.equal(ui.olvido.hidden, false);
  replies.push([409]);
  ui.acceso.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(ui.alta.hidden, false);
  ui.repetir.value = ui.clave.value;
  calls.length = 1;
  replies.push([200, {}], [200, {
    hostname: 'pi.local', uptime_seconds: 90000,
    model: 'Pi 4', cpu_times: {total: 120, idle: 20},
    temperature_c: 0, cpu_mhz: 1500, swap: {total_bytes: 0},
    memory: {total_bytes: 4096, available_bytes: 1024}, root_disk: null
  }]);
  ui.acceso.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(calls[1].url, '/api/v1/auth/setup');
  assert.equal(calls[1].options.headers['X-Confitura'], '1');
  assert.equal(ui.estado.hidden, false);
  assert.equal(ui.ram.textContent, '75 %');
  assert.equal(ui.disco.textContent, 'Sin datos');
  assert.equal(ui.tiempo.textContent, '1 d 1 h 0 min');
  assert.equal(ui.modelo.textContent, 'Pi 4');
  assert.equal(ui.cpu.textContent, 'Midiendo…');
  assert.equal(ui.temperatura.textContent, '0 °C');
  assert.equal(ui.swap.textContent, 'Inactiva');
  assert.equal(ui.zram.textContent, 'Sin datos');
  replies.push([200, {cpu_times: {total: 220, idle: 85}, zram: {total_bytes: 2097152, used_bytes: 1048576}}]);
  await poll();
  assert.equal(ui.cpu.textContent, '35 %');
  assert.equal(ui.zram.textContent, '1 MiB de 2 MiB');
  assert.equal(ui.temperatura.textContent, 'Sin datos');
  replies.push([200, {cpu_times: {total: 10, idle: 2}}]);
  await poll();
  assert.equal(ui.cpu.textContent, 'Sin datos');
  const sample = {
    interfaces: [{name: 'eth0', index: 2, up: true, addresses: ['192.168.1.4'], rx: 100, tx: 300}],
    sample_seconds: 50, alerts: {undervoltage: true, thermal_limit: true}, temperature_c: 80,
    services: {'ssh.service': 'active', 'smbd.service': 'stopped', 'apt-daily.timer': 'failed'}
  };
  async function send() {
    replies.push([200, structuredClone(sample)]);
    await poll();
  }
  const traffic = () => ui.interfaces.children[0].children[1].textContent;
  await send();
  assert.match(traffic(), /Midiendo/);
  assert.match(alarms(), /80 °C[^]*cargador oficial[^]*ventilación[^]*actualizaciones[^]*apt-daily\.timer/);
  assert.doesNotMatch(alarms(), /Samba/);
  assert.equal(ui.b1.className, 'warn');
  assert.equal(ui.b2.className, 'ok');
  assert.equal(ui.b3.className, 'ok');
  assert.equal(ui.b4.className, 'warn');
  sample.sample_seconds += 2;
  sample.interfaces[0].rx += 2048;
  await send();
  assert.match(traffic(), /Entrada 1.0 KiB.s\nSalida 0.0 KiB.s/);
  sample.interfaces[0].rx = 0;
  sample.sample_seconds++;
  await send();
  assert.match(traffic(), /Midiendo/);
  sample.interfaces[0].up = false;
  await send();
  assert.equal(ui.b2.className, 'warn');
  assert.match(traffic(), /Desconectada/);
  sample.interfaces[0].up = true;
  for (let i = 0; i < 61; i++) await send();
  assert.equal(ui.historial.childElementCount, 60);
  const drive = {id: 'serial:123', name: 'sda', transport: 'usb', size_bytes: 2**30,
    smart: 'unknown', volumes: [], format_problem: 'Tiene contenido reconocible: ntfs'};
  async function scan(disks, assigned = {}, jobs = []) {
    replies.push([200, {disks, assigned}]);
    if (disks) replies.push(Array.isArray(jobs) ? [200, {jobs}] : [jobs]);
    await ui.consultarDiscos.onclick();
    assert.equal(replies.length, 0);
  }
  await scan([drive]);
  assert.equal(ui.discos.childElementCount, 1);
  await scan(null);
  assert.match(ui.lecturaDiscos.textContent, /fallida/);
  assert.equal(ui.discos.childElementCount, 1);
  await scan([]);
  assert.match(ui.discos.children[0].textContent, /Desconectado/);
  await scan([{...drive, name: 'sdb'}]);
  assert.equal(ui.discos.childElementCount, 1);
  assert.match(ui.discos.children[0].children[0].textContent, /sdb/);
  const uuid = '11111111-1111-4111-8111-111111111111';
  const volume = {name: 'sda1', uuid, filesystem: 'ext4', mounts: [], unavailable: null};
  await scan([{...drive, volumes: [volume, {...volume, name: 'sda2', uuid: 'otro', unavailable: 'Sin UUID válido'}]}]);
  assert.equal(ui.funciones.hidden, false);
  assert.equal(ui.library.childElementCount, 2);
  assert.equal(ui.sinVolumenes.hidden, true);
  ui.library.value = uuid;
  async function preview(result) {
    replies.push([200, {errors: [], mounts: [], changes: [], ...result}]);
    await ui.funciones.onsubmit({preventDefault() {}});
  }
  await preview({mounts: [{path: '/media/Biblioteca', create: true}], changes: ['+ UUID=x']});
  assert.equal(calls.at(-1).url, '/api/v1/storage/plan');
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), {roles: {library: {uuid, disk: 'serial:123'}}});
  assert.equal(ui.cambios.hidden, false);
  assert.equal(ui.cambios.textContent, '+ UUID=x');
  assert.match(ui.resumenPlan.textContent, /no se ha aplicado[^]*Biblioteca/);
  assert.equal(ui.aplicar.hidden, false);
  ui.library.onchange();
  assert.equal(ui.cambios.hidden, true);
  assert.equal(ui.aplicar.hidden, true);
  ui.downloads.value = uuid;
  await preview({mounts: [{role: 'shared', path: '/srv/confitura/datos', create: true}], changes: ['+ UUID=x']});
  assert.deepEqual(Object.keys(JSON.parse(calls.at(-1).options.body).roles), ['library', 'downloads']);
  assert.match(ui.resumenPlan.textContent, /compartido en \/srv\/confitura\/datos,/);
  ui.downloads.value = '';
  await preview({errors: ['Biblioteca: Disco protegido.']});
  assert.match(ui.resumenPlan.textContent, /No se puede[^]*protegido/);
  assert.equal(ui.cambios.hidden, true);
  await scan([{...drive, volumes: [volume]}]);
  assert.equal(ui.library.value, uuid);
  assert.equal(ui.resumenPlan.textContent, '');
  await scan([]);
  assert.equal(ui.library.value, '');
  assert.equal(ui.sinVolumenes.hidden, false);
  await scan([{...drive, volumes: [volume]}]);
  // Una función ya guardada aparece elegida, también si falta su disco.
  ui.library.value = uuid;
  ui.library.onchange();
  const lost = '22222222-2222-4222-8222-222222222222';
  await scan([{...drive, volumes: [volume]}], {backup: {uuid: lost, disk: null}}, 503);
  assert.equal(ui.backup.value, lost);
  assert.match(ui.backup.children.at(-1).textContent, /No disponible/);
  assert.equal(ui.library.childElementCount, 2);
  assert.match(ui.trabajo.textContent, /no responde/);
  await preview({errors: ['Copias: el disco elegido ya no está.']});
  assert.deepEqual(JSON.parse(calls.at(-1).options.body).roles.backup, {uuid: lost, disk: 'desconectado'});
  assert.equal(ui.aplicar.hidden, true);
  await scan([{...drive, volumes: [volume]}]);
  await preview({mounts: [{path: '/media/Biblioteca', mounted: true}]});
  assert.equal(ui.aplicar.hidden, true);
  await preview({mounts: [{path: '/media/Biblioteca', mounted: false}], plan_id: 'p0'});
  assert.equal(ui.aplicar.hidden, false);
  // Un rechazo o un corte conservan la petición para repetirla.
  await preview({mounts: [], changes: ['+ UUID=x'], plan_id: 'p1'});
  for (const status of [409, 503]) {
    replies.push([status]);
    await ui.aplicar.onclick();
    assert.equal(ui.aplicar.hidden, false);
    if (status === 409) assert.match(ui.avisoDiscos.textContent, /en curso/);
  }
  const saved = [{...drive, volumes: [volume]}];
  const job = {id: 'j1', operation: 'storage.apply', state: 'running', step: 'mount', finished_at: 1};
  replies.push([202, {job}]);
  const applying = ui.aplicar.onclick();
  await tick();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body),
    {roles: {library: {uuid, disk: 'serial:123'}}, plan_id: 'p1', request_id: 'peticion-' + requests});
  assert.deepEqual(calls.at(-1).options.body, calls.at(-2).options.body);
  assert.match(ui.trabajo.textContent, /montando/);
  assert.equal(ui.previsualizar.disabled, true);
  assert.ok(!ui.salir.disabled);
  // Vence el límite de la primera petición y se pulsa otro botón: el seguimiento continúa.
  limits.at(-1).abort();
  const sent = calls.length;
  await ui.actualizar.onclick();
  assert.equal(calls.length, sent);
  const done = {...job, state: 'succeeded'};
  replies.push([200, {job: done}], [200, {disks: saved, assigned: {library: {uuid, disk: 'serial:123'}}}], [200, {jobs: [done]}]);
  poll();
  await applying;
  assert.equal(calls.at(-3).url, '/api/v1/jobs/j1');
  assert.match(ui.trabajo.textContent, /Cambios aplicados/);
  assert.equal(ui.library.value, uuid);
  assert.equal(ui.aplicar.hidden, true);
  await scan(saved, {}, [{...job, state: 'failed', error: 'disk_busy', recovery: 'restored'}]);
  assert.match(ui.trabajo.textContent, /en uso[^]*recuperado/);
  assert.equal(ui.library.value, '');
  // El formateo pide serie y contraseña, y no guarda la contraseña.
  await scan([drive]);
  assert.match(ui.discos.children[0].children[1].children.at(-1).children[1].textContent, /No disponible · .*ntfs/);
  assert.equal(ui.discos.children[0].childElementCount, 2);
  await scan([{...drive, format_problem: null}]);
  const start = ui.discos.children[0].children.at(-1);
  assert.match(start.textContent, /Formatear sda/);
  replies.push([200, {errors: ['Disco protegido.']}]);
  await start.onclick();
  assert.equal(ui.formateo.hidden, true);
  assert.match(ui.avisoDiscos.textContent, /protegido/);
  const offer = {errors: [], issued: 7, format_id: 'f1', disk: {...drive, model: 'WD', serial: 'ABC123', interrupted: false}};
  replies.push([200, offer]);
  await start.onclick();
  assert.equal(calls.at(-1).url, '/api/v1/storage/format/plan');
  assert.equal(ui.formateo.hidden, false);
  assert.equal(focused, ui.confirmar);
  assert.match(ui.formateoDisco.textContent, /WD[^]*ABC123/);
  assert.match(ui.formateoAviso.textContent, /no garantiza/);
  ui.confirmar.value = 'c123';
  ui.claveFormateo.value = 'clave incorrecta';
  replies.push([403]);
  await ui.formateo.onsubmit({preventDefault() {}});
  assert.match(ui.avisoDiscos.textContent, /Contraseña incorrecta/);
  assert.equal(ui.aviso.textContent, '');
  // La lectura automática no lo borra. Cancelar, sí.
  replies.push([200, {}]);
  await poll();
  assert.match(ui.avisoDiscos.textContent, /Contraseña incorrecta/);
  assert.equal(ui.formateo.hidden, false);
  assert.equal(ui.claveFormateo.value, '');
  // Con el formateo en vuelo solo se puede salir, y la petición se conserva.
  replies.push([202, {}, true]);
  const erasing = ui.formateo.onsubmit({preventDefault() {}});
  await tick();
  const inFlight = calls.length;
  await ui.actualizar.onclick();
  assert.equal(calls.length, inFlight);
  assert.equal(ui.cancelarFormateo.disabled, true);
  assert.equal(start.disabled, true);
  assert.equal(ui.avisoDiscos.textContent, '');
  replies.push([0]);
  await ui.salir.onclick();
  await erasing;
  assert.equal(ui.cancelarFormateo.disabled, false);
  assert.equal(start.disabled, false);
  replies.push([0]);
  await ui.formateo.onsubmit({preventDefault() {}});
  assert.match(ui.avisoDiscos.textContent, /no se hará dos veces/);
  ui.claveFormateo.value = 'clave correcta';
  const formatted = {id: 'j2', operation: 'storage.format', state: 'succeeded', finished_at: 1};
  replies.push([202, {job: formatted}], [200, {disks: [drive], assigned: {}}], [200, {jobs: [formatted]}]);
  await ui.formateo.onsubmit({preventDefault() {}});
  assert.deepEqual(JSON.parse(calls.at(-3).options.body), {disk: 'serial:123', issued: 7, format_id: 'f1',
    request_id: 'peticion-' + requests, confirm: 'c123', password: 'clave correcta'});
  assert.equal(ui.formateo.hidden, true);
  assert.equal(ui.confirmar.value, '');
  assert.match(ui.trabajo.textContent, /Disco formateado/);
  replies.push([200, offer]);
  await start.onclick();
  replies.push([0]);
  await ui.formateo.onsubmit({preventDefault() {}});
  assert.notEqual(ui.avisoDiscos.textContent, '');
  ui.cancelarFormateo.onclick();
  assert.equal(ui.avisoDiscos.textContent, '');
  assert.equal(ui.formateo.hidden, true);
  // Tras recargar la página, la lectura periódica sigue un trabajo en marcha.
  await scan(saved, {}, [job]);
  replies.push([200, {}], [200, {job: done}], [200, {disks: saved, assigned: {}}], [200, {jobs: [done]}]);
  await poll();
  await tick();
  assert.equal(replies.length, 0);
  assert.match(ui.trabajo.textContent, /Cambios aplicados/);
  assert.equal(ui.previsualizar.disabled, false);
  // Un fallo al consultar los discos no altera el estado del equipo.
  const health = ui.b2.className;
  replies.push([500]);
  await ui.consultarDiscos.onclick();
  assert.match(ui.avisoDiscos.textContent, /consulta de los discos/);
  assert.equal(ui.b2.className, health);
  // Sin respuesta se conserva la petición; salir detiene el seguimiento.
  await scan(saved);
  await preview({changes: ['+ UUID=x'], plan_id: 'p2'});
  replies.push([0]);
  await ui.aplicar.onclick();
  assert.match(ui.avisoDiscos.textContent, /no se aplicará dos veces/);
  replies.push([202, {job}], [0]);
  const leaving = ui.aplicar.onclick();
  await tick();
  const resume = poll;
  await ui.salir.onclick();
  assert.match(ui.avisoSalir.textContent, /No se ha podido cerrar/);
  assert.equal(ui.previsualizar.disabled, false);
  const before = calls.length;
  resume();
  await leaving;
  assert.equal(calls.length, before);
  replies.push([200, {}], [200, {job: done}], [200, {disks: saved, assigned: {}}], [200, {jobs: [done]}]);
  await poll();
  assert.equal(replies.length, 0);
  Object.assign(sample, {temperature_c: 40, alerts: {undervoltage: false, thermal_limit: false},
    services: {'smbd.service': 'active', 'apt-daily.timer': 'active'},
    root_disk: {total_bytes: 1000, used_bytes: 840}, memory: {total_bytes: 1000, available_bytes: 20}});
  await send();
  assert.equal(ui.b1.className, 'ok');
  // Parches automáticos: solo avisan si no se aplican.
  for (const [state, text] of [[{enabled: true, last: null, late: false, reboot: false}, null],
    [{enabled: false, late: false, reboot: false}, /no instala sola los parches/],
    [{enabled: true, late: true, reboot: false}, /más de tres días/],
    [{enabled: true, late: false, reboot: true}, /hasta reiniciar/],
    [{enabled: null, late: false, reboot: false}, null]]) {
    sample.patches = state;
    await send();
    if (text) assert.match(alarms(), text);
    else assert.doesNotMatch(alarms(), /parches|reiniciar/);
  }
  delete sample.patches;
  // Las imágenes actuales de Raspberry Pi OS no publican el límite térmico.
  sample.alerts.thermal_limit = null;
  await send();
  assert.equal(ui.b1.className, 'ok');
  assert.equal(ui.limite.textContent, 'No disponible');
  sample.alerts.undervoltage = null;
  await send();
  assert.equal(ui.b1.className, 'unknown');
  sample.alerts = {undervoltage: false, thermal_limit: false};
  sample.root_disk.used_bytes = 850;
  await send();
  assert.match(alarms(), /^Queda poco espacio.*85 %/);
  sample.root_disk.used_bytes = 990;
  sample.sample_seconds += 60;
  await send();
  assert.match(alarms(), /casi lleno \(99 %\)[^]*memoria lleva más de un minuto/);
  assert.equal(ui.b1.className, 'warn');
  assert.equal(ui.disco.className, 'warn');
  sample.memory.available_bytes = 500;
  sample.root_disk.used_bytes = 100;
  sample.services['smbd.service'] = 'failed';
  await send();
  assert.equal(ui.b1.className, 'ok');
  assert.match(ui.unidades.textContent, /Samba.*ha fallado/);
  assert.match(alarms(), /^Carpetas compartidas[^]*smbd\.service/);
  sample.services['smbd.service'] = 'active';
  await send();
  assert.equal(alarms(), '');
  // Catálogo: el perfil rellena la selección, ajustarla lo desmarca y vaciarla la deja vacía.
  const catalogReply = {categories: ['Archivos', 'Descargas'],
    apps: [{id: 'samba', name: 'Samba', category: 'Archivos', summary: 'Carpetas', installed: true},
      {id: 'sonarr', name: 'Sonarr', category: 'Descargas', summary: 'Series', installed: false}],
    profiles: [{id: 'solo', name: 'Solo Confitura', summary: 'Nada.', apps: [], backup: false},
      {id: 'nas', name: 'NAS', summary: 'Casa.', apps: ['samba'], backup: true}]};
  let appJobs = [];
  const boxes = parent => parent.children.map(label => label.children[0]);
  const openCatalog = async () => {
    replies.push([200, catalogReply], [200, {jobs: appJobs}]);
    await ui.consultarCatalogo.onclick();
  };
  const reviewApps = async (status, result) => {
    replies.push([status, {apps: [], roles: [], kept: [], backup: null, ...result}]);
    await ui.catalogo.onsubmit({preventDefault() {}});
    return JSON.parse(calls.at(-1).options.body);
  };
  // Copias: estado, programación, copia larga seguida por la lectura periódica y avisos.
  const copies = {enabled: false, keep: 7, hour: '04:00', late: false, last: {at: null, ok: null, error: null},
    path: '/media/Backup/Confitura', problem: null, free_bytes: 2**30, copies: []};
  const openCopies = async (data, jobs = []) => {
    replies.push([200, data], [200, {jobs}]);
    await ui.consultarCopias.onclick();
    assert.equal(replies.length, 0);
  };
  const copyList = () => ui.listaCopias.children.map(line => line.children[1].textContent).join('\n');
  replies.push([503]);
  await ui.consultarCopias.onclick();
  assert.match(ui.avisoCopias.textContent, /ejecutor no responde/);
  assert.equal(ui.copias.hidden, true);
  await openCopies(copies);
  assert.equal(ui.avisoCopias.textContent, '');
  assert.equal(ui.copias.hidden, false);
  assert.equal(ui.comprobarCopia.disabled, true);
  const one = {id: '20261224T040000Z', finished: 1, files: 2, bytes: 6, checked: null, differs: null};
  await openCopies({...copies, copies: [{...one, checked: {at: 2, files: 1}}, one, {...one, differs: 3}]});
  assert.match(copyList(), /Comprobada · 1 archivo restaurado\n[^]*Sin comprobar[^]*No coincide/);
  assert.equal(ui.comprobarCopia.disabled, false);
  const backupJob = {id: 'c1', operation: 'backup.configure', state: 'succeeded', finished_at: 1};
  ui.copiaDiaria.checked = true;
  ui.conservar.value = '5';
  const save = () => ui.ajustesCopias.onsubmit({preventDefault() {}});
  replies.push([0]);
  await save();
  assert.match(ui.avisoCopias.textContent, /no se hará dos veces/);
  const unsent = JSON.parse(calls.at(-1).options.body);
  replies.push([202, {job: backupJob}], [200, {...copies, enabled: true, keep: 5}], [200, {jobs: [backupJob]}]);
  await save();
  assert.deepEqual(JSON.parse(calls.at(-3).options.body), unsent);
  assert.equal(unsent.enabled, true);
  assert.equal(unsent.keep, 5);
  assert.match(ui.trabajoCopias.textContent, /Programación guardada/);
  replies.push([409, {error: 'busy'}]);
  await ui.copiarAhora.onclick();
  assert.match(ui.avisoCopias.textContent, /otro cambio/);
  const running = {id: 'c2', operation: 'backup.run', state: 'running', step: 'copy'};
  await openCopies({...copies, enabled: true}, [running]);
  assert.match(ui.trabajoCopias.textContent, /Puedes cerrar esta página/);
  assert.equal(ui.copiarAhora.disabled, true);
  const broken = {...running, state: 'failed', error: 'copy_differs', recovery: 'copied', finished_at: 5};
  sample.backup = {...copies, enabled: true, last: {at: 5, ok: 5, error: 'copy_differs'}};
  replies.push([200, structuredClone(sample)], [200, {job: broken}], [200, sample.backup], [200, {jobs: [broken]}]);
  await poll();
  assert.equal(replies.length, 0);
  assert.match(ui.trabajoCopias.textContent, /no coinciden con los originales[^]*sin comprobar/);
  assert.equal(ui.copiarAhora.disabled, false);
  assert.match(alarms(), /última copia no terminó bien/);
  assert.equal(ui.b4.className, 'warn');
  sample.backup = {...sample.backup, late: true};
  await send();
  assert.match(alarms(), /más de dos días/);
  sample.backup = {...copies, enabled: true};
  await send();
  assert.doesNotMatch(alarms(), /copia/);
  sample.backup = null;
  await openCatalog();
  assert.equal(ui.catalogo.hidden, false);
  const [solo, nas] = boxes(ui.perfiles);
  const [samba] = boxes(ui.listaApps.children[1]);
  const [sonarr] = boxes(ui.listaApps.children[3]);
  const [copy] = boxes(ui.listaApps.children[5]);
  assert.equal(solo.checked, true);
  assert.deepEqual(await reviewApps(200), {apps: [], backup: false});
  assert.match(ui.resumenApps.textContent, /Solo Confitura/);
  assert.equal(ui.planApps.hidden, true);
  nas.onchange();
  assert.ok(samba.checked && copy.checked && nas.checked && !solo.checked && !sonarr.checked);
  assert.equal(ui.resumenApps.textContent, '');
  samba.checked = copy.checked = false;
  sonarr.checked = true;
  sonarr.onchange();
  assert.ok(!nas.checked && !solo.checked);
  const app = {installed: false, required_by: [], source: 'X', port: 1, note: null, roles: [], credentials: [], data: []};
  assert.deepEqual(await reviewApps(200, {
    apps: [{...app, id: 'transmission', name: 'Transmission', required_by: ['Sonarr'], credentials: ['Contraseña']},
      {...app, id: 'sonarr', name: 'Sonarr'}],
    roles: [{name: 'Descargas', path: '/media/Descargas', needed_by: ['Sonarr'], state: 'missing'}], kept: ['Samba']
  }), {apps: ['sonarr'], backup: false});
  assert.match(ui.resumenApps.textContent, /No se ha cambiado nada[^]*Se añade Transmission porque hace falta para Sonarr[^]*conservan sin cambios: Samba/);
  assert.equal(ui.planApps.childElementCount, 3);
  assert.equal(ui.planApps.children[0].children[1].children[0].className, 'warn');
  await reviewApps(500);
  assert.match(ui.avisoApps.textContent, /no ha podido consultar las aplicaciones/);
  assert.equal(ui.planApps.hidden, true);
  // Volver a consultar conserva la selección.
  await openCatalog();
  assert.equal(ui.avisoApps.textContent, '');
  assert.equal(boxes(ui.listaApps.children[3])[0].checked, true);
  // Instalar Samba: revisa, pide la contraseña dos veces y sigue el trabajo.
  const planned = {apps: [{...app, id: 'samba', name: 'Samba', status: 'absent'}]};
  await reviewApps(200, planned);
  const install = ui.planApps.children[0].children.at(-1);
  assert.equal(install.textContent, 'Instalar Samba…');
  replies.push([200, {errors: ['Asigna antes un disco a Biblioteca.'], warnings: [], plan_id: null}]);
  await install.onclick();
  assert.match(ui.avisoApps.textContent, /Asigna antes/);
  assert.equal(ui.instalacion.hidden, true);
  const offerInstall = async () => {
    replies.push([200, {errors: [], warnings: ['UFW activo'], plan_id: 'p9', name: 'Samba', installed: false,
      share: 'Biblioteca', path: '/media/Biblioteca', user: 'familia'}]);
    await install.onclick();
  };
  await offerInstall();
  assert.equal(calls.at(-1).options.body, '{"app":"samba"}');
  assert.equal(ui.instalacion.hidden, false);
  assert.equal(focused, ui.claveApp);
  assert.match(ui.instalacionAviso.textContent, /UFW/);
  const submitInstall = (one, two = one) => {
    ui.claveApp.value = one;
    ui.repetirApp.value = two;
    return ui.instalacion.onsubmit({preventDefault() {}});
  };
  const sentBefore = calls.length;
  await submitInstall('carpetas-de-casa-9', 'otra');
  assert.match(ui.avisoApps.textContent, /no coinciden/);
  await submitInstall('contraseña-larga');
  assert.match(ui.avisoApps.textContent, /tildes/);
  assert.equal(calls.length, sentBefore);
  replies.push([422]);
  await submitInstall('carpetas-de-casa-9');
  assert.match(ui.avisoApps.textContent, /misma que la de Confitura/);
  replies.push([0]);
  await submitInstall('carpetas-de-casa-9');
  assert.match(ui.avisoApps.textContent, /no se hará dos veces/);
  const firstRequest = JSON.parse(calls.at(-1).options.body).request_id;
  // Con otra contraseña no se reutiliza la petición anterior.
  replies.push([0]);
  await submitInstall('otra-clave-distinta-4');
  assert.notEqual(JSON.parse(calls.at(-1).options.body).request_id, firstRequest);
  replies.push([0]);
  await submitInstall('carpetas-de-casa-9');
  const lastRequest = JSON.parse(calls.at(-1).options.body).request_id;
  const appJob = {id: 'j9', operation: 'app.install', state: 'running', step: 'install', finished_at: null};
  replies.push([200, {job: appJob}]);
  const following = submitInstall('carpetas-de-casa-9');
  await tick();
  await tick();
  const sentInstall = JSON.parse(calls.at(-1).options.body);
  assert.deepEqual(sentInstall, {app: 'samba', plan_id: 'p9', request_id: lastRequest, password: 'carpetas-de-casa-9'});
  assert.equal(ui.claveApp.value, '');
  assert.match(ui.trabajoApps.textContent, /Instalando los paquetes/);
  assert.equal(ui.revisarApps.disabled, true);
  const ended = {...appJob, state: 'succeeded', finished_at: 1};
  appJobs = [ended];
  replies.push([200, {job: ended}], [200, catalogReply], [200, {jobs: appJobs}],
    [200, {apps: [{...app, id: 'samba', name: 'Samba', status: 'managed', installed: true}], roles: [], kept: [], backup: null}]);
  await poll();
  await following;
  assert.match(ui.trabajoApps.textContent, /listo[^]*192\.168\.1\.5\\Biblioteca[^]*familia/);
  const control = text => ui.planApps.children[0].children.find(item => item.textContent === text);
  assert.ok(control('Repetir o cambiar contraseña…'));
  appJobs = [{...ended, state: 'failed', error: 'start_failed', recovery: 'repeat'}];
  await openCatalog();
  assert.match(ui.trabajoApps.textContent, /no arranca[^]*repetir la operación/);
  // Detener, iniciar, actualizar y desinstalar lo que instaló Confitura.
  const managedPlan = running => ({apps: [{...app, id: 'samba', name: 'Samba', status: 'managed', installed: true, running}],
    roles: [], kept: [], backup: null});
  await reviewApps(200, managedPlan(true));
  assert.equal(control('Iniciar'), undefined);
  replies.push([0]);
  await control('Detener').onclick();
  assert.match(ui.avisoApps.textContent, /no se hará dos veces/);
  const stopRequest = JSON.parse(calls.at(-1).options.body);
  assert.equal(stopRequest.action, 'stop');
  const finishManage = (action, after) => {
    const job = {id: 'j10', operation: 'app.manage', summary: {app: 'samba', action}, state: 'succeeded', finished_at: 2};
    appJobs = [job];
    replies.push([200, {job}], [200, catalogReply], [200, {jobs: appJobs}], [200, after]);
  };
  finishManage('stop', managedPlan(false));
  await control('Detener').onclick();
  assert.equal(JSON.parse(calls.at(-4).options.body).request_id, stopRequest.request_id);
  assert.match(ui.trabajoApps.textContent, /detenido[^]*al reiniciar/);
  finishManage('start', managedPlan(true));
  await control('Iniciar').onclick();
  assert.match(ui.trabajoApps.textContent, /en marcha/);
  replies.push([409]);
  await control('Actualizar').onclick();
  assert.match(ui.avisoApps.textContent, /otro cambio/);
  const callsSoFar = calls.length;
  control('Desinstalar…').onclick();
  assert.equal(ui.retirada.hidden, false);
  assert.equal(focused, ui.cancelarRetirada);
  ui.cancelarRetirada.onclick();
  assert.equal(ui.retirada.hidden, true);
  assert.equal(calls.length, callsSoFar);
  control('Desinstalar…').onclick();
  finishManage('remove', {...planned, roles: [], kept: [], backup: null});
  await ui.desinstalar.onclick();
  assert.equal(JSON.parse(calls.at(-4).options.body).action, 'remove');
  assert.equal(ui.retirada.hidden, true);
  assert.match(ui.trabajoApps.textContent, /desinstalado[^]*se conservan/);
  assert.ok(control('Instalar Samba…'));
  appJobs = [{id: 'j11', operation: 'app.manage', summary: {action: 'update'}, state: 'failed', error: 'update_failed',
    recovery: 'running', finished_at: 3}];
  await openCatalog();
  assert.match(ui.trabajoApps.textContent, /Actualizando Samba: ha fallado[^]*sigue en marcha/);
  // Los códigos de error y recuperación del servidor tienen texto en el panel.
  const source = fs.readFileSync(path.join(__dirname, '../src/confitura/apps.py'), 'utf8');
  for (const block of [/def errors[^]*?return \{([^]*?)\n    \}/, /def recoveries[^]*?return \{([^]*?\.")\}/]) {
    const [, body] = source.match(block);
    for (const [, code] of body.matchAll(/"([a-z_]+)":/g)) {
      assert.match(read('panel.js'), new RegExp('\\b' + code + ': (\'|name)'), code);
    }
  }
  // Transmission usa el mismo formulario y seguimiento con sus propios textos.
  const downloads = {...app, id: 'transmission', name: 'Transmission', status: 'managed', installed: true, running: true};
  appJobs = [{id: 'j12', operation: 'app.install', summary: {app: 'transmission'}, state: 'succeeded', finished_at: 4}];
  await openCatalog();
  assert.match(ui.trabajoApps.textContent, /Transmission está listo[^]*http:\/\/192\.168\.1\.5:9091\/[^]*familia/);
  await reviewApps(200, {apps: [downloads], roles: [], kept: [], backup: null});
  replies.push([200, {errors: [], warnings: [], plan_id: 't1', name: 'Transmission', installed: true,
    path: '/media/Descargas/torrents', port: 9091, user: 'familia'}]);
  await control('Repetir o cambiar contraseña…').onclick();
  assert.match(ui.instalacionDetalle.textContent, /\/media\/Descargas\/torrents[^]*9091[^]*sin cifrar/);
  assert.doesNotMatch(ui.instalacionDetalle.textContent, /Papelera/);
  assert.equal(ui.claveEtiqueta.textContent, 'Contraseña de Transmission');
  control('Desinstalar…').onclick();
  assert.equal(ui.retiradaTitulo.textContent, 'Desinstalar Transmission');
  assert.match(ui.retiradaTexto.textContent, /descargas se detendrán/);
  ui.cancelarRetirada.onclick();
  appJobs = [{id: 'j13', operation: 'app.manage', summary: {app: 'transmission', action: 'start'}, state: 'failed',
    error: 'disk_missing', recovery: 'not_needed', finished_at: 5}];
  await openCatalog();
  assert.match(ui.trabajoApps.textContent, /Iniciando Transmission: ha fallado[^]*disco de Descargas/);
  // Una lectura automática lenta no bloquea los botones; salir la interrumpe.
  replies.push([200, {}, true], [0]);
  poll();
  await tick();
  assert.ok(!ui.salir.disabled && !ui.actualizar.disabled && !ui.entrar.disabled);
  ui.salir.onclick();
  await tick();
  assert.match(calls.at(-1).url, /logout/);
  assert.match(ui.avisoSalir.textContent, /No se ha podido cerrar/);
  assert.equal(ui.aviso.textContent, '');
  assert.equal(ui.estado.hidden, false);
  // La lectura automática no lo borra. Otra acción, sí.
  await send();
  assert.match(ui.avisoSalir.textContent, /No se ha podido cerrar/);
  replies.push([200, structuredClone(sample)]);
  await ui.actualizar.onclick();
  assert.equal(ui.avisoSalir.textContent, '');
  const stamp = ui.parte.textContent;
  replies.push([503]);
  await poll();
  assert.equal(ui.parte.textContent, stamp);
  assert.match(ui.aviso.textContent, /no están actualizados/);
  assert.equal(ui.b2.className, 'unknown');
  assert.equal(ui.enlace.textContent, 'Sin datos');
  replies.push([0]);
  await poll();
  assert.equal(ui.enlace.textContent, 'Sin conexión');
  sample.sample_seconds++;
  await send();
  assert.match(traffic(), /Midiendo/);
  await testWizard(catalogReply);
  replies.push([401]);
  await poll();
  assert.equal(ui.estado.hidden, true);
  assert.equal(ui.historial.childElementCount, 0);
  assert.equal(ui.discos.childElementCount, 0);
  assert.equal(ui.funciones.hidden, true);
  assert.equal(ui.catalogo.hidden, true);
  assert.equal(ui.listaApps.childElementCount, 0);
  assert.equal(ui.copias.hidden, true);
  assert.equal(ui.listaCopias.childElementCount, 0);
  assert.equal(ui.trabajo.textContent, '');
  assert.equal(ui.library.childElementCount, 0);
  assert.equal(ui.interfaces.childElementCount, 0);
  assert.equal(ui.ram.textContent, '');
  assert.equal(ui.modelo.textContent, '');
  assert.equal(ui.cpu.textContent, '');
  assert.equal(ui.codigo.required, false);
  assert.equal(poll, undefined);
  console.log('OK: alta, métricas, avisos, reintentos, desconexión y caducidad de sesión.');
}
// Recorre el asistente en una sesión nueva. sample es la última lectura válida.
async function testWizard(catalogReply) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const other = zone === 'Asia/Tokyo' ? 'Asia/Seoul' : 'Asia/Tokyo';
  const settings = (hostname, timezone) => ({hostname, timezone, zones: [zone, other].sort()});
  const saved = extra => { wizardReply = {...wizardReply, ...extra}; return [200, wizardReply]; };
  const sent = () => JSON.parse(calls.at(-1).options.body);
  const go = async hash => { browser.location.hash = hash; await browser.window.onhashchange(); };
  const disks = {disks: [{id: 'd1', name: 'sda', transport: 'usb', size_bytes: 1, format_problem: 'x',
    volumes: [{uuid: 'u1', name: 'sda1', mounts: []}]}], assigned: {}};
  const reading = [200, {hostname: 'pi', interfaces: [], sample_seconds: 1}];
  assert.equal(ui.guia.hidden, true);
  assert.equal(ui.lecturas.hidden, false);
  // Una cuenta recién creada abre el asistente sola en el paso guardado.
  replies.push([200, {}]);
  await ui.salir.onclick();
  wizardReply = {step: 'ajustes', apps: [], backup: false, done: false};
  ui.codigo.value = 'codigo';
  ui.clave.value = ui.repetir.value = 'clave simulada';
  const enter = async () => {
    ui.acceso.onsubmit({preventDefault() {}});
    for (let i = 0; i < 12; i++) await tick();
  };
  replies.push([200, {}], reading, [200, settings('raspberrypi', other)]);
  await enter();
  assert.equal(ui.guia.hidden, false);
  assert.equal(ui.lecturas.hidden, true);
  assert.deepEqual(['ajustes', 'almacen', 'aplicaciones', 'repaso'].map(id => ui[id].hidden), [false, true, true, true]);
  assert.match(ui.guiaTitulo.textContent, /Paso 1 de 4/);
  assert.equal(ui.anterior.hidden, true);
  // Propone la zona del navegador y lo explica.
  assert.equal(ui.zona.value, zone);
  assert.match(ui.zonaAyuda.textContent, new RegExp(other));
  // Continuar guarda los ajustes. Un nombre rechazado no avanza ni pierde lo escrito.
  ui.nombre.value = 'mi servidor';
  ui.datosAjustes.reportValidity = () => true;
  replies.push([400]);
  await ui.siguiente.onclick();
  assert.match(ui.avisoAjustes.textContent, /no vale/);
  assert.match(ui.avisoGuia.textContent, /sin cambiarlos/);
  assert.equal(browser.location.hash, '#asistente/ajustes');
  ui.nombre.value = 'servidor';
  replies.push([0]);
  await ui.siguiente.onclick();
  const first = sent().request_id;
  const job = {id: 's1', operation: 'system.settings', state: 'failed', error: 'name_failed', recovery: 'restored', finished_at: 1};
  replies.push([200, {job}]);
  await ui.siguiente.onclick();
  assert.deepEqual(sent(), {hostname: 'servidor', timezone: zone, request_id: first});
  assert.match(ui.trabajoAjustes.textContent, /no se han guardado[^]*anteriores/);
  assert.equal(ui.nombre.value, 'servidor');
  assert.equal(browser.location.hash, '#asistente/ajustes');
  replies.push([200, {job: {...job, state: 'succeeded', error: null}}], [200, settings('servidor', zone)]);
  await ui.siguiente.onclick();
  assert.match(ui.trabajoAjustes.textContent, /Ajustes guardados/);
  assert.equal(browser.location.hash, '#asistente/discos');
  // El avance se guarda al entrar en cada paso.
  replies.push(saved({step: 'discos'}), [200, disks], [200, {jobs: []}]);
  await browser.window.onhashchange();
  assert.equal(ui.almacen.hidden, false);
  assert.equal(ui.ajustes.hidden, true);
  assert.equal(focused, ui.guiaTitulo);
  // Avisa de una elección sin aplicar.
  ui.library.value = 'u1';
  await ui.siguiente.onclick();
  assert.match(ui.avisoGuia.textContent, /sin aplicar/);
  ui.library.value = '';
  await ui.siguiente.onclick();
  // Sin conexión lo dice y lo vuelve a intentar con la lectura siguiente.
  replies.push([0]);
  await browser.window.onhashchange();
  assert.match(ui.avisoGuia.textContent, /No hay conexión/);
  replies.push(reading, saved({step: 'aplicaciones'}), [200, catalogReply], [200, {jobs: []}]);
  await poll();
  assert.equal(ui.catalogo.hidden, false);
  assert.equal(ui.eleccion.hidden, false);
  // La selección se guarda al pasar a la revisión, que resume e instala.
  const box = ui.listaApps.children[1].children[0].children[0];
  box.checked = true;
  box.onchange();
  const chosen = catalogReply.apps.find(app => app.category === catalogReply.categories[0]).id;
  await ui.siguiente.onclick();
  const plan = {apps: [{id: chosen, name: 'Una', installed: false, status: null, source: 'Debian', required_by: [],
    credentials: [], port: 1, roles: [], data: []}], roles: [], kept: [], backup: null};
  const toReview = () => replies.push([200, catalogReply], [200, {jobs: []}], [200, settings('servidor', zone)],
    [200, {...disks, assigned: {library: {uuid: 'u1', disk: 'd1'}, backup: {uuid: 'u9', disk: null}}}], [200, plan]);
  replies.push(saved({step: 'revision', apps: [chosen]}));
  toReview();
  const before = calls.length;
  await browser.window.onhashchange();
  assert.deepEqual(JSON.parse(calls[before].options.body), {step: 'revision', done: false, apps: [chosen], backup: false});
  assert.equal(ui.repaso.hidden, false);
  assert.equal(ui.aplicaciones.hidden, false);
  assert.equal(ui.eleccion.hidden, true);
  const summary = ui.repasoDatos.children.map(line => line.children.map(cell => cell.textContent).join(': '));
  assert.deepEqual(summary, ['Nombre: servidor', 'Zona horaria: ' + zone, 'Disco de Biblioteca: Asignado',
    'Disco de Descargas: Sin asignar', 'Disco de Copias: Asignado, pero no está conectado']);
  assert.match(ui.resumenApps.textContent, /todavía no puede instalar: Una/);
  assert.equal(ui.siguiente.textContent, 'Terminar');
  assert.equal(ui.saltar.hidden, true);
  // Al volver a entrar se retoma en el mismo paso y con la misma selección.
  replies.push([200, {}]);
  await ui.salir.onclick();
  assert.equal(ui.guia.hidden, true);
  browser.location.hash = '';
  replies.push([200, {}], reading);
  toReview();
  await enter();
  assert.match(ui.guiaTitulo.textContent, /Paso 4 de 4/);
  assert.equal(ui.listaApps.children[1].children[0].children[0].checked, true);
  assert.deepEqual(replies, []);
  // Cambiar otra vez mientras carga un paso interrumpe esa carga y muestra el último.
  replies.push([200, {}, true], saved({step: 'ajustes'}), [200, settings('servidor', zone)]);
  const slow = go('#asistente/discos');
  await tick();
  await go('#asistente/ajustes');
  await slow;
  assert.match(ui.guiaTitulo.textContent, /Paso 1 de 4/);
  assert.deepEqual(replies, []);
  assert.equal(ui.avisoGuia.textContent, '');
  // Lo que se escribe tras un fallo de carga no lo sustituye el reintento.
  await go('');
  replies.push([0]);
  await go('#asistente/ajustes');
  ui.nombre.value = 'a medias';
  ui.nombre.oninput();
  replies.push(reading);
  await poll();
  assert.equal(ui.nombre.value, 'a medias');
  replies.push(saved({step: 'revision'}));
  toReview();
  await go('#asistente/revision');
  // Durante un cambio no se cambia de paso.
  replies.push([200, {}, true]);
  const busy = ui.datosAjustes.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(ui.siguiente.disabled, true);
  await go('#asistente/discos');
  assert.equal(browser.location.hash, '#asistente/revision');
  limits.at(-1).abort();
  await busy;
  // Terminar enseña el panel completo. Se puede volver a abrir.
  replies.push([503]);
  await ui.siguiente.onclick();
  assert.match(ui.avisoGuia.textContent, /guardar el avance/);
  assert.equal(ui.guia.hidden, false);
  replies.push(saved({done: true}));
  await ui.siguiente.onclick();
  assert.equal(sent().done, true);
  assert.equal(ui.guia.hidden, true);
  assert.equal(ui.lecturas.hidden, false);
  assert.equal(browser.location.hash, '');
  assert.deepEqual(['ajustes', 'almacen', 'aplicaciones', 'eleccion'].map(id => ui[id].hidden), [false, false, false, false]);
  ui.abrirAsistente.onclick();
  assert.equal(browser.location.hash, '#asistente/ajustes');
  replies.push(saved({step: 'ajustes'}), [200, settings('servidor', other)]);
  await browser.window.onhashchange();
  // Fuera del primer arranque no propone otra zona.
  assert.equal(ui.zona.value, other);
  await go('');
  assert.equal(ui.guia.hidden, true);
  assert.deepEqual(replies, []);
}

async function testVersion() {
  const info = {version: '0.1.0-beta.1', enabled: true, available: null, size: null, checked_at: null};
  const reading = [200, {hostname: 'pi', interfaces: [], sample_seconds: 1}];
  const lines = () => ui.versiones.children.map(line => line.children.map(cell => cell.textContent).join(': ')).join('\n');
  browser.location.hash = '';
  wizardReply = {...wizardReply, done: true};
  ui.clave.value = 'clave simulada';
  replies.push([200, {}], reading);
  ui.acceso.onsubmit({preventDefault() {}});
  for (let i = 0; i < 12; i++) await tick();
  assert.equal(ui.confitura.hidden, false);
  // Sin la clave pública no se ofrece buscar.
  replies.push([200, {...info, enabled: false}], [200, {jobs: []}]);
  await ui.consultarVersion.onclick();
  assert.equal(ui.buscarVersion.hidden, true);
  assert.match(ui.versionDetalle.textContent, /no lleva la clave/);
  replies.push([200, info], [200, {jobs: []}]);
  await ui.consultarVersion.onclick();
  assert.match(lines(), /Instalada: 0\.1\.0-beta\.1\n.*Todavía no/);
  assert.equal(ui.instalarVersion.hidden, true);
  // Repetir tras un corte envía la misma petición.
  replies.push([0]);
  await ui.buscarVersion.onclick();
  assert.match(ui.avisoVersion.textContent, /no se hará dos veces/);
  const first = JSON.parse(calls.at(-1).options.body);
  const check = {id: 'v1', operation: 'update.check', state: 'succeeded', summary: {}, finished_at: 1};
  const found = {...info, available: '0.1.0-beta.2', size: 1e6, checked_at: 1};
  replies.push([200, {job: check}], [200, found], [200, {jobs: [check]}]);
  await ui.buscarVersion.onclick();
  assert.deepEqual(JSON.parse(calls.at(-3).options.body), first);
  assert.equal(ui.instalarVersion.hidden, false);
  assert.match(ui.instalarVersion.textContent, /0\.1\.0-beta\.2/);
  assert.match(ui.versionDetalle.textContent, /volver a entrar/);
  // Un fallo previo al cambio deja la sesión abierta y lo explica.
  const install = {id: 'v2', operation: 'update.install', summary: {version: '0.1.0-beta.2'}, state: 'failed', error: 'untrusted', recovery: 'not_needed', finished_at: 1};
  replies.push([200, {job: install}], [200, found], [200, {jobs: [install]}]);
  await ui.instalarVersion.onclick();
  assert.match(ui.trabajoVersion.textContent, /ha fallado[^]*firma[^]*No se ha cambiado nada/);
  // Durante la instalación el panel desaparece y vuelve sin la sesión: se recarga la página.
  replies.push([200, {job: {...install, state: 'running', step: 'save'}}]);
  const running = ui.instalarVersion.onclick();
  await tick();
  assert.match(ui.trabajoVersion.textContent, /Instalando[^]*No apagues/);
  assert.equal(stored.reinicio, '1');  // Recargar a mano también enseña el resultado.
  replies.push([0]);
  await poll();
  await running;
  assert.match(ui.avisoVersion.textContent, /reiniciando/);
  replies.push([401]);
  await poll();
  assert.equal(reloads, 1);
  assert.equal(stored.reinicio, '1');
  assert.deepEqual(replies, []);
  // La página nueva lo explica y muestra el resultado al entrar.
  replies.push([200, {setup: false, authenticated: false}]);
  vm.runInNewContext(read('panel.js'), {...browser});
  await tick();
  assert.match(ui.detalle.textContent, /Entra otra vez/);
  ui.clave.value = 'clave simulada';
  const done = {...install, state: 'succeeded', error: null};
  replies.push([200, {}], reading, [200, {...info, version: '0.1.0-beta.2', checked_at: 1}], [200, {jobs: [done]}]);
  ui.acceso.onsubmit({preventDefault() {}});
  for (let i = 0; i < 12; i++) await tick();
  assert.match(ui.trabajoVersion.textContent, /actualizado a 0\.1\.0-beta\.2/);
  assert.match(lines(), /Ninguna más nueva/);
  assert.equal(stored.reinicio, undefined);
  assert.deepEqual(replies, []);
}
test().then(testVersion).catch(error => { console.error(error); process.exitCode = 1; });
