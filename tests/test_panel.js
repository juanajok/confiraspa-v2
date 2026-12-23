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
let poll;
let requests = 0;
const browser = {
  document: {createElement: element, querySelectorAll: () => elements},
  AbortSignal,
  crypto: {randomUUID: () => 'peticion-' + ++requests},
  setTimeout(callback) { poll = callback; },
  clearTimeout() { poll = undefined; },
  async fetch(url, options) {
    calls.push({url, options});
    const [status, data] = replies.shift();
    return {ok: status < 300, status, json: async () => data};
  }
};
const tick = () => new Promise(resolve => setImmediate(resolve));

async function test() {
  replies.push([200, {setup: true, authenticated: false}]);
  vm.runInNewContext(read('panel.js'), browser);
  await tick();
  assert.equal(ui.acceso.hidden, false);
  assert.equal(ui.codigo.required, true);
  ui.codigo.value = 'codigo';
  ui.clave.value = 'clave simulada';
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
  assert.match(ui.alarmas.textContent, /80 °C.*Baja tensión.*Frecuencia/);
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
    if (status === 409) assert.match(ui.aviso.textContent, /en curso/);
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
  assert.match(ui.trabajo.textContent, /protegido/);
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
  assert.match(ui.aviso.textContent, /Contraseña incorrecta/);
  assert.equal(ui.formateo.hidden, false);
  assert.equal(ui.claveFormateo.value, '');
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
  ui.cancelarFormateo.onclick();
  assert.equal(ui.formateo.hidden, true);
  // Tras recargar la página, la lectura periódica sigue un trabajo en marcha.
  await scan(saved, {}, [job]);
  replies.push([200, {}], [200, {job: done}], [200, {disks: saved, assigned: {}}], [200, {jobs: [done]}]);
  await poll();
  await tick();
  assert.equal(replies.length, 0);
  assert.match(ui.trabajo.textContent, /Cambios aplicados/);
  const stamp = ui.parte.textContent;
  replies.push([503]);
  await poll();
  assert.equal(ui.parte.textContent, stamp);
  assert.match(ui.aviso.textContent, /no están actualizados/);
  assert.equal(ui.b2.className, 'unknown');
  sample.sample_seconds++;
  await send();
  assert.match(traffic(), /Midiendo/);
  replies.push([401]);
  await poll();
  assert.equal(ui.estado.hidden, true);
  assert.equal(ui.historial.childElementCount, 0);
  assert.equal(ui.discos.childElementCount, 0);
  assert.equal(ui.funciones.hidden, true);
  assert.equal(ui.trabajo.textContent, '');
  assert.equal(ui.library.childElementCount, 0);
  assert.equal(ui.interfaces.childElementCount, 0);
  assert.equal(ui.ram.textContent, '');
  assert.equal(ui.modelo.textContent, '');
  assert.equal(ui.cpu.textContent, '');
  assert.equal(ui.codigo.required, false);
  assert.equal(poll, undefined);
  console.log('OK: alta, métricas, desconexión y caducidad de sesión.');
}
test().catch(error => { console.error(error); process.exitCode = 1; });
