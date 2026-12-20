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
  const stamp = ui.parte.textContent;
  replies.push([503]);
  await poll();
  assert.equal(ui.parte.textContent, stamp);
  assert.match(ui.aviso.textContent, /no están actualizados/);
  replies.push([401]);
  await poll();
  assert.equal(ui.estado.hidden, true);
  assert.equal(ui.ram.textContent, '');
  assert.equal(ui.codigo.required, false);
  assert.equal(poll, undefined);
  console.log('OK: alta, métricas, desconexión y caducidad de sesión.');
}
test().catch(error => { console.error(error); process.exitCode = 1; });
