/* All durable geometry is level-0 pixels; display coordinates never leave this file. */
const $ = id => document.getElementById(id);
const serverWorkspace = new URLSearchParams(location.search).get('storage') === 'server';
const workspacePath = path => serverWorkspace && path.startsWith('/api/') ? '/server'+path : path;
let slide = null, selection = null, agentView = null, layers = [], mode = 'pan', start = null, draft = null;
let generation = 0, viewportTimer, lastAgentStamp = '', saving = false;
let agentPreviewRequest = null, agentPreviewUrl = null, agentPreviewStamp = '';
let serverMode = false, serverDirectory = '', serverSelected = null, serverBrowseGeneration = 0, serverSearchTimer;
const viewer = OpenSeadragon({id:'viewer', prefixUrl:'/vendor/images/', showNavigationControl:false,
  showNavigator:true, navigatorPosition:'BOTTOM_RIGHT', navigatorSizeRatio:0.18,
  maxZoomPixelRatio:2, minZoomImageRatio:0.8, visibilityRatio:0.8,
  animationTime:0.25, blendTime:0.1, imageLoaderLimit:serverWorkspace?4:12, maxImageCacheCount:512});

async function requestJSON(path, data) {
  const r = await fetch(path, data === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-OpenMHS-Client':'virtual-viewer'},body:JSON.stringify(data)});
  const v = await r.json(); if (!r.ok) throw new Error(v.error || r.statusText); return v;
}
const api = (path,data) => requestJSON(workspacePath(path),data);
function status(text, error=false) { $('status').textContent=text; $('status').style.color=error?'#aa533a':'#47785a'; }
function safe(fn) { return (...args)=>Promise.resolve().then(()=>fn(...args)).catch(e=>status(e.message,true)); }
function resetAgentPreview() {
  agentPreviewRequest?.abort();agentPreviewRequest=null;agentPreviewStamp='';
  $('agent-preview').hidden=true;$('agent-preview').removeAttribute('src');
  if(agentPreviewUrl)URL.revokeObjectURL(agentPreviewUrl);agentPreviewUrl=null;
  $('agent-preview-frame').setAttribute('aria-busy','false');
  $('agent-preview-message').textContent="The agent's view will appear here.";
  $('agent-preview-message').hidden=false;$('agent-status').textContent='No agent navigation yet.';
}
function bytesLabel(value) {
  if(!Number.isFinite(value)||value<0)return '';
  const units=['B','KB','MB','GB','TB'];let size=value,unit=0;
  while(size>=1024&&unit<units.length-1){size/=1024;unit++;}
  return `${size>=10||unit===0?size.toFixed(0):size.toFixed(1)} ${units[unit]}`;
}
function serverPathParent(path) { const parts=path.split('/').filter(Boolean);parts.pop();return parts.join('/'); }
let serverLocation = '';
function browseFolder(path, location) {
  $('server-search').value='';
  return loadServerDirectory(path, location);
}
function renderServerFiles(data) {
  $('server-breadcrumb').textContent=[serverLocation || 'Server storage',data.path].filter(Boolean).join(' / ');
  const list=$('server-list');list.replaceChildren();
  const addRow=(label,meta,action,selected=false)=>{
    const row=document.createElement('button');row.type='button';row.className='server-item'+(selected?' selected':'');
    row.setAttribute('role','option');row.setAttribute('aria-selected',String(selected));
    const name=document.createElement('span');name.className='server-item-name';name.textContent=label;
    const detail=document.createElement('span');detail.className='server-item-meta';detail.textContent=meta;
    row.append(name,detail);row.onclick=action;list.append(row);return row;
  };
  if(data.path || serverLocation)addRow('↰ Parent folder','',()=>browseFolder(serverPathParent(data.path),data.path?serverLocation:''));
  for(const directory of data.directories)addRow(`📁 ${directory.name}`,'Folder',()=>browseFolder(directory.path,directory.location??serverLocation));
  for(const file of data.files)addRow(file.name,bytesLabel(file.size),()=>{
    serverSelected=file;$('server-import').disabled=false;renderServerFiles(data);
    $('server-progress').textContent=`Selected ${file.name}. It will remain on the server.`;
  },serverSelected?.path===file.path);
  if(!data.directories.length&&!data.files.length){
    const empty=document.createElement('div');empty.className='server-empty';empty.textContent='No matching slide files or folders here.';list.append(empty);
  }
  if(data.truncated){const note=document.createElement('div');note.className='server-list-note';note.textContent='Showing the first 500 matching slide files. Filter this folder to narrow the list.';list.append(note);}
}
async function loadServerDirectory(path=serverDirectory, location=serverLocation) {
  serverLocation=location;
  const request=++serverBrowseGeneration;serverDirectory=path;serverSelected=null;
  $('server-list').replaceChildren();
  $('server-import').disabled=true;$('server-progress').textContent='Loading server folder…';$('server-progress').style.color='';
  try{
    const query=new URLSearchParams({path,location,q:$('server-search').value.trim()});
    const data=await api(`/api/server-files?${query}`);
    if(request!==serverBrowseGeneration)return;
    serverDirectory=data.path;renderServerFiles(data);$('server-progress').textContent='Choose a supported slide file.';
  }catch(error){
    if(request!==serverBrowseGeneration)return;
    $('server-list').replaceChildren();$('server-progress').textContent=error.message;$('server-progress').style.color='#aa533a';
  }
}
function setAddSource(value) {
  const server=value==='server';
  $('source-local').classList.toggle('active',!server);$('source-server').classList.toggle('active',server);
  $('local-source-panel').hidden=server;$('server-source-panel').hidden=!server;
  if(server)loadServerDirectory(serverDirectory);
}
async function waitForIndex(jobId) {
  let job;
  do{await new Promise(resolve=>setTimeout(resolve,1000));job=await api(`/api/jobs/${jobId}`);}while(job.status==='indexing');
  if(job.status==='failed')throw Error(job.error);
  return job;
}
function item() { return viewer.world.getItemAt(0); }
function fit(bounds) { if(item()) viewer.viewport.fitBounds(item().imageToViewportRectangle(...bounds),true); }
function point(p) { const q=item().viewportToImageCoordinates(viewer.viewport.pointFromPixel(p)); return {x:Math.max(0,Math.min(slide.width,q.x)),y:Math.max(0,Math.min(slide.height,q.y))}; }
function viewportBounds() { if(!slide||!item()) return null;const b=item().viewportToImageRectangle(viewer.viewport.getBounds(true)); const x=Math.max(0,Math.floor(b.x)),y=Math.max(0,Math.floor(b.y)); return [x,y,Math.max(1,Math.min(slide.width,Math.ceil(b.x+b.width))-x),Math.max(1,Math.min(slide.height,Math.ceil(b.y+b.height))-y)]; }
function setMode(value) { mode=value; viewer.setMouseNavEnabled(value==='pan'); $('pan').classList.toggle('active',value==='pan');$('roi').classList.toggle('active',value==='roi');$('selection-tip').hidden=value!=='roi'; }
function element(tag, attrs) { const e=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);return e; }
function pixel(x,y) { return viewer.viewport.pixelFromPoint(item().imageToViewportCoordinates(x,y),true); }
function rect(bounds,color,dashed=false) { const [x,y,w,h]=bounds,a=pixel(x,y),b=pixel(x+w,y+h);return element('rect',{x:a.x,y:a.y,width:b.x-a.x,height:b.y-a.y,fill:color+'18',stroke:color,'stroke-width':2,'stroke-dasharray':dashed?'7 4':'none'}); }
function redraw() {
  const svg=$('outlines');svg.replaceChildren();if(!slide||!item())return;
  if($('annotations').checked) for(const layer of layers)for(const poly of layer.polygons){const pts=poly.points.map(([x,y])=>{const p=pixel(x,y);return `${p.x},${p.y}`}).join(' ');svg.append(element('polygon',{points:pts,fill:'none',stroke:/^#[0-9a-f]{6}$/i.test(poly.color)?poly.color:'#df9251','stroke-width':1.8}));}
  if(agentView&&$('agent-outline').checked)svg.append(rect(agentView.bounds_level0,'#7775c8',true));
  if(selection&&!selection.selection_cleared)svg.append(rect(selection.bounds_level0,'#238568'));
  if(draft)svg.append(rect(draft,'#238568'));
  const b=viewportBounds();$('coordinates').textContent=b?`x ${b[0].toLocaleString()} · y ${b[1].toLocaleString()}  |  ${b[2].toLocaleString()} × ${b[3].toLocaleString()} px`:'';
  if(slide.mpp[0]&&b){const effective=slide.mpp[0]*b[2]/$('stage').clientWidth;$('scale').textContent=`Native ${slide.mpp[0].toFixed(3)} µm/px · view ≈ ${effective.toFixed(2)} µm/px`;} else $('scale').textContent='Physical scale unknown';
}
function showSelection(p) {
  selection=p;$('selection-card').hidden=!p||p.selection_cleared;$('selection-empty').hidden=!!p&&!p.selection_cleared;
  if(p&&!p.selection_cleared){$('roi-preview').src=workspacePath(`/api/prompts/${p.id}/roi.jpg`);const b=p.bounds_level0;$('roi-details').textContent=`${b[2].toLocaleString()} × ${b[3].toLocaleString()} source pixels · x ${b[0]}, y ${b[1]}\nSnapshot ${p.output_size.join(' × ')} px · saved automatically`;}
  redraw();
  refreshAnalysis().catch(e=>status(e.message,true));
}
async function refreshAnalysis() {
  if(!slide)return;const sid=slide.id,pid=selection?.id;
  const data=await api(`/api/slides/${sid}/analysis`);
  if(slide.id!==sid||selection?.id!==pid)return;
  const record=data.cases.find(c=>c.matches_current_selection)??
    (selection?.selection_cleared!==false?data.cases.find(c=>c.matches_current_agent_region):undefined);
  $('analysis-links').hidden=true;
  if(!record){$('analysis-badge').textContent='NO ANALYSIS FOR THIS ROI';$('analysis-status').textContent='Verified model results will appear here.';$('analysis-detail').textContent=data.cases.length?'Earlier analysis belongs to another selection.':'';return;}
  $('analysis-badge').textContent=record.result_verified?'MODEL RESULT':record.model_status==='blocked'?'MODEL NEEDED':record.case_state.replaceAll('_',' ');
  const improvement=record.improvement;
  const limitations=improvement?.limitations??[];
  const steps=improvement?.next_steps??[];
  $('analysis-status').textContent=record.result_verified&&improvement
    ? [...limitations,...steps].join(' ')||record.next_action : record.next_action;
  $('analysis-detail').textContent=`${record.matches_current_agent_region?'Agent region · ':''}${record.task_scale} · ${record.analysis_scope.toUpperCase()} scope · ${record.run_id}`;
  if(record.result_verified){
    $('analysis-links').hidden=false;$('analysis-overlay').href=workspacePath(record.overlay_url);
    $('analysis-report').href=workspacePath(record.report_url??record.result_url);
    $('analysis-report').textContent=record.report_url?'Report':'Model result';
  }
}
async function saveSelection(bounds) {
  if(!slide||saving)return; saving=true;const sid=slide.id,g= generation;status('Retaining selection…');
  try{const p=await api(`/api/slides/${sid}/selection/user`,{bounds});if(g!==generation)return;showSelection(p);status(bounds?'Selection saved. Its geometry is available to the virtual camera.':'Selection cleared. Older regions remain in history.');await history();}finally{saving=false;}
}
async function history() {
  if(!slide)return;const sid=slide.id;const data=await api(`/api/slides/${sid}/history`);if(slide.id!==sid)return;
  $('history').replaceChildren();for(const p of data.prompts.filter(x=>!x.selection_cleared).slice(0,30)){const b=document.createElement('button');b.textContent=(p.actor==='agent'?'Agent region':'Your ROI')+' · '+p.bounds_level0.slice(2).join(' × ');const s=document.createElement('small');s.textContent=new Date(p.created_at).toLocaleTimeString();b.append(s);b.onclick=safe(async()=>{fit(p.bounds_level0);await saveSelection(p.bounds_level0)});$('history').append(b);}
}
async function loadSlide(meta) {
  generation++;clearTimeout(viewportTimer);slide=meta;selection=null;agentView=null;layers=[];lastAgentStamp='';resetAgentPreview();draft=null;setMode('pan');$('follow').checked=false;
  await api(`/api/slides/${meta.id}/activate`,{});
  $('slide-title').textContent=meta.name;$('ready').textContent='READY';$('empty').hidden=true;
  $('provenance').textContent=JSON.stringify(meta.provenance,null,2);$('metadata').replaceChildren();
  for(const [k,v] of Object.entries({Size:`${meta.width.toLocaleString()} × ${meta.height.toLocaleString()}`,Levels:meta.levels.length,File:`${(meta.byte_size/1024**3).toFixed(2)} GiB`,Scale:meta.mpp[0]?`${meta.mpp[0].toFixed(3)} µm/px`:'Unknown',SHA256:meta.sha256.slice(0,16)+'…'})){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=k;dd.textContent=v;$('metadata').append(dt,dd);}
  viewer.open(workspacePath(`/api/slides/${meta.id}/slide.dzi`));
  const sid=meta.id;const [ann,p]=await Promise.all([api(`/api/slides/${sid}/annotations`),api('/api/prompts/latest')]);if(slide.id!==sid)return;layers=ann.layers;showSelection(p);await history();
  for(const e of document.querySelectorAll('.slide-card'))e.classList.toggle('selected',e.dataset.id===sid);
  status('Slide ready. Explore, or drag a region with Select ROI.');
}
async function library(openId) {
  const data=await api('/api/slides');$('slides').replaceChildren();
  for(const meta of data.slides){const b=document.createElement('button');b.className='slide-card';b.dataset.id=meta.id;const im=document.createElement('img');im.loading='lazy';im.decoding='async';im.src=workspacePath(`/api/slides/${meta.id}/overview.jpg`);im.alt='Slide overview';const title=document.createElement('strong');title.textContent=meta.name;const detail=document.createElement('span');detail.textContent=`${(meta.byte_size/1024**3).toFixed(2)} GiB · ${meta.levels.length} levels`;b.append(im,title,detail);b.onclick=safe(()=>loadSlide(meta));$('slides').append(b);}
  if(serverWorkspace&&!openId)return;
  const initial=data.slides.find(x=>x.id===(openId||data.active_slide_id))||data.slides[0];if(initial)await loadSlide(initial);
}
viewer.addHandler('open',redraw);viewer.addHandler('animation',redraw);viewer.addHandler('resize',redraw);
viewer.addHandler('animation-finish',()=>{redraw();clearTimeout(viewportTimer);const sid=slide?.id,b=viewportBounds();if(b)viewportTimer=setTimeout(()=>api(`/api/slides/${sid}/viewport/user`,{bounds:b}).catch(e=>status(e.message,true)),250);});
function pointerPoint(e) { const r=$('viewer').getBoundingClientRect();return point(new OpenSeadragon.Point(e.clientX-r.x,e.clientY-r.y)); }
// Native pointer capture keeps selection usable while OSD's navigation tracker is disabled.
$('stage').addEventListener('pointerdown',e=>{if(mode!=='roi'||!slide||!item()||saving||e.button!==0)return;e.preventDefault();start=pointerPoint(e);draft=null;$('stage').setPointerCapture(e.pointerId);});
$('stage').addEventListener('pointermove',e=>{if(mode!=='roi'||!start)return;const end=pointerPoint(e);draft=[Math.min(start.x,end.x),Math.min(start.y,end.y),Math.abs(end.x-start.x),Math.abs(end.y-start.y)];redraw();});
$('stage').addEventListener('pointerup',safe(async e=>{if(mode!=='roi'||!start)return;start=null;if($('stage').hasPointerCapture(e.pointerId))$('stage').releasePointerCapture(e.pointerId);const b=draft;draft=null;if(b&&b[2]>=1&&b[3]>=1)await saveSelection(b);redraw();}));
$('stage').addEventListener('pointercancel',()=>{start=null;draft=null;redraw();});
$('pan').onclick=()=>setMode('pan');$('roi').onclick=()=>setMode('roi');$('home').onclick=()=>viewer.viewport.goHome();$('zoom-in').onclick=()=>viewer.viewport.zoomBy(2);$('zoom-out').onclick=()=>viewer.viewport.zoomBy(.5);
$('clear').onclick=safe(()=>saveSelection(null));$('annotations').onchange=redraw;$('agent-outline').onchange=redraw;
$('follow').onchange=()=>{if($('follow').checked&&agentView)fit(agentView.bounds_level0)};
let polling=false;
setInterval(async()=>{
  if(polling || document.hidden)return;
  polling=true;
  try{await refreshAnalysis();}catch{}finally{polling=false;}
},5000);
$('open-upload').onclick=()=>{$('upload-dialog').showModal();setAddSource(serverMode?'server':'local')};
document.querySelectorAll('.close-upload').forEach(button=>button.onclick=()=>$('upload-dialog').close());
$('source-local').onclick=()=>setAddSource('local');$('source-server').onclick=()=>setAddSource('server');
$('server-root').onclick=()=>browseFolder('','');
$('server-search').oninput=()=>{clearTimeout(serverSearchTimer);serverSearchTimer=setTimeout(()=>loadServerDirectory(serverDirectory),250)};
$('server-import').onclick=safe(async()=>{
  if(!serverSelected)return;
  $('server-import').disabled=true;document.querySelectorAll('.close-upload').forEach(button=>button.disabled=true);$('server-progress').textContent='Indexing the selected server file…';$('server-progress').style.color='';
  try{
    const result=await api('/api/server-import',{path:serverSelected.path,location:serverLocation,
      source_url:$('server-source-url').value.trim(),citation:$('server-citation').value.trim(),license:$('server-license').value.trim()});
    const job=await waitForIndex(result.job_id);await library(job.slide_id);
    $('upload-dialog').close();$('server-source-url').value='';$('server-citation').value='';$('server-license').value='';
  }catch(error){$('server-progress').textContent=error.message;$('server-progress').style.color='#aa533a';$('server-import').disabled=false;document.querySelectorAll('.close-upload').forEach(button=>button.disabled=false);}
});
$('upload-form').onsubmit=e=>{e.preventDefault();if(serverWorkspace)return;const xhr=new XMLHttpRequest();xhr.open('POST','/api/upload');xhr.setRequestHeader('X-OpenMHS-Client','virtual-viewer');$('upload-submit').disabled=true;document.querySelectorAll('.close-upload').forEach(button=>button.disabled=true);
  const done=()=>{$('upload-submit').disabled=false;document.querySelectorAll('.close-upload').forEach(button=>button.disabled=false)};
  xhr.upload.onprogress=e=>{$('upload-progress').textContent=e.lengthComputable?`Uploading to workspace… ${Math.round(100*e.loaded/e.total)}%`:'Uploading to workspace…'};
  xhr.onerror=()=>{$('upload-progress').textContent='Upload interrupted. Please try again.';done()};
  xhr.onload=async()=>{try{const data=JSON.parse(xhr.responseText);if(xhr.status!==202)throw Error(data.error);$('upload-progress').textContent='Verifying source and preparing overview…';const j=await waitForIndex(data.job_id);await library(j.slide_id);$('upload-dialog').close();$('upload-form').reset();}catch(e){$('upload-progress').textContent=e.message}finally{done()}};
  xhr.send(new FormData($('upload-form')));
};
async function configureWorkspace(health) {
  const remote = health.deployment_mode === 'server';serverMode=remote;$('source-server').hidden=!remote;
  $('source-local').hidden=serverWorkspace;
  $('workspace-location').textContent = remote ? 'SERVER WORKSPACE' : 'LOCAL WORKSPACE';
  $('local-upload-description').textContent = remote ? 'Upload a single-file WSI, JPEG, or PNG from this Mac to the server workspace.' : 'Upload a single-file WSI, JPEG, or PNG from this Mac to this local workspace.';
  $('upload-submit').textContent = remote ? 'Upload to server' : 'Upload slide';
  $('library-location').textContent = remote ? 'Full slides, streamed from the server.' : 'Full slides, served from this Mac.';
  $('service-location').textContent = remote ? 'Server image service' : 'Local image service';
  $('storage-location').textContent = remote ? 'Slides and analysis stay on the server.' : 'Source files stay on this computer.';
  await library(slide?.id);
}
let serverLoaded=false,connectionPolling=false;
async function refreshConnection() {
  if(connectionPolling)return;
  connectionPolling=true;
  try {
    const connection=await requestJSON('/api/server-connection');
    $('server-connection-status').textContent=connection.message;
    $('server-connection-action').textContent=connection.state==='disconnected'?'Connect':'Disconnect';
    $('open-upload').disabled=!connection.connected||!serverLoaded;
    if(connection.connected && !serverLoaded){
      status('Connected to the GPU server. Choose a server slide to begin.');
      if(!slide)$('ready').textContent='No slide selected';
      await configureWorkspace(await api('/api/health'));
      serverLoaded=true;
      $('open-upload').disabled=false;
    }else if(!connection.connected){
      serverLoaded=false;
      $('ready').textContent=connection.state==='disconnected'?'Disconnected':'Connecting';
      $('service-location').textContent='GPU server unavailable';
      status(connection.message,connection.state==='reconnecting');
    }
  }finally{connectionPolling=false;}
}
$('server-connection-action').onclick=safe(async()=>{
  const connection=await requestJSON('/api/server-connection');
  await requestJSON('/api/server-connection',{action:connection.state==='disconnected'?'connect':'disconnect'});
  await refreshConnection();
});
$('workspace-source').onchange=()=>{
  const url=new URL(location.href);
  if($('workspace-source').value==='server')url.searchParams.set('storage','server');
  else url.searchParams.delete('storage');
  location.assign(url.href);
};
async function boot() {
  const health=await requestJSON('/api/health');
  $('workspace-source-row').hidden=!health.server_connection_available&&!serverWorkspace;
  $('workspace-source').value=serverWorkspace?'server':'local';
  if(!serverWorkspace){await configureWorkspace(health);return;}
  $('server-connection').hidden=false;
  $('open-upload').disabled=true;
  $('workspace-location').textContent='GPU SERVER WORKSPACE';
  $('library-location').textContent='Server slides will appear after connecting.';
  $('storage-location').textContent='Original slides stay on the GPU server.';
  const connection=await requestJSON('/api/server-connection');
  if(connection.state==='disconnected')await requestJSON('/api/server-connection',{action:'connect'});
  await refreshConnection();
  setInterval(safe(refreshConnection),2000);
}
boot().catch(e=>status('Cannot reach the viewer. Start Open Virtual Viewer.command to reconnect. '+e.message,true));
