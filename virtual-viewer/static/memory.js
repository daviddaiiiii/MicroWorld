/* Human controls and live display; images always come from persisted captures. */
let memoryState=null,memorySlide=null,memorySession=null,memoryBusy=false,memoryRevision=-1,memoryMosaicKey='',memoryCaptureId='';
let memoryMapImage=null,memoryMapKey='',memoryMapLoadedKey='';
const memoryUrl=sid=>workspacePath(`/api/agent/slides/${sid}`);
// Busy previews retry independently so the slide and file picker stay interactive.
function loadPreview(image,url,isCurrent) {
  let delay=3000;
  image.onerror=()=>{
    if(!isCurrent())return;
    setTimeout(()=>{if(isCurrent())image.src=url;},delay);
    delay=Math.min(delay*2,30000);
  };
  image.src=url;
}
async function memoryAction(path,data={}) {
  if(!slide)return;
  const sid=slide.id;
  await api(memoryUrl(sid)+path,data);
  if(slide?.id===sid)await refreshMemory();
}
function paintAgentMap(state) {
  const canvas=$('agent-map'),ctx=canvas.getContext('2d');
  ctx.fillStyle='#e6e8e4';ctx.fillRect(0,0,canvas.width,canvas.height);
  if(!slide)return;
  const scale=Math.min(canvas.width/slide.width,canvas.height/slide.height);
  const ox=(canvas.width-slide.width*scale)/2,oy=(canvas.height-slide.height*scale)/2;
  // The stage map keeps whole-slide coordinates; the memory preview is fitted
  // independently and must never be stretched across this map.
  if(memoryMapImage&&memoryMapLoadedKey===memoryMapKey)ctx.drawImage(memoryMapImage,ox,oy,slide.width*scale,slide.height*scale);
  if(state?.bounds_level0){
    const [x,y,w,h]=state.bounds_level0;
    ctx.fillStyle='#7775c822';ctx.strokeStyle='#5d57b8';ctx.lineWidth=3;
    ctx.fillRect(ox+x*scale,oy+y*scale,w*scale,h*scale);ctx.strokeRect(ox+x*scale,oy+y*scale,w*scale,h*scale);
  }
}
async function refreshMemory(){
  if(!slide||memoryBusy)return;memoryBusy=true;
  const sid=slide.id,g=generation;
  try{
    const state=await api(memoryUrl(sid)+'/memory');
    if(g!==generation||slide?.id!==sid)return;
    if(memorySlide!==sid||memorySession!==state.id){
      memorySlide=sid;memorySession=state.id;memoryRevision=-1;memoryMosaicKey='';memoryCaptureId='';
      memoryMapImage=null;memoryMapKey='';memoryMapLoadedKey='';$('memory-mosaic').hidden=true;
    }
    memoryState=state;
    $('move-roi').disabled=!state.calibrated||['queued','running'].includes(state.job?.state)||!selection;
    if(state.revision===memoryRevision)return;memoryRevision=state.revision;
    const job=state.job,busy=job&&['queued','running'].includes(job.state),locked=busy||['paused','planned','failed'].includes(job?.state);
    const supported=state.profile?.objectives;
    document.querySelectorAll('[data-objective]').forEach(b=>{
      const objective=+b.dataset.objective,available=!Array.isArray(supported)||supported.includes(objective);
      b.classList.toggle('active',objective===state.objective);b.disabled=locked||!available;
      b.title=available?'':'Unavailable in the connected virtual camera';
    });
    $('memory-calibration').hidden=state.calibrated;
    $('camera-scale').textContent=state.calibrated?`${state.objective}× · ${state.fov_um.map(v=>v.toFixed(1)).join(' × ')} µm · ${state.effective_mpp.map(v=>v.toFixed(3)).join(' × ')} µm/pixel${state.source_limited?' · source resolution limited':''}`:'Source scale required.';
    $('capture-field').disabled=!state.calibrated||busy;$('move-roi').disabled=!state.calibrated||busy||!selection;
    $('scan-start').disabled=!state.calibrated||locked;
    $('scan-pause').disabled=!busy;$('scan-resume').disabled=!job||!['paused','failed','planned'].includes(job.state);
    $('scan-cancel').disabled=!job||['completed','cancelled'].includes(job.state);
    $('scan-status').textContent=job?`${job.state} · ${job.next_index}/${job.total} fields · ${((state.coverage_fraction||0)*100).toFixed(1)}% target coverage${job.message?' · '+job.message:''}`:'No scan planned.';
    $('memory-count').textContent=`${state.capture_count} captures`;
    $('clear-memory').disabled=!state.capture_count&&!job;
    const mapKey=sid+':'+state.id+':'+state.capture_count;
    if(mapKey!==memoryMapKey){
      memoryMapKey=mapKey;memoryMapLoadedKey='';
      if(state.capture_count){
        const next=new Image();
        next.onload=()=>{if(memoryMapKey===mapKey){memoryMapImage=next;memoryMapLoadedKey=mapKey;paintAgentMap(memoryState);}};
        loadPreview(next,memoryUrl(sid)+`/mosaic.jpg?session=${state.id}&count=${state.capture_count}`,
          ()=>slide?.id===sid && memoryMapKey===mapKey);
      }else memoryMapImage=null;
    }
    const fitMode=$('memory-fit').value,key=mapKey+':'+fitMode;
    if(key!==memoryMosaicKey){
      memoryMosaicKey=key;const mosaic=$('memory-mosaic');mosaic.hidden=state.capture_count===0;
      if(state.capture_count)loadPreview(mosaic,memoryUrl(sid)+`/mosaic.jpg?fit=${fitMode}&session=${state.id}&count=${state.capture_count}`,
        ()=>slide?.id===sid && memoryMosaicKey===key);
      $('memory-captures').replaceChildren();
      for(const cap of state.captures.slice(-12).reverse()){
        const button=document.createElement('button');button.className='memory-capture';
        const img=document.createElement('img');img.src=memoryUrl(sid)+`/captures/${cap.id}.png`;img.loading='lazy';img.alt=`Saved ${cap.objective}× field`;
        const caption=document.createElement('span');caption.textContent=`${cap.objective}× · ${new Date(cap.captured_at).toLocaleTimeString()} · x ${cap.bounds_level0[0]}, y ${cap.bounds_level0[1]}`;
        button.append(img,caption);button.onclick=()=>fit(cap.bounds_level0);$('memory-captures').append(button);
      }
    }
    if(state.bounds_level0){
      agentView={bounds_level0:state.bounds_level0,updated_at:state.updated_at};redraw();
      if($('follow').checked)fit(state.bounds_level0);
    }
    // Moving a field does not unlock a preview. Only a committed matching capture does.
    const current=state.current_capture;
    if(current){
      if(memoryCaptureId!==current.id){$('agent-preview').src=memoryUrl(sid)+`/captures/${current.id}.png`;memoryCaptureId=current.id;}
      $('agent-preview').hidden=false;$('agent-preview-message').hidden=true;
      $('agent-status').textContent=`Captured ${new Date(current.captured_at).toLocaleTimeString()} · ${current.output_size.join(' × ')} px`;
    }else{
      memoryCaptureId='';$('agent-preview').hidden=true;$('agent-preview-message').hidden=false;
      $('agent-preview-message').textContent=state.calibrated?'Field positioned. Capture to make these pixels available.':'Record source scale to position the virtual camera.';
      $('agent-status').textContent=busy?'Scanning…':'No capture at this position.';
    }
    paintAgentMap(state);
  }catch(e){$('scan-status').textContent='Connection interrupted. Saved captures remain available; reconnecting…';}
  finally{memoryBusy=false;}
}
document.querySelectorAll('[data-objective]').forEach(b=>b.onclick=safe(()=>memoryAction('/memory',{objective:+b.dataset.objective})));
$('capture-field').onclick=safe(()=>memoryAction('/capture'));
$('clear-memory').onclick=safe(async()=>{
  if(!memoryState?.capture_count&&!memoryState?.job)return;
  if(!confirm('Clear Agent Memory? Captured fields will no longer be available to the agent or new model runs. Your slide, selection, and completed evidence bundles will be preserved.'))return;
  await memoryAction('/memory/clear');
  status('Agent Memory cleared. Start a new capture to make pixels available.');
});
$('move-roi').onclick=safe(()=>{if(!selection)return;const [x,y,w,h]=selection.bounds_level0;return memoryAction('/move',{center:[x+w/2,y+h/2]});});
$('scan-start').onclick=safe(async()=>{
  const task=$('scan-task').value;
  if(task!=='wsi'&&!selection)throw Error('Select the region to scan first.');
  const request={task,margin_um:+$('scan-margin').value,interval:+$('scan-interval').value,reason:'User-requested acquisition from viewer controls; analysis/model routing remains pending.'};
  if(task!=='wsi')request.bounds=selection.bounds_level0;
  await memoryAction('/scan',request);await memoryAction('/scan/start');
});
for(const action of ['pause','resume','cancel'])$('scan-'+action).onclick=safe(()=>memoryAction('/scan/'+action));
$('memory-calibration').onsubmit=e=>{e.preventDefault();safe(()=>memoryAction('/memory',{mpp:[+$('mpp-x').value,+$('mpp-y').value],provenance:$('mpp-source').value}))();};
$('memory-fit').onchange=()=>{memoryRevision=-1;refreshMemory();};
setInterval(refreshMemory,serverWorkspace?1500:500);
