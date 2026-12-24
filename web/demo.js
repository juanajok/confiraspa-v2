{
const $=s=>document.querySelector(s);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const reduce=matchMedia('(prefers-reduced-motion: reduce)');
const ST={ok:'Correcto',aviso:'Atención',fallo:'Fallo',pend:'Pendiente',info:'Información'};
const peso={fallo:3,aviso:2,pend:1,ok:0};
const etapas=[
  {id:'sistema',n:'Sistema',d:'usuarios, discos y montajes'},
  {id:'red',n:'Red',d:'cortafuegos y acceso local'},
  {id:'servicios',n:'Servicios',d:'Samba, Plex, Transmission…'},
  {id:'mant',n:'Mantenimiento',d:'copias y tareas programadas'}
];
const checks=[
  {id:'nube',c:'Copia nube',et:'mant',st:'aviso',t:'Copia en la nube sin verificar',d:'La subida de las 05:00 terminó, pero rclone no confirmó el recuento de ficheros.',imp:'Si falla el disco de copias, no sabemos si la copia remota está completa.',acc:'Verificar la copia',hora:'hoy 05:00'},
  {id:'rest',c:'Restauración',et:'mant',st:'pend',t:'Prueba de restauración',d:'Todavía no se ha probado a restaurar ninguna copia.',imp:'Una copia que nunca se ha restaurado puede no servir cuando la necesites.',acc:'Probar restauración',hora:'nunca'},
  {id:'disc',c:'Discos',et:'sistema',st:'ok',t:'Discos montados',d:'Los 3 discos de fstab están montados y responden.',hora:'hoy 09:41'},
  {id:'temp',c:'Temperatura',et:'sistema',st:'ok',t:'Temperatura',d:'43 °C, lejos del límite de 80 °C en el que la Pi reduce velocidad.',hora:'hoy 09:41'},
  {id:'act',c:'Actualizado',et:'sistema',st:'ok',t:'Sistema al día',d:'Sin actualizaciones pendientes desde la comprobación de las 04:10.',hora:'hoy 04:10'},
  {id:'fw',c:'Cortafuegos',et:'red',st:'ok',t:'Cortafuegos',d:'UFW activo. Solo la red de casa llega al panel.',hora:'hoy 09:41'},
  {id:'serv',c:'Servicios',et:'servicios',st:'ok',t:'Servicios responden',d:'11 de 11 servicios activos contestan en su puerto. aMule está parado porque tú lo paraste.',hora:'hoy 09:41'}
];
const apps=[
  {id:'samba',n:'Samba',cat:'Archivos',d:'Carpetas compartidas en la red de casa',p:'\\\\raspberrypi\\familia',st:'ok'},
  {id:'plex',n:'Plex',cat:'Multimedia',d:'Películas y series en la tele',p:':32400',st:'ok'},
  {id:'calibre',n:'Calibre-Web',cat:'Multimedia',d:'Tu biblioteca de libros electrónicos',p:':8083',st:'ok'},
  {id:'trans',n:'Transmission',cat:'Descargas',d:'Torrents · 3 en curso',p:':9091',st:'ok'},
  {id:'sonarr',n:'Sonarr',cat:'Descargas',d:'Sigue tus series y descarga los capítulos nuevos',p:':8989',st:'ok'},
  {id:'radarr',n:'Radarr',cat:'Descargas',d:'Sigue tus películas',p:':7878',st:'ok'},
  {id:'lidarr',n:'Lidarr',cat:'Descargas',d:'Sigue tu música',p:':8686',st:'ok'},
  {id:'prowlarr',n:'Prowlarr',cat:'Descargas',d:'Índices para Sonarr, Radarr y Lidarr',p:':9696',st:'ok'},
  {id:'amule',n:'aMule',cat:'Descargas',d:'Red eD2k · parado por ti el 8 dic',p:':4711',st:'parado'},
  {id:'rsync',n:'Copia local',cat:'Copias',d:'rsync al disco de copias, cada noche',p:'sin interfaz web',st:'ok'},
  {id:'rclone',n:'rclone',cat:'Copias',d:'Copia cifrada en Google Drive',p:'sin interfaz web',st:'ok'},
  {id:'webmin',n:'Webmin',cat:'Sistema',d:'Administración avanzada, para quien la necesite',p:':10000',st:'ok'},
  {id:'xrdp',n:'Escritorio remoto',cat:'Sistema',d:'Ver el escritorio de la Pi desde otro equipo (XRDP)',p:':3389',st:'no'}
];
const estApp={ok:['ok','Activa'],parado:['pend','Parada'],no:['info','No instalada']};
const ocupado={};
const disks=[
  {id:'bib',n:'Biblioteca',rol:'Biblioteca',mod:'WD Elements',dev:'sda1',cap:4000,uso:68,fs:'ext4',m:'/media/Biblioteca',st:'ok'},
  {id:'cop',n:'Copias',rol:'Copias',mod:'Toshiba Canvio',dev:'sdb1',cap:2000,uso:52,fs:'ext4',m:'/media/Backup',st:'ok'},
  {id:'new',n:'Disco nuevo',rol:null,mod:'Seagate Expansion',dev:'sdc',cap:1000,uso:21,fs:'NTFS',m:null,st:'nuevo'},
  {id:'sd',n:'Sistema',rol:'Sistema',mod:'microSD SanDisk',dev:'mmcblk0',cap:64,uso:41,fs:'ext4',m:'/',st:'ok'}
];
const jobs=[
  {id:'j_4c2f',op:'health.run',desc:'Diagnóstico programado',st:'aviso',ini:'hoy 09:41',dur:'8 s',params:{scope:'all'},diag:'7 comprobaciones: 5 correctas, 1 aviso (copia en la nube sin verificar), 1 pendiente (restauración nunca probada).'},
  {id:'j_4c22',op:'backup.cloud',desc:'Copia en la nube',st:'aviso',ini:'hoy 05:00',dur:'14 min',params:{target:'gdrive'},diag:'Subida terminada: 2,1 GB. «rclone check» no devolvió el recuento: tiempo de espera agotado en la API remota. Token: [oculto].'},
  {id:'j_48aa',op:'system.update',desc:'Actualizar sistema',st:'ok',ini:'hoy 04:10',dur:'3 min',params:{},diag:'apt: 4 paquetes actualizados. No hace falta reiniciar.'},
  {id:'j_4c1e',op:'backup.local',desc:'Copia local',st:'ok',ini:'hoy 04:00',dur:'6 min',params:{trigger:'cron'},diag:'rsync: 1 204 ficheros cambiados, 3,4 GB. Retención: se borró la versión del 4 dic.'},
  {id:'j_47f3',op:'app.stop',desc:'Parar aMule',st:'ok',ini:'8 dic 22:14',dur:'2 s',params:{app_id:'amule'},diag:'Servicio detenido. No arrancará al reiniciar la Pi.'},
  {id:'j_4711',op:'app.install',desc:'Instalar Lidarr',st:'ok',ini:'6 dic 18:02',dur:'1 min 40 s',params:{app_id:'lidarr'},diag:'Instalada. Puerto 8686 abierto solo para la red de casa.'},
  {id:'j_4502',op:'backup.cloud',desc:'Copia en la nube',st:'fallo',ini:'27 nov 05:00',dur:'40 min',params:{target:'gdrive'},diag:'Sin conexión a internet. Se reintentó 3 veces; la copia del día siguiente salió bien.'}
];
const glifos={
  samba:'<rect x="5" y="5" width="16" height="16" fill="var(--sol-2)"/><circle cx="27" cy="27" r="9" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  plex:'<polygon points="9,5 33,20 9,35" fill="var(--sol-3)"/><rect x="5" y="5" width="3" height="30" fill="var(--tinta)"/>',
  trans:'<polygon points="5,8 35,8 20,22" fill="var(--sol-1)"/><polygon points="5,20 35,20 20,34" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  arr:'<circle cx="13" cy="20" r="8" fill="var(--sol-4)"/><circle cx="27" cy="20" r="8" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  amule:'<rect x="6" y="6" width="28" height="28" fill="none" stroke="var(--tinta-3)" stroke-width="3"/><rect x="15" y="15" width="10" height="10" fill="var(--tinta-3)"/>',
  calibre:'<rect x="6" y="6" width="12" height="28" fill="var(--sol-1)"/><rect x="21" y="10" width="12" height="24" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  sonarr:'<circle cx="20" cy="20" r="14" fill="var(--sol-4)"/><rect x="18" y="7" width="4" height="13" fill="var(--tinta)"/>',
  radarr:'<circle cx="20" cy="20" r="13" fill="none" stroke="var(--tinta)" stroke-width="3"/><circle cx="20" cy="20" r="6" fill="var(--sol-3)"/>',
  lidarr:'<circle cx="14" cy="27" r="8" fill="var(--sol-2)"/><rect x="20" y="6" width="3" height="21" fill="var(--tinta)"/><rect x="20" y="6" width="13" height="3" fill="var(--tinta)"/>',
  prowlarr:'<polygon points="20,5 35,33 5,33" fill="none" stroke="var(--tinta)" stroke-width="3"/><circle cx="20" cy="25" r="5" fill="var(--sol-1)"/>',
  rclone:'<circle cx="20" cy="16" r="10" fill="var(--sol-4)"/><rect x="4" y="30" width="32" height="4" fill="var(--tinta)"/>',
  rsync:'<rect x="5" y="5" width="16" height="16" fill="var(--sol-2)"/><rect x="19" y="19" width="16" height="16" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  webmin:'<rect x="6" y="6" width="12" height="12" fill="var(--sol-3)"/><rect x="22" y="6" width="12" height="12" fill="none" stroke="var(--tinta)" stroke-width="3"/><rect x="6" y="22" width="12" height="12" fill="none" stroke="var(--tinta)" stroke-width="3"/><rect x="22" y="22" width="12" height="12" fill="var(--sol-1)"/>',
  xrdp:'<rect x="4" y="7" width="32" height="20" fill="none" stroke="var(--tinta)" stroke-width="3"/><polygon points="20,27 28,35 12,35" fill="var(--sol-2)"/>',
  nas_familiar:'<rect x="6" y="18" width="36" height="24" fill="var(--sol-2)"/><circle cx="24" cy="14" r="9" fill="none" stroke="var(--tinta)" stroke-width="3"/>',
  multimedia:'<polygon points="10,6 42,24 10,42" fill="var(--sol-3)"/><circle cx="12" cy="24" r="5" fill="var(--tinta)"/>',
  descargas:'<polygon points="6,8 42,8 24,26" fill="var(--sol-1)"/><rect x="6" y="32" width="36" height="8" fill="var(--tinta)"/>',
  todo:'<rect x="4" y="24" width="18" height="18" fill="var(--sol-2)"/><circle cx="33" cy="33" r="9" fill="var(--sol-4)"/><polygon points="24,4 34,20 14,20" fill="var(--sol-3)"/>'
};
const glifo=(k,vb=40)=>`<svg class="glifo" viewBox="0 0 ${vb} ${vb}" aria-hidden="true">${glifos[k]}</svg>`;
const st=(s,txt)=>`<span class="st ${s}">${esc(txt||ST[s])}</span>`;

/* ---------- Dibujo: sol de 4 franjas y suelo en perspectiva ---------- */
function sol(svg,{bandas,subida=0,relleno=[true,true,true,true],rayado=[]}){
  // bandas: proporciones del diámetro, con huecos que crecen hacia abajo (sol synthwave = círculo Bauhaus cortado)
  const r=88,cx=100,hz=200,cy=hz-r*.9;
  const desp=(1-subida)*r*1.55; // 0 = sol entero sobre el horizonte; 1 = casi oculto
  const top=cy-r+desp, alt=[.34,.24,.18,.14], gap=[.03,.034,.038];
  let y=top,out='';
  alt.forEach((a,i)=>{
    const h=a*2*r;
    out+=`<rect x="0" y="${y.toFixed(1)}" width="200" height="${h.toFixed(1)}" fill="var(--sol-${i+1})" fill-opacity="${relleno[i]?1:.18}"/>`;
    if(rayado[i])out+=`<rect x="0" y="${y.toFixed(1)}" width="200" height="${h.toFixed(1)}" fill="url(#rayado)"/>`;
    y+=h+(gap[i]||0)*2*r;
  });
  const id='c'+svg.id;
  svg.innerHTML=`<defs><clipPath id="${id}"><circle cx="${cx}" cy="${cy+desp}" r="${r}"/></clipPath><clipPath id="${id}h"><rect x="0" y="0" width="200" height="${hz}"/></clipPath></defs>
   <g clip-path="url(#${id}h)"><g clip-path="url(#${id})">${out}</g>
   ${relleno.some(x=>!x)?`<circle cx="${cx}" cy="${cy+desp}" r="${r-1}" fill="none" stroke="var(--tinta-3)" stroke-width="1.5" stroke-dasharray="4 5"/>`:''}</g>`;
}
function suelos(){
  document.querySelectorAll('.suelo').forEach(s=>{
    const vx=1200*(+s.dataset.vp/100);let l='';
    for(let x=-1800;x<=3000;x+=150)l+=`<line x1="${vx}" y1="0" x2="${x}" y2="100"/>`;
    for(let k=1;k<=6;k++){const y=100*Math.pow(k/6,2.1);l+=`<line x1="0" y1="${y.toFixed(1)}" x2="1200" y2="${y.toFixed(1)}"/>`;}
    s.innerHTML=l+'<line class="hz" x1="0" y1="1" x2="1200" y2="1"/>';
  });
}

/* ---------- Estado ---------- */
const pendientes=()=>checks.filter(c=>c.st!=='ok');
function peor(et){return checks.filter(c=>c.et===et).reduce((a,c)=>peso[c.st]>peso[a]?c.st:a,'ok');}
function pintaEstado(){
  const p=pendientes(),n=p.length;
  $('#parte').textContent='Parte de hoy, 09:41 · raspberrypi.local';
  $('#h-estado').textContent=n===0?'Todo funciona. Nada pide tu atención.':`Todo funciona, pero ${n===1?'una cosa pide':(['','','dos','tres','cuatro','cinco'][n]||n)+' cosas piden'} tu atención.`;
  $('#lead-estado').textContent=n===0?'Las copias están verificadas y la restauración probada. Puedes cerrar esta página tranquilo.':p.map(c=>c.t).join(' · ')+'. Ninguna afecta a que tus servicios sigan funcionando.';
  $('#acc-estado').innerHTML=n?`<a class="btn pri" href="#salud">Revisar ${n===1?'el aviso':'los avisos'}</a><a class="btn sec" href="#apps">Abrir aplicaciones</a>`:`<a class="btn" href="#salud">Ver comprobaciones</a>`;
  $('#leyenda').innerHTML=etapas.map((e,i)=>{const s=peor(e.id);return `<li><i class="tr" style="background:var(--sol-${i+1})"></i>${st(s,e.n)}<small>${esc(ST[s])}</small></li>`}).join('');
  sol($('#sol-estado'),{subida:1,rayado:etapas.map(e=>['aviso','fallo'].includes(peor(e.id)))});
  const b=$('#badge');b.textContent=n||'';b.hidden=!n;b.setAttribute('aria-label',n+' avisos');
}
const num=n=>(['ninguno','uno','dos','tres','cuatro','cinco','seis'][n]||String(n));
const cap1=t=>t.charAt(0).toUpperCase()+t.slice(1);
const fmtCap=c=>c>=1000?String(c/1000).replace('.',',')+' TB':c+' GB';
const usado=d=>{const u=d.cap*d.uso/100;return d.cap>=1000?(u/1000).toFixed(1).replace('.',',')+' TB':Math.round(u)+' GB';};
const dl=rows=>rows.map(([t,d])=>`<div><dt>${t}</dt><dd>${d}</dd></div>`).join('');
function pintaResumen(){
  const inst=apps.filter(a=>a.st!=='no'),act=apps.filter(a=>a.st==='ok'),par=apps.filter(a=>a.st==='parado');
  const cif=[['29',' días','Encendido','desde el 10 nov'],['18',' %','Procesador','43 °C'],['2,7',' / 4 GB','Memoria','68 % en uso'],[String(act.length),' / '+inst.length,'Servicios',par.length?`${par.length} parado${par.length>1?'s':''} por ti`:'todos en marcha'],['04:00','','Última copia local','correcta']];
  $('#cifras').innerHTML=cif.map(c=>`<div class="cifra"><b>${c[0]}<small>${c[1]}</small></b><span>${c[2]}</span><em>${c[3]}</em></div>`).join('');
  $('#servicios').innerHTML=['samba','plex','trans','sonarr','amule'].map(id=>apps.find(a=>a.id===id)).map(a=>{const [s,t]=ocupado[a.id]?['info',ocupado[a.id]]:estApp[a.st];return `<div class="fila${a.st==='parado'?' parado':''}">${glifo(a.g||a.id)}<div><strong>${esc(a.n)}</strong><small>${esc(a.d)}</small></div>${st(s,t)}</div>`}).join('');
  $('#trabajos-lista').innerHTML=jobs.slice(0,4).map(t=>`<div class="trab"><code>${t.id}</code><strong>${esc(t.desc)}</strong><time>${esc(t.ini)}</time>${stJob(t.st)}</div>`).join('');
  $('#discos-lista').innerHTML=disks.filter(d=>d.st==='ok').map(d=>`<div class="disco"><div class="l"><strong>${esc(d.n)}</strong><b class="dato">${d.uso} %</b></div><span style="font-size:14px;color:var(--tinta-3)">${esc(d.m==='/'?d.mod:d.m)} · ${fmtCap(d.cap)}</span><div class="meter${d.uso>85?' alto':''}" role="img" aria-label="${d.uso} % ocupado"><i style="width:${d.uso}%"></i></div></div>`).join('');
  const sv=checks.find(c=>c.id==='serv');
  sv.d=`${act.length} de ${act.length} servicios en marcha contestan en su puerto.`+(par.length?` ${par.map(a=>a.n).join(' y ')} ${par.length>1?'están parados porque tú los paraste':'está parado porque tú lo paraste'}.`:'');
  const nm=disks.filter(d=>d.st==='ok').length;checks.find(c=>c.id==='disc').d=`Los ${num(nm)} discos de fstab están montados y responden.`;
}
function pintaCopias(){
  const nube=checks.find(c=>c.id==='nube');
  $('#copias-lista').innerHTML=`<div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>Local · rsync</strong><small>hoy 04:00 · 5 versiones</small></div>${st('ok')}</div>
  <div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>Nube · Google Drive</strong><small>hoy 05:00 · ${nube.st==='ok'?'verificada':'sin verificar'}</small></div>${st(nube.st)}</div>
  <div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>Próxima copia</strong><small>mañana 04:00</small></div>${st('info','Programada')}</div>`;
}

/* ---------- Salud ---------- */
let filtro='todas';const enCurso={};
function pintaSalud(){
  const c={ok:0,aviso:0,fallo:0,pend:0};checks.forEach(x=>c[x.st]++);
  const partes=[];if(c.ok)partes.push(`${c.ok} correctas`);if(c.aviso)partes.push(`${c.aviso} ${c.aviso>1?'piden':'pide'} atención`);if(c.fallo)partes.push(`${c.fallo} con fallo`);if(c.pend)partes.push(`${c.pend} pendiente${c.pend>1?'s':''}`);
  $('#h-salud').textContent=`${checks.length} comprobaciones: ${partes.join(', ')}.`;
  $('#salud-hora').textContent='Último diagnóstico: hoy '+horaDiag;
  const forma={ok:'<circle cx="22" cy="22" r="16" fill="var(--ok)"/>',aviso:'<polygon points="22,4 40,40 4,40" fill="var(--aviso)"/>',fallo:'<rect x="6" y="6" width="32" height="32" fill="var(--fallo)"/>',pend:'<circle cx="22" cy="22" r="14" fill="none" stroke="var(--pendiente)" stroke-width="4"/>'};
  const ord=[...checks].sort((a,b)=>peso[b.st]-peso[a.st]);
  $('#linea').innerHTML=ord.map(x=>`<div><svg viewBox="0 0 44 44">${forma[x.st]}</svg>${esc(x.c)}</div>`).join('');
  const fs=[['todas','Todas',checks.length],['aviso','Atención',c.aviso+c.fallo],['pend','Pendientes',c.pend],['ok','Correctas',c.ok]];
  $('#filtros').innerHTML=fs.map(f=>`<button type="button" class="filtro" data-f="${f[0]}" aria-pressed="${filtro===f[0]}">${f[0]==='todas'?'':`<span class="st ${f[0]}" aria-hidden="true"></span>`}${f[1]} <span class="dato">${f[2]}</span></button>`).join('');
  const vis=ord.filter(x=>filtro==='todas'||x.st===filtro||(filtro==='aviso'&&x.st==='fallo'));
  $('#checks').innerHTML=vis.map(x=>`<article class="chk"><div>${st(x.st)}<h3>${esc(x.t)}</h3><p>${esc(x.d)}</p>${x.imp&&x.st!=='ok'?`<p class="imp"><b>Por qué importa:</b> ${esc(x.imp)}</p>`:''}${enCurso[x.id]!==undefined?`<div class="prog" role="progressbar" aria-label="Progreso" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${enCurso[x.id]}"><i style="width:${enCurso[x.id]}%"></i></div>`:''}</div>
    <div class="lado"><small>${esc(x.hora)}</small>${x.acc&&x.st!=='ok'?`<button class="btn${x.st==='aviso'?' pri':''}" type="button" data-acc="${x.id}" ${enCurso[x.id]!==undefined?'disabled':''}>${esc(x.acc)}</button>`:''}</div></article>`).join('')||`<p class="vacio">Nada en este estado. Elige otro filtro.</p>`;
}
let horaDiag='09:41';
let nj=0x4c30;
const hhmm=()=>{const d=new Date();return String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0');};
function tostada(html){const c=$('#tostadas'),t=document.createElement('div');t.className='tostada';t.innerHTML=html;c.append(t);while(c.children.length>3)c.firstElementChild.remove();setTimeout(()=>t.remove(),4500);}
function newJob(op,desc,params={}){const j={id:'j_'+(nj++).toString(16),op,desc,params,st:'run',ini:'hoy '+hhmm(),t0:Date.now(),dur:'',diag:'En curso.'};jobs.unshift(j);tostada(`Trabajo <code>${j.id}</code> creado: ${esc(desc)} (simulado).`);return j;}
function endJob(j,s,diag){j.st=s;j.diag=diag;j.dur=Math.max(1,Math.round((Date.now()-j.t0)/1000))+' s';tostada(`<code>${j.id}</code> terminó: ${esc(j.desc)} · ${esc(ST[s].toLowerCase())}.`);}
function stJob(s){return s==='run'?st('info','En curso'):st(s);}
const prog=p=>p===undefined?'':`<div class="prog" role="progressbar" aria-label="Progreso" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p}"><i style="width:${p}%"></i></div>`;
function simula(id){
  const x=checks.find(c=>c.id===id);if(enCurso[id]!==undefined)return;
  const j=newJob(id==='nube'?'backup.verify':'backup.restore_test',x.acc,id==='nube'?{target:'gdrive'}:{file:'/etc/samba/smb.conf',to:'tmp'});
  enCurso[id]=0;todo();
  let p=0;const tick=setInterval(()=>{p+=25;enCurso[id]=p;
    if(p>=100){clearInterval(tick);delete enCurso[id];x.st='ok';x.hora='hoy '+hhmm();
      x.d=id==='nube'?'rclone confirmó 18 412 ficheros, los mismos que la copia local.':'Se restauró /etc/samba/smb.conf en una carpeta temporal y coincide con el original.';
      endJob(j,'ok',x.d);}
    todo();},600);
}

/* ---------- Aplicaciones ---------- */
let fApps='todas',qApps='';
const cats=['Archivos','Multimedia','Descargas','Copias','Sistema'];
function appFila(a){
  const b=ocupado[a.id];const [s,t]=b?['info',b]:estApp[a.st];let bts='';
  if(!b){
    if(a.st==='ok')bts=(a.p.startsWith(':')?`<button class="btn mini sec" type="button" data-app="${a.id}" data-op="abrir">Abrir</button>`:'')+`<button class="btn mini" type="button" data-app="${a.id}" data-op="parar">Parar</button>`;
    if(a.st==='parado')bts=`<button class="btn mini" type="button" data-app="${a.id}" data-op="arrancar">Arrancar</button>`;
    if(a.st==='no')bts=`<button class="btn mini pri" type="button" data-app="${a.id}" data-op="instalar">Instalar</button>`;
  }
  return `<div class="fila app${a.st==='parado'?' parado':''}">${glifo(a.g||a.id)}<div><strong>${esc(a.n)}</strong><small>${esc(a.d)}</small><span class="p">${esc(a.p)}</span></div>${st(s,t)}<div class="bts">${bts}</div></div>`;
}
function pintaApps(){
  const inst=apps.filter(a=>a.st!=='no').length,act=apps.filter(a=>a.st==='ok').length,par=apps.filter(a=>a.st==='parado').length;
  $('#h-apps').textContent=`${act} aplicaciones funcionando${par?`, ${par} parada${par>1?'s':''} por ti`:''}.`;
  $('#f-apps').innerHTML=[['todas','Todas',apps.length],['inst','Instaladas',inst],['disp','Disponibles',apps.length-inst]].map(f=>`<button type="button" class="filtro" data-fa="${f[0]}" aria-pressed="${fApps===f[0]}">${f[1]} <span class="dato">${f[2]}</span></button>`).join('');
  const q=qApps.trim().toLowerCase();
  const vis=apps.filter(a=>(fApps==='todas'||(fApps==='inst')===(a.st!=='no'))&&(a.n+' '+a.d+' '+a.cat).toLowerCase().includes(q));
  $('#apps-lista').innerHTML=cats.map(c=>{const l=vis.filter(a=>a.cat===c);return l.length?`<div class="cat"><div class="cab"><h2>${c}</h2><span class="cuenta dato">${l.length}</span></div>${l.map(appFila).join('')}</div>`:''}).join('')||`<p class="vacio">Ninguna aplicación coincide con «${esc(qApps)}». Prueba con otra palabra.</p>`;
}
function appAccion(id,op){
  const a=apps.find(x=>x.id===id);
  if(op==='abrir'){tostada(`En la Pi real se abriría <code>http://raspberrypi.local${esc(a.p)}</code> en otra pestaña.`);return;}
  const c={parar:['app.stop','Parar '+a.n,'Parando…','parado',1200,'Servicio detenido. No arrancará al reiniciar la Pi.'],
    arrancar:['app.start','Arrancar '+a.n,'Arrancando…','ok',1400,`En marcha y respondiendo en el puerto ${a.p.slice(1)}.`],
    instalar:['app.install','Instalar '+a.n,'Instalando…','ok',2600,`Instalada. Puerto ${a.p.slice(1)} abierto solo para la red de casa.`]}[op];
  const j=newJob(c[0],c[1],{app_id:a.id});ocupado[id]=c[2];todo();
  setTimeout(()=>{delete ocupado[id];a.st=c[3];endJob(j,'ok',c[5]);todo();document.querySelector(`#apps-lista [data-app="${id}"]`)?.focus();},c[4]);
}

/* ---------- Discos ---------- */
const P={abierto:false,rol:'Descargas',ejec:undefined};
function pintaDiscos(){
  const ok=disks.filter(d=>d.st==='ok'),nuevo=disks.find(d=>d.st==='nuevo');
  $('#h-discos').textContent=nuevo?`${cap1(num(ok.length))} discos funcionando y uno nuevo sin preparar.`:`${cap1(num(ok.length))} discos montados y funcionando.`;
  const max=Math.max(...disks.map(d=>d.cap)),ord=[...disks].sort((a,b)=>b.cap-a.cap);
  $('#escala').innerHTML=ord.map(d=>`<div class="esc"><strong>${esc(d.n)}</strong><div class="pista"><div class="caja${d.st==='nuevo'?' nuevo':''}" style="width:${Math.max(2,d.cap/max*100)}%"><i style="width:${d.uso}%"></i></div></div><b>${usado(d)} / ${fmtCap(d.cap)}</b></div>`).join('');
  $('#escala').setAttribute('aria-label','Capacidad a escala. '+ord.map(d=>`${d.n}: ${usado(d)} usados de ${fmtCap(d.cap)}`).join('. '));
  $('#discos-det').innerHTML=disks.map(d=>`<div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>${esc(d.n)}${d.rol&&d.rol!==d.n?` <span class="rol">· rol ${esc(d.rol.toLowerCase())}</span>`:''}</strong><small class="dato">${esc(d.mod)} · /dev/${d.dev} · ${d.fs} · ${d.m||'sin montar'}</small></div>${d.st==='nuevo'?`<div class="bts">${st('info','Sin preparar')}${P.ejec===undefined?`<button class="btn mini pri" type="button" id="btn-prep" aria-expanded="${P.abierto}" aria-controls="preparar">Preparar disco</button>`:''}</div>`:st('ok','Montado')}</div>`).join('');
  pintaPreparar();
}
function pintaPreparar(){
  const box=$('#preparar'),d=disks.find(x=>x.id==='new');
  box.hidden=!P.abierto;if(!P.abierto){box.dataset.v='';return;}
  if(P.ejec!==undefined){box.dataset.v='';box.innerHTML=`<h2 id="h-prep">Preparando el disco…</h2><p style="margin-top:8px">Formateando en ext4 y montando en <span class="dato">/media/${esc(P.rol)}</span>. No desconectes el disco.</p>${prog(P.ejec)}`;return;}
  if(box.dataset.v==='form')return; // no rehacer el formulario mientras se escribe
  box.dataset.v='form';
  box.innerHTML=`<h2 id="h-prep" tabindex="-1">Preparar ${esc(d.mod)} (${fmtCap(d.cap)})</h2>
   <p>${st('fallo','Se borrará todo lo que contiene este disco.')}</p>
   <dl class="rev">${dl([['Dispositivo','<span class="dato">/dev/sdc · USB 3</span>'],['Número de serie','<span class="dato">NA9W3K9</span>'],['Contenido ahora','1 partición NTFS con 212 GB usados: «Fotos 2019», «Música», «Varios»'],['Después',`ext4, montado en <span class="dato" id="prep-dest">/media/${esc(P.rol)}</span>; solo tu usuario puede escribir`]])}</dl>
   <fieldset class="opciones"><legend>¿Para qué lo vas a usar?</legend>${['Descargas','Música','Fotos'].map(r=>`<label><input type="radio" name="rol" value="${r}" ${P.rol===r?'checked':''}>${r}</label>`).join('')}</fieldset>
   <div class="campo"><label for="conf">Para confirmar, escribe los 4 últimos caracteres del número de serie</label><input id="conf" class="dato" autocomplete="off" spellcheck="false" maxlength="4" aria-describedby="conf-a"><span class="ayuda" id="conf-a">Son <b class="dato">W3K9</b> y también están en la etiqueta del disco. Así te aseguras de borrar el disco que tienes delante.</span></div>
   <div class="acciones" style="margin-top:24px"><button class="btn peligro" type="button" id="prep-ok" disabled>Borrar y preparar</button><button class="btn sec" type="button" id="prep-no">Cancelar</button></div>`;
}
function preparar(){
  const d=disks.find(x=>x.id==='new');
  const j=newJob('storage.prepare','Preparar '+d.mod,{device:'sdc',role:P.rol.toLowerCase(),confirm_token:'[oculto]'});
  P.ejec=0;pintaDiscos();
  const t=setInterval(()=>{P.ejec+=20;
    if(P.ejec>=100){clearInterval(t);P.ejec=undefined;P.abierto=false;Object.assign(d,{n:P.rol,rol:P.rol,fs:'ext4',m:'/media/'+P.rol,uso:0,st:'ok',dev:'sdc1'});
      endJob(j,'ok',`Formateado en ext4 y montado en /media/${P.rol}. Se guardó una copia de fstab antes de cambiarlo.`);todo();$('#h-discos').focus();return;}
    pintaDiscos();},600);
}

/* ---------- Copias ---------- */
const BASE=new Date(2026,11,9),MES=['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic'];
const dias=Array.from({length:28},(_,i)=>{const d=new Date(BASE);d.setDate(d.getDate()-27+i);return d.getDate()+' '+MES[d.getMonth()];});
const forma10={ok:'<circle cx="5" cy="5" r="4" fill="var(--ok)"/>',aviso:'<polygon points="5,.5 9.6,9.2 .4,9.2" fill="var(--aviso)"/>',fallo:'<rect x="1" y="1" width="8" height="8" fill="var(--fallo)"/>',pend:'<circle cx="5" cy="5" r="3.3" fill="none" stroke="var(--pendiente)" stroke-width="1.4"/>'};
let copiando=false,ultLocal='hoy 04:00 · 3,4 GB en 6 min';
function pintaCopiasVista(){
  const nube=checks.find(c=>c.id==='nube'),rest=checks.find(c=>c.id==='rest');
  $('#h-copias').textContent=nube.st==='ok'?'Tus copias están al día y verificadas.':'La copia local está al día. La de la nube, sin verificar.';
  $('#lead-copias').textContent=rest.st==='ok'?'La última prueba de restauración salió bien: las copias sirven.':'Todavía no has probado a restaurar ninguna copia. Es lo único que demuestra que sirven.';
  const fila=(n,ests,res)=>`<div class="cal-fila"><div><strong>${n}</strong><small>${res}</small></div><div class="dias" aria-hidden="true">${ests.map((s,i)=>`<svg viewBox="0 0 10 10"><title>${dias[i]}: ${ST[s]}</title>${forma10[s]}</svg>`).join('')}</div></div>`;
  const nu=dias.map((d,i)=>d==='27 nov'?'fallo':i===27?nube.st:'ok'),nOk=nu.filter(x=>x==='ok').length;
  $('#cal').innerHTML=fila('Local',dias.map(()=>'ok'),'28 de 28 correctas')+fila('Nube',nu,`${nOk} correctas · 1 fallo el 27 nov (sin internet)${nube.st!=='ok'?' · hoy sin verificar':''}`)+`<div class="cal-eje" aria-hidden="true"><span>${dias[0]}</span><span>hoy</span></div>`;
  $('#cp-local').innerHTML=`<div class="cab"><h2>Local · rsync</h2>${copiando?st('info','Copiando…'):st('ok')}</div><dl class="rev sin-borde">${dl([['Destino','Disco Copias · <span class="dato">/media/Backup</span>'],['Qué copia','La configuración de cada aplicación y la carpeta Familia'],['Cuándo','Cada noche a las 04:00'],['Guarda','5 versiones; la más antigua es del 5 dic'],['Última',esc(ultLocal)]])}</dl><div class="acciones" style="margin-top:20px"><button class="btn" type="button" id="copiar" ${copiando?'disabled':''}>Copiar ahora</button></div>`;
  $('#cp-nube').innerHTML=`<div class="cab"><h2>Nube · rclone</h2>${st(nube.st)}</div><dl class="rev sin-borde">${dl([['Destino','Google Drive · carpeta Confitura'],['Cifrado','Sí, antes de salir de casa'],['Cuándo','Cada noche a las 05:00'],['Credenciales','Guardadas en la Pi; nunca se muestran'],['Última',`hoy 05:00 · 2,1 GB · ${nube.st==='ok'?'verificada':'sin verificar'}`]])}</dl>${prog(enCurso.nube)}<div class="acciones" style="margin-top:20px">${nube.st!=='ok'&&enCurso.nube===undefined?'<button class="btn pri" type="button" data-acc="nube">Verificar la copia</button>':''}</div>`;
  $('#cp-rest').innerHTML=`<div class="cab"><h2>Prueba de restauración</h2>${st(rest.st)}</div><p style="margin-top:12px;max-width:62ch">Restaura un fichero de configuración en una carpeta temporal y lo compara con el original. No toca nada de lo que usas.</p>${rest.st==='ok'?`<p class="imp" style="margin-top:8px;color:var(--tinta)"><b>Resultado:</b> ${esc(rest.d)}</p>`:''}${prog(enCurso.rest)}<div class="acciones" style="margin-top:20px">${enCurso.rest===undefined?`<button class="btn" type="button" data-acc="rest">${rest.st==='ok'?'Repetir la prueba':'Probar restauración'}</button>`:''}</div>`;
}
function copiarAhora(){copiando=true;const j=newJob('backup.local','Copia local',{trigger:'manual'});todo();
  setTimeout(()=>{copiando=false;ultLocal=`hoy ${hhmm()} · 120 MB en 2 s`;endJob(j,'ok','rsync: 37 ficheros cambiados, 120 MB. Retención sin cambios: 5 versiones.');todo();$('#copiar')?.focus();},2200);}

/* ---------- Trabajos ---------- */
let fTrab='todos';const abiertos=new Set();
function pintaTrabajos(){
  const c={run:0,ok:0,aviso:0,fallo:0};jobs.forEach(j=>c[j.st]++);
  const partes=[`${c.ok} correcto${c.ok!==1?'s':''}`];if(c.aviso)partes.push(`${c.aviso} con aviso`);if(c.fallo)partes.push(`${c.fallo} con fallo`);if(c.run)partes.push(`${c.run} en curso`);
  $('#h-trab').textContent=`${jobs.length} trabajos: ${partes.join(', ')}.`;
  $('#f-trab').innerHTML=[['todos','Todos',jobs.length],['run','En curso',c.run],['revisar','Con aviso o fallo',c.aviso+c.fallo],['ok','Correctos',c.ok]].map(f=>`<button type="button" class="filtro" data-ft="${f[0]}" aria-pressed="${fTrab===f[0]}">${f[1]} <span class="dato">${f[2]}</span></button>`).join('');
  const vis=jobs.filter(j=>fTrab==='todos'||j.st===fTrab||(fTrab==='revisar'&&(j.st==='aviso'||j.st==='fallo')));
  $('#trab-lista').innerHTML=vis.map(j=>`<details class="job" data-id="${j.id}" ${abiertos.has(j.id)?'open':''}><summary><code>${j.id}</code><span class="jd"><strong>${esc(j.desc)}</strong><small class="dato">${esc(j.op)}</small></span><time>${esc(j.ini)}${j.dur?' · '+esc(j.dur):''}</time>${stJob(j.st)}</summary><dl class="rev">${dl([['Operación',`<span class="dato">${esc(j.op)}</span>`],['Parámetros',`<span class="dato">${esc(JSON.stringify(j.params||{}))}</span>`],['Diagnóstico',esc(j.diag)]])}</dl></details>`).join('')||'<p class="vacio">No hay trabajos en este estado.</p>';
}

/* ---------- Ajustes ---------- */
const U={fase:'aldia',paso:-1};
const sesiones=[{n:'Este navegador',d:'Firefox · portátil · ahora',actual:true},{n:'Móvil',d:'Safari · iPhone · hace 2 días'}];
const pasosU=[['Comprobar','Versión nueva y espacio libre'],['Guardar instantánea','Copia de la configuración para poder volver atrás'],['Aplicar','Instala la versión y migra la configuración'],['Verificar','Repite el diagnóstico de Salud']];
function temaGuardado(){try{return localStorage.getItem('cr-tema')||'dark'}catch(e){return 'dark'}}
function pintaAjustes(){
  const g=temaGuardado();
  const sw={dark:['#1e1e2e','#cdd6f4','#fab387','#cba6f7'],light:['#eff1f5','#4c4f69','#fe640b','#8839ef'],auto:['#1e1e2e','#fab387','#eff1f5','#fe640b']};
  $('#temas').innerHTML='<legend class="sr">Tema</legend>'+[['dark','Mocha','Oscuro. El predeterminado.'],['light','Latte','Claro, para leer de día.'],['auto','Como el dispositivo','Cambia solo con el modo claro u oscuro de tu sistema.']].map(t=>`<label class="perfil tema-op"><input type="radio" name="tema-op" value="${t[0]}" ${g===t[0]?'checked':''}><span class="sw" aria-hidden="true">${sw[t[0]].map(c=>`<i style="background:${c}"></i>`).join('')}</span><strong>${t[1]}</strong><span>${t[2]}</span></label>`).join('');
  pintaSeg();pintaUpd();
}
function pintaSeg(){
  $('#seg').innerHTML=[['ok','Solo la red de casa','El panel no se puede abrir desde internet.'],['ok','HTTPS con certificado propio','Se creó en el primer arranque.'],['info','Acceso desde fuera de casa','Llegará como opción aparte, con VPN.']].map(r=>`<div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>${r[1]}</strong><small>${r[2]}</small></div>${st(r[0],r[0]==='ok'?'Activo':'Desactivado')}</div>`).join('')
   +'<h3 class="sub">Sesiones abiertas</h3>'+sesiones.map((x,i)=>`<div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>${esc(x.n)}</strong><small>${esc(x.d)}</small></div>${x.actual?st('ok','Esta sesión'):`<button class="btn mini" type="button" data-ses="${i}">Cerrar sesión</button>`}</div>`).join('')
   +'<div class="acciones" style="margin-top:20px"><button class="btn sec" type="button" id="cambiar-pw">Cambiar contraseña</button></div>';
}
function pintaUpd(){
  const f=U.fase;
  const cab={aldia:st('ok','Al día'),buscando:st('info','Buscando…'),hay:st('aviso','Versión 1.1.0 disponible'),act:st('info','Actualizando…'),hecho:st('ok','Actualizado')}[f];
  let h=`<div class="fila" style="grid-template-columns:minmax(0,1fr) auto"><div><strong>Confitura ${f==='hecho'?'1.1.0':'1.0.0'}</strong><small>${f==='hecho'?'Actualizada hoy':'Última comprobación: hoy 04:10'}</small></div>${cab}</div>`;
  if(f==='hay')h+='<p style="margin-top:12px">Novedades: la prueba de restauración se programa sola cada mes y el asistente recuerda dónde lo dejaste.</p>';
  h+=`<ol class="etapas">${pasosU.map((p,i)=>{const s=f==='hecho'||(f==='act'&&i<U.paso)?'ok':(f==='act'&&i===U.paso)?'info':'pend';return `<li><i class="tr" style="background:var(--sol-${i+1})"></i><div><strong>${p[0]}</strong><small>${p[1]}</small></div>${st(s,s==='ok'?'Hecho':s==='info'?'En curso':'En espera')}</li>`}).join('')}</ol>`;
  const b={aldia:'<button class="btn" type="button" id="upd-buscar">Buscar actualizaciones</button>',hay:'<button class="btn pri" type="button" id="upd-aplicar">Actualizar a 1.1.0</button>'}[f]||'';
  h+=`<div class="acciones" style="margin-top:20px">${b}</div><p class="nota">Una sola vía de actualización. Si «Verificar» falla, se vuelve a la instantánea.</p>`;
  $('#upd').innerHTML=h;
}
function buscarUpd(){U.fase='buscando';const j=newJob('update.check','Buscar actualizaciones');pintaUpd();todo();
  setTimeout(()=>{U.fase='hay';endJob(j,'ok','Disponible la 1.1.0 (12 MB). Hay espacio libre de sobra.');pintaUpd();todo();$('#upd-aplicar')?.focus();},1200);}
function aplicarUpd(){U.fase='act';U.paso=0;const j=newJob('update.apply','Actualizar Confitura a 1.1.0',{version:'1.1.0'});pintaUpd();todo();
  const t=setInterval(()=>{U.paso++;if(U.paso>=4){clearInterval(t);U.fase='hecho';endJob(j,'ok','Instantánea guardada; 1.1.0 aplicada; el diagnóstico no cambia.');todo();}pintaUpd();},1000);}

/* ---------- Asistente ---------- */
const pasosA=['Emparejar','Cuenta','Perfil','Revisar','Aplicar'];
// Mismos perfiles que forge/catalog.json. Una prueba comprueba que coinciden.
const perfiles=[
  {id:'nas_familiar',n:'NAS familiar',d:'Carpetas compartidas para toda la casa y copia local diaria.',copia:true,apps:['samba']},
  {id:'multimedia',n:'Multimedia',d:'Tus películas y series en la tele, carpetas compartidas y copia local diaria.',copia:true,apps:['samba', 'plex']},
  {id:'descargas',n:'Descargas',d:'Series y películas que se buscan, descargan y ordenan solas.',copia:false,apps:['transmission', 'prowlarr', 'sonarr', 'radarr', 'bazarr']},
  {id:'todo',n:'Todo',d:'Lo anterior, más música, libros y DLNA.',copia:true,apps:['samba', 'plex', 'minidlna', 'kavita', 'calibre', 'transmission', 'prowlarr', 'sonarr', 'radarr', 'lidarr', 'bazarr']}
];
const opciones = {
  samba: 'Samba',
  plex: 'Plex',
  minidlna: 'MiniDLNA',
  kavita: 'Kavita',
  calibre: 'Calibre',
  transmission: 'Transmission',
  prowlarr: 'Prowlarr',
  sonarr: 'Sonarr',
  radarr: 'Radarr',
  lidarr: 'Lidarr',
  bazarr: 'Bazarr'
};
function seleccionInicial(perfil) {
  return perfiles.find(p => p.id === perfil).apps.slice();
}
function casillas() {
  return Object.entries(opciones).map(([id, nombre]) =>
    `<label><input type="checkbox" name="app" value="${id}" ${A.apps.includes(id) ? 'checked' : ''}> ${nombre}</label>`
  ).join('') + `<label><input type="checkbox" name="copia" ${A.copia ? 'checked' : ''}> Copia local diaria</label>`;
}
const A={apps:seleccionInicial('multimedia'),copia:true,paso:0,host:'raspberrypi',usuario:'familia',zona:'Europe/Madrid',perfil:'multimedia',aplicando:-1,hecho:false};
const hostOk=v=>/^[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,46}[a-zA-Z0-9])?$/.test(v);
function pintaAsis(){
  $('#pasos').innerHTML=pasosA.map((p,i)=>`<li${i===A.paso?' aria-current="step"':''} class="${i<A.paso?'hecho':''}"><b>${i+1}</b>${p}</li>`).join('');
  const P=perfiles.find(p=>p.id===A.perfil);let h='';
  if(A.paso===0)h=`<h1 id="h-asis">Empareja este navegador con tu Pi</h1><p class="lead">Introduce el código de un solo uso que aparece en la terminal al terminar el script de instalación por SSH.</p>
    <div class="campo"><label for="cod">Código de emparejamiento</label><input id="cod" class="dato" value="K7Q2-9MXD" disabled aria-describedby="cod-a"><span class="ayuda" id="cod-a">En la demo viene relleno. En la Pi real caduca tras el alta.</span></div>
    <div class="aviso-caja">La conexión usa HTTPS con un certificado propio de la Pi. Tu navegador avisará la primera vez; es lo esperado.</div>`;
  if(A.paso===1)h=`<h1 id="h-asis">Crea tu cuenta y pon nombre al servidor</h1><p class="lead">No hay usuario ni contraseña de fábrica. La cuenta que crees aquí es la única que puede cambiar el servidor.</p>
    <div class="campo"><label for="usr">Tu usuario</label><input id="usr" value="${esc(A.usuario)}" autocomplete="username"></div>
    <div class="campo"><label for="pw">Contraseña</label><input id="pw" type="password" disabled placeholder="No se pide en la demo" aria-describedby="pw-a"><span class="ayuda" id="pw-a">Mínimo 12 caracteres. Nunca se muestra ni se guarda en claro.</span></div>
    <div class="campo"><label for="host">Nombre del servidor</label><input id="host" value="${esc(A.host)}" aria-describedby="host-a host-e" spellcheck="false"><span class="ayuda" id="host-a">Así lo verás en la red: <span class="dato" id="host-v">${esc(A.host)}.local</span></span><span class="err" id="host-e" ${hostOk(A.host)?'hidden':''}>Usa de 1 a 48 letras, números, puntos o guiones, sin espacios.</span></div>
    <div class="campo"><label for="tz">Zona horaria</label><select id="tz"><option>Europe/Madrid</option><option>Atlantic/Canary</option><option>Europe/Lisbon</option><option>America/Mexico_City</option></select></div>`;
  if(A.paso===2)h=`<h1 id="h-asis">¿Para qué vas a usar tu Pi?</h1><p class="lead">Elige un perfil y ajusta la selección. Si desmarcas todo, empezarás solo con Confitura.</p>
    <fieldset class="perfiles"><legend class="sr">Perfil</legend>${perfiles.map(p=>`<label class="perfil"><input type="radio" name="perfil" value="${p.id}" ${p.id===A.perfil?'checked':''}><svg viewBox="0 0 48 48" aria-hidden="true">${glifos[p.id]}</svg><strong>${p.n}</strong><span>${p.d}</span></label>`).join('')}</fieldset>
    <fieldset class="seleccion"><legend>Aplicaciones y copias</legend>
      <div id="opciones">${casillas()}</div>
    </fieldset>`;
  if(A.paso===3)h=`<h1 id="h-asis">Revisa antes de aplicar</h1><p class="lead">Hasta que pulses «Aplicar» no se ha cambiado nada en la Pi.</p>
    <dl class="rev"><div><dt>Servidor</dt><dd class="dato">${esc(A.host)}.local</dd></div><div><dt>Cuenta</dt><dd>${esc(A.usuario)} · sin contraseña en la demo</dd></div><div><dt>Perfil</dt><dd>${P.n}</dd></div><div><dt>Se instalará</dt><dd>${A.apps.map(id => opciones[id]).join(', ') || 'Solo Confitura'}</dd></div><div><dt>Copias</dt><dd>${A.copia ? 'Copia local diaria' : 'Sin copias'}</dd></div><div><dt>Discos</dt><dd>La demo no modifica discos.</dd></div><div><dt>Red</dt><dd>Cortafuegos activo; panel solo en la red de casa</dd></div><div><dt>Zona horaria</dt><dd>${esc(A.zona)}</dd></div></dl>`;
  if(A.paso===4){
    const est=i=>A.hecho||i<A.aplicando?'ok':i===A.aplicando?'info':'pend';
    const txt=i=>A.hecho||i<A.aplicando?'Hecho':i===A.aplicando?'En curso':'En espera';
    h=`<h1 id="h-asis">${A.hecho?'Listo. Tu servidor está en marcha.':A.aplicando<0?'Todo preparado':'Configurando tu Pi…'}</h1>
    <p class="lead">${A.hecho?'Las cuatro franjas del sol están completas: cada una es una etapa terminada. A partir de ahora lo verás todo en Estado.':'Se crea un trabajo <span class="dato">setup.apply</span> con cuatro etapas. Puedes cerrar esta página: el trabajo sigue en la Pi.'}</p>
    <ol class="etapas" aria-live="polite">${etapas.map((e,i)=>`<li><i class="tr" style="background:var(--sol-${i+1})"></i><div><strong>${e.n}</strong><small>${e.d}</small></div>${st(est(i),txt(i))}</li>`).join('')}</ol>`;
  }
  $('#paso').innerHTML=h;
  $('#atras').hidden=A.paso===0||A.aplicando>=0;
  const sig=$('#sig');sig.disabled=A.aplicando>=0&&!A.hecho;
  sig.textContent=A.paso===3?'Aplicar configuración':A.paso===4?(A.hecho?'Ir a Estado':A.aplicando<0?'Empezar':'Aplicando…'):'Continuar';
  const sub=A.paso===4?1:[.45,.6,.75,.9][A.paso];
  sol($('#sol-asis'),{subida:sub,relleno:etapas.map((e,i)=>A.hecho||i<A.aplicando)});
  $('#asis-pie').textContent=A.paso<4?`Paso ${A.paso+1} de 5 · el sol sube con cada paso`:A.hecho?'4 de 4 etapas completas':`Etapa ${Math.max(0,A.aplicando)+ (A.aplicando<0?0:1)} de 4`;
  const tz=$('#tz');if(tz)tz.value=A.zona;
}
function aplicar(){
  A.aplicando=0;const j=newJob('setup.apply','Configuración inicial',{profile:A.perfil,apps:A.apps.slice(),hostname:A.host});pintaAsis();todo();
  const paso=()=>{A.aplicando++;if(A.aplicando>=4){A.hecho=true;endJob(j,'ok','Cuatro etapas completadas: sistema, red, servicios y mantenimiento.');todo();}pintaAsis();if(!A.hecho)setTimeout(paso,1100);};
  setTimeout(paso,1100);
}

/* ---------- Sistema visual: muestras con contraste calculado ---------- */
function lum(rgb){const v=rgb.match(/\d+(\.\d+)?/g).slice(0,3).map(n=>{n/=255;return n<=.03928?n/12.92:((n+.055)/1.055)**2.4});return .2126*v[0]+.7152*v[1]+.0722*v[2];}
const ORIGEN={noche:['crust','crust'],fondo:['base','base'],plano:['mantle','mantle'],elevado:['surface0','blanco (ajuste: los campos destacan)'],regla:['surface1','surface1'],
 tinta:['text','text'],'tinta-2':['subtext1','subtext1'],'tinta-3':['subtext0','subtext0 + 16 % crust (AA)'],'borde-control':['overlay1','subtext0'],
 'sol-1':['yellow','yellow'],'sol-2':['peach','peach'],'sol-3':['red','red'],'sol-4':['mauve','mauve'],accion:['peach','peach'],
 ok:['green','green + 34 % crust (AA)'],aviso:['yellow','yellow + 44 % crust (AA)'],fallo:['red','red + 8 % crust (AA)'],pendiente:['lavender','lavender + 38 % crust (AA)'],info:['sapphire','sapphire + 38 % crust (AA)'],foco:['pink','mauve + 10 % crust']};
function leerTema(t){
  const root=document.documentElement,prev=root.getAttribute('data-theme');root.setAttribute('data-theme',t);
  const cs=getComputedStyle(root),probe=document.createElement('i');document.body.append(probe);const out={};
  for(const k of Object.keys(ORIGEN).concat(['accion-tinta','peligro-tinta'])){probe.style.color=cs.getPropertyValue('--'+k);out[k]=lum(getComputedStyle(probe).color);}
  probe.remove();prev===null?root.removeAttribute('data-theme'):root.setAttribute('data-theme',prev);return out;
}
const ratio=(a,b)=>(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
function auditar(){
  const T={dark:leerTema('dark'),light:leerTema('light')},pares=[];
  for(const tx of ['tinta','tinta-2','tinta-3','ok','aviso','fallo','pendiente','info'])for(const sf of ['fondo','plano','elevado','noche'])pares.push([tx,sf,4.5]);
  pares.push(['accion-tinta','accion',4.5],['peligro-tinta','fallo',4.5],['borde-control','fondo',3],['foco','fondo',3]);
  const filas=pares.map(([a,b,min])=>{const m=ratio(T.dark[a],T.dark[b]),l=ratio(T.light[a],T.light[b]);return {a,b,min,m,l,ok:m>=min&&l>=min};});
  const malos=filas.filter(f=>!f.ok);
  $('#aud-res').innerHTML=`${st(malos.length?'fallo':'ok',`${filas.length-malos.length} de ${filas.length} pares pasan`)} en Mocha y Latte. Texto ≥ 4,5:1; bordes y foco ≥ 3:1.`+(malos.length?' Fallan: '+malos.map(f=>`--${f.a} sobre --${f.b}`).join(', ')+'.':'');
  $('#aud-sum').textContent=`Ver los ${filas.length} pares`;
  $('#aud-tabla').innerHTML='<thead><tr><th>Color</th><th>Sobre</th><th>Mocha</th><th>Latte</th><th>Mínimo</th></tr></thead><tbody>'+filas.map(f=>`<tr><td>--${f.a}</td><td>--${f.b}</td><td class="n">${f.m.toFixed(1)}:1</td><td class="n">${f.l.toFixed(1)}:1</td><td>${f.ok?st('ok',f.min+':1'):st('fallo',f.min+':1')}</td></tr>`).join('')+'</tbody>';
}
function pintaMuestras(){
  const cs=getComputedStyle(document.documentElement);const probe=document.createElement('i');document.body.append(probe);
  const rgb=v=>{probe.style.color=v;return getComputedStyle(probe).color;};
  const fondo=rgb(cs.getPropertyValue('--fondo'));
  const toks=['noche','fondo','plano','elevado','regla','tinta','tinta-2','tinta-3','sol-1','sol-2','sol-3','sol-4','accion','ok','aviso','fallo','pendiente','info','foco'];
  $('#muestras').innerHTML=toks.map(t=>{const v=cs.getPropertyValue('--'+t).trim();const a=lum(rgb(v)),b=lum(fondo);const c=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
    const o=ORIGEN[t]?ORIGEN[t][document.documentElement.dataset.theme==='light'?1:0]:'';
    return `<div class="muestra"><i style="background:var(--${t})"></i><div><strong>--${t}</strong><code>${esc(v)} · ${c.toFixed(1)}:1</code>${o?`<small>Catppuccin ${esc(o)}</small>`:''}</div></div>`}).join('');
  probe.remove();
}

/* ---------- Tema y rutas ---------- */
const vistas=['estado','salud','apps','discos','copias','trabajos','ajustes','asistente','sistema'];
function ruta(){
  let v=location.hash.slice(1)||'estado';if(!vistas.includes(v))v='estado';
  document.querySelectorAll('[data-vista]').forEach(s=>s.hidden=s.dataset.vista!==v);
  document.querySelectorAll('.nav a').forEach(a=>a.getAttribute('href')==='#'+v?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current'));
  if(v==='sistema'){pintaMuestras();auditar();}
}
function tema(t){
  if(t)document.documentElement.dataset.theme=t;
  const claro=document.documentElement.dataset.theme==='light';
  $('#tema').setAttribute('aria-pressed',claro);$('#tema-txt').textContent=claro?'Mocha':'Latte';
  $('#tema').setAttribute('aria-label',claro?'Cambiar a tema oscuro Mocha':'Cambiar a tema claro Latte');
  if(!$('[data-vista=sistema]').hidden)pintaMuestras();
  const r=document.querySelector(`#temas input[value="${temaGuardado()}"]`);if(r)r.checked=true;
}
function todo(){pintaResumen();pintaEstado();pintaCopias();pintaSalud();pintaApps();pintaDiscos();pintaCopiasVista();pintaTrabajos();}

$('#tema').addEventListener('click',()=>{const t=document.documentElement.dataset.theme==='light'?'dark':'light';try{localStorage.setItem('cr-tema',t)}catch(e){}tema(t);});
$('#filtros').addEventListener('click',e=>{const b=e.target.closest('[data-f]');if(!b)return;filtro=b.dataset.f;pintaSalud();document.querySelector(`[data-f="${filtro}"]`).focus();});
$('#checks').addEventListener('click',e=>{const b=e.target.closest('[data-acc]');if(b)simula(b.dataset.acc);});
$('#rediag').addEventListener('click',()=>{const j=newJob('health.run','Diagnóstico',{scope:'all'});todo();setTimeout(()=>{horaDiag=hhmm();const n=pendientes().length;endJob(j,n?'aviso':'ok',`${checks.length} comprobaciones; ${n} sin resolver.`);todo();},1200);});
$('#q-apps').addEventListener('input',e=>{qApps=e.target.value;pintaApps();});
$('#f-apps').addEventListener('click',e=>{const b=e.target.closest('[data-fa]');if(!b)return;fApps=b.dataset.fa;pintaApps();document.querySelector(`[data-fa="${fApps}"]`).focus();});
$('#apps-lista').addEventListener('click',e=>{const b=e.target.closest('[data-app]');if(b)appAccion(b.dataset.app,b.dataset.op);});
$('[data-vista=discos]').addEventListener('click',e=>{
  if(e.target.closest('#btn-prep')){P.abierto=!P.abierto;pintaDiscos();if(P.abierto)$('#h-prep').focus();}
  else if(e.target.closest('#prep-no')){P.abierto=false;pintaDiscos();$('#btn-prep')?.focus();}
  else if(e.target.closest('#prep-ok'))preparar();
});
$('#preparar').addEventListener('input',e=>{
  if(e.target.id==='conf')$('#prep-ok').disabled=e.target.value.trim().toUpperCase()!=='W3K9';
  if(e.target.name==='rol'){P.rol=e.target.value;$('#prep-dest').textContent='/media/'+P.rol;}
});
$('[data-vista=copias]').addEventListener('click',e=>{const b=e.target.closest('[data-acc]');if(b)simula(b.dataset.acc);if(e.target.closest('#copiar'))copiarAhora();});
$('#f-trab').addEventListener('click',e=>{const b=e.target.closest('[data-ft]');if(!b)return;fTrab=b.dataset.ft;pintaTrabajos();document.querySelector(`[data-ft="${fTrab}"]`).focus();});
$('#trab-lista').addEventListener('toggle',e=>{const d=e.target;if(!d.dataset||!d.dataset.id)return;d.open?abiertos.add(d.dataset.id):abiertos.delete(d.dataset.id);},true);
$('#temas').addEventListener('change',e=>{const v=e.target.value;try{localStorage.setItem('cr-tema',v)}catch(x){}tema(v==='auto'?(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'):v);});
$('#aj-host').addEventListener('input',e=>{const h=e.target.value.trim();$('#aj-host-v').textContent='https://'+(h||'…')+'.local';});
$('#f-srv').addEventListener('submit',e=>{e.preventDefault();const h=$('#aj-host').value.trim(),ok=hostOk(h);$('#aj-host-e').hidden=ok;$('#aj-host').setAttribute('aria-invalid',!ok);if(!ok){$('#aj-host').focus();return;}
  const j=newJob('settings.update','Guardar ajustes del servidor',{hostname:h,timezone:$('#aj-tz').value,language:$('#aj-lang').value});todo();
  setTimeout(()=>{endJob(j,'ok',`Nombre de red: ${h}.local. Los demás dispositivos lo verán en unos minutos.`);todo();},1000);});
$('#seg').addEventListener('click',e=>{const b=e.target.closest('[data-ses]');
  if(b){sesiones.splice(+b.dataset.ses,1);pintaSeg();tostada('Sesión del móvil cerrada. Tendrá que volver a entrar.');$('#cambiar-pw').focus();}
  if(e.target.closest('#cambiar-pw'))tostada('En la demo no se piden contraseñas. En la Pi real se pide la actual y la nueva.');});
$('#sim-conexion').addEventListener('click',()=>{$('#banner').hidden=false;$('#reintentar').focus();});
$('#reintentar').addEventListener('click',()=>{$('#banner').hidden=true;tostada('Conexión recuperada. Datos actualizados a las '+hhmm()+'.');});
$('#upd').addEventListener('click',e=>{if(e.target.closest('#upd-buscar'))buscarUpd();else if(e.target.closest('#upd-aplicar'))aplicarUpd();});
$('#paso').addEventListener('input',e=>{
  if(e.target.id==='host'){A.host=e.target.value.trim();const ok=hostOk(A.host);$('#host-e').hidden=ok;e.target.setAttribute('aria-invalid',!ok);$('#host-v').textContent=(A.host||'…')+'.local';}
  if(e.target.id==='usr')A.usuario=e.target.value.trim()||'familia';
  if(e.target.id==='tz')A.zona=e.target.value;
  if(e.target.name==='perfil'){
    A.perfil=e.target.value;
    A.apps=seleccionInicial(A.perfil);
    A.copia=perfiles.find(p => p.id === A.perfil).copia;
    $('#opciones').innerHTML=casillas();
  }
  if(e.target.name==='app'){
    A.apps=Array.from(document.querySelectorAll('#opciones input[name=app]:checked'), el => el.value);
  }
  if(e.target.name==='copia')A.copia=e.target.checked;
});
$('#asis-form').addEventListener('submit',e=>{e.preventDefault();
  if(A.paso===1&&!hostOk(A.host)){$('#host').focus();return;}
  if(A.paso<3){A.paso++;pintaAsis();$('#h-asis').setAttribute('tabindex','-1');$('#h-asis').focus();return;}
  if(A.paso===3){A.paso=4;pintaAsis();aplicar();return;}
  if(A.hecho){location.hash='estado';}
});
$('#atras').addEventListener('click',()=>{if(A.paso>0){A.paso--;pintaAsis();}});
addEventListener('hashchange',()=>{ruta();scrollTo(0,0);});

let guardado=null;try{guardado=localStorage.getItem('cr-tema')}catch(e){}
if(guardado)document.documentElement.dataset.theme=guardado==='auto'?(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'):guardado;
suelos();sol($('#sol-vacio'),{subida:.7,relleno:[false,false,false,false]});todo();pintaAjustes();pintaAsis();tema();ruta();
}
