// Ejecuta el controlador de Horizonte con una API simulada y los IDs del HTML real.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../web', file), 'utf8');
const elements = [...read('panel.html').matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)]
  .map(([tag, id]) => ({id, hidden: tag.includes('hidden'), reset() {}}));
const ui = Object.fromEntries(elements.map(el => [el.id, el]));
const calls = [];
const replies = [];
let poll;
const browser = {
  document: {querySelectorAll: () => elements},
  AbortSignal,
  setTimeout(callback) { poll = callback; },
  clearTimeout() { poll = undefined; },
  async fetch(url, options) {
    calls.push({url, options});
    const [status, data] = replies.shift();
    return {ok: status === 200, status, json: async () => data};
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
  const stamp = ui.parte.textContent;
  replies.push([503]);
  await poll();
  assert.equal(ui.parte.textContent, stamp);
  assert.match(ui.aviso.textContent, /no están actualizados/);
  replies.push([401]);
  await poll();
  assert.equal(ui.estado.hidden, true);
  assert.equal(ui.ram.textContent, '');
  assert.equal(ui.modelo.textContent, '');
  assert.equal(ui.cpu.textContent, '');
  assert.equal(ui.codigo.required, false);
  assert.equal(poll, undefined);
  console.log('OK: alta, métricas, desconexión y caducidad de sesión.');
}
test().catch(error => { console.error(error); process.exitCode = 1; });
