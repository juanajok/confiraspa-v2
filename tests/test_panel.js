// Ejecuta el controlador de Horizonte con una API simulada y los IDs del HTML real.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../web', file), 'utf8');
function element() {
  return {
    children: [],
    append(item) { this.children.push(item); },
    replaceChildren() { this.children = []; },
    get childElementCount() { return this.children.length; },
    get firstElementChild() { return {remove: () => this.children.shift()}; }
  };
}
const elements = [...read('panel.html').matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)]
  .map(([tag, id]) => Object.assign(element(), {id, hidden: tag.includes('hidden'), reset() {}}));
const ui = Object.fromEntries(elements.map(el => [el.id, el]));
const calls = [];
const replies = [];
let poll;
const browser = {
  document: {createElement: element, querySelectorAll: () => elements},
  AbortSignal,
  AbortController,
  setTimeout(callback) { poll = callback; },
  clearTimeout() { poll = undefined; },
  async fetch(url, options) {
    calls.push({url, options});
    const [status, data, wait] = replies.shift();
    if (wait) await new Promise((_, reject) => options.signal.addEventListener('abort', () => reject(new Error('AbortError'))));
    if (!status) throw new TypeError('Failed to fetch');
    return {ok: status === 200, status, json: async () => data};
  }
};
const alarms = () => ui.alarmas.children.map(item => item.textContent).join('\n');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function test() {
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
  for (const [status, message] of [[401, /no coincide/], [410, /caducado/], [429, /Espera un minuto/], [0, /no responde/]]) {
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
  replies.push([409]);
  ui.acceso.onsubmit({preventDefault() {}});
  await tick();
  assert.equal(ui.alta.hidden, false);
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
  Object.assign(sample, {temperature_c: 40, alerts: {undervoltage: false, thermal_limit: false},
    services: {'smbd.service': 'active', 'apt-daily.timer': 'active'},
    root_disk: {total_bytes: 1000, used_bytes: 840}, memory: {total_bytes: 1000, available_bytes: 20}});
  await send();
  assert.equal(ui.b1.className, 'ok');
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
  // Una lectura automática lenta no bloquea los botones; salir la interrumpe.
  replies.push([200, {}, true], [0]);
  poll();
  await tick();
  assert.ok(!ui.salir.disabled && !ui.actualizar.disabled && !ui.entrar.disabled);
  ui.salir.onclick();
  await tick();
  assert.match(calls.at(-1).url, /logout/);
  assert.match(ui.aviso.textContent, /No se ha podido cerrar/);
  assert.equal(ui.estado.hidden, false);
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
  replies.push([401]);
  await poll();
  assert.equal(ui.estado.hidden, true);
  assert.equal(ui.historial.childElementCount, 0);
  assert.equal(ui.interfaces.childElementCount, 0);
  assert.equal(ui.ram.textContent, '');
  assert.equal(ui.modelo.textContent, '');
  assert.equal(ui.cpu.textContent, '');
  assert.equal(ui.codigo.required, false);
  assert.equal(poll, undefined);
  console.log('OK: alta, métricas, avisos, reintentos, desconexión y caducidad de sesión.');
}
test().catch(error => { console.error(error); process.exitCode = 1; });
