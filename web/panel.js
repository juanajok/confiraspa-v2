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
  for (const id of fields) ui[id].textContent = '';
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
}

async function start() {
  const session = await api('auth/session');
  if (session.authenticated) await refresh();
  else showForm(session.setup);
}

async function run(action) {
  if (busy) return;
  busy = true;
  clearTimeout(timer);
  ui.entrar.disabled = ui.actualizar.disabled = ui.salir.disabled = true;
  try {
    await action();
    ui.aviso.textContent = '';
  } catch (error) {
    previous = null;
    if (error.message === '401' && action === refresh) {
      showForm(false);
      ui.aviso.textContent = 'Tu sesión ha caducado.';
    } else if (error.message === '401') {
      ui.aviso.textContent = setup ? 'Código incorrecto o caducado. Repite el instalador para renovarlo.' : 'Contraseña incorrecta.';
    } else if (error.message === '429') {
      ui.aviso.textContent = 'Demasiados intentos. Espera un minuto.';
    } else {
      ui.aviso.textContent = 'No se pudo completar la petición. Los datos no están actualizados.';
      ui.acciones.hidden = false;
      ui.actualizar.textContent = 'Reintentar';
    }
  } finally {
    busy = false;
    ui.entrar.disabled = ui.actualizar.disabled = ui.salir.disabled = false;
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
