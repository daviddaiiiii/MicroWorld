// Synthetic fixture only; never changes the operator's active slide or selection.
const {chromium}=require('@playwright/test');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {mkdtempSync,rmSync}=require('node:fs');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const fixture=mkdtempSync(join(tmpdir(),'openmhs-memory-'));
const code=`from pathlib import Path
import sys
from PIL import Image
from app import create_app
from werkzeug.serving import make_server
root=Path(sys.argv[1]);image=root/'fixture.png'
im=Image.new('RGB',(3600,2400),(225,230,220));im.paste((160,110,190),(800,400,2700,2100));im.save(image)
app=create_app(root/'data');store=app.store
meta=store.ingest(image);sid=meta['id'];store.activate(sid)
store.freeze(sid,[700,400,1800,1400])
app.memory.configure(sid,mpp=[.5,.5],provenance='Synthetic camera fixture')
server=make_server('127.0.0.1',8768,app,threaded=True)
print('ready',flush=True);server.serve_forever()
`;
(async()=>{
 const server=spawn(join(__dirname,'.venv/bin/python'),['-u','-c',code,fixture],{cwd:__dirname,stdio:['ignore','pipe','pipe']});
 let browser;let log='';server.stderr.on('data',b=>{log=(log+b).slice(-3000)});
 try{
  await new Promise((resolve,reject)=>{
   const timer=setTimeout(()=>reject(Error('Fixture startup timed out '+log)),15000);
   server.stdout.on('data',b=>{if(b.toString().includes('ready')){clearTimeout(timer);resolve();}});
   server.once('exit',exit=>{clearTimeout(timer);reject(Error('Fixture exited '+exit+' '+log));});
  });
  browser=await chromium.launch({channel:'chrome',headless:true});
  const page=await browser.newPage({viewport:{width:1500,height:1100}});page.setDefaultTimeout(15000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://127.0.0.1:8768');
  await page.waitForFunction(()=>typeof memoryState!=='undefined'&&memoryState?.calibrated&&selection&&viewer.world.getItemAt(0));
  await page.waitForTimeout(500);
  const before=await page.evaluate(()=>({prompt:selection.id,view:viewportBounds(),sid:slide.id}));
  assert.equal(await page.locator('#memory-count').textContent(),'0 captures');
  assert.equal(await page.locator('#agent-preview').isVisible(),false);
  await page.locator('[data-objective="2.5"]').click();
  await page.waitForFunction(()=>memoryState.objective===2.5);
  assert.deepEqual(await page.evaluate(()=>memoryState.requested_mpp),[4,4]);
  await page.locator('[data-objective="5"]').click();
  await page.waitForFunction(()=>memoryState.objective===5);
  await page.locator('[data-objective="10"]').click();
  await page.waitForFunction(()=>memoryState.objective===10);
  await page.locator('[data-objective="20"]').click();
  await page.waitForFunction(()=>memoryState.objective===20);
  assert.deepEqual(await page.evaluate(()=>memoryState.fov_um),[1000,750]);
  await page.locator('[data-objective="60"]').click();
  await page.waitForFunction(()=>memoryState.objective===60);
  assert.equal(await page.evaluate(()=>memoryState.source_limited),true);
  await page.locator('[data-objective="40"]').click();
  await page.waitForFunction(()=>memoryState.objective===40);
  // A distant scout must not shrink the current local patch in Agent Memory.
  const agentBase=`http://127.0.0.1:8768/api/agent/slides/${before.sid}`;
  const agentHeaders={'X-OpenMHS-Client':'virtual-viewer'};
  assert.equal((await page.request.post(agentBase+'/move',{data:{center:[500,375]},headers:agentHeaders})).status(),200);
  assert.equal((await page.request.post(agentBase+'/capture',{data:{},headers:agentHeaders})).status(),200);
  await page.locator('#move-roi').click();
  await page.locator('#capture-field').click();
  await page.waitForFunction(()=>memoryState.capture_count===2&&!document.querySelector('#agent-preview').hidden);
  await page.waitForFunction(()=>{
    const im=document.querySelector('#memory-mosaic');
    return im.complete&&im.naturalWidth===800&&im.naturalHeight===600&&im.src.includes('count=2')&&memoryMapLoadedKey===memoryMapKey;
  });
  assert.equal(await page.locator('#memory-fit').inputValue(),'area');
  assert.equal(await page.evaluate(()=>memoryMapImage.naturalHeight),533,'Stage map lost whole-slide coordinates');
  await page.locator('[aria-labelledby="memory-title"]').screenshot({path:'/private/tmp/openmhs-memory-fit.png'});
  await page.locator('#memory-fit').selectOption('all');
  await page.waitForFunction(()=>{
    const im=document.querySelector('#memory-mosaic');
    return im.complete&&im.src.includes('fit=all')&&im.naturalHeight===562;
  });
  await page.locator('#memory-fit').selectOption('area');
  await page.waitForFunction(()=>document.querySelector('#memory-mosaic').complete&&document.querySelector('#memory-mosaic').naturalHeight===600);
  const denied=await page.request.post(`http://127.0.0.1:8768/api/agent/slides/${before.sid}/region`,{data:{bounds:[3550,2350,50,50]},headers:{'X-OpenMHS-Client':'virtual-viewer'}});
  assert.equal(denied.status(),403);
  await page.locator('#scan-task').selectOption('wsi');
  await page.locator('#scan-interval').fill('0.3');
  await page.locator('#scan-start').click();
  await page.waitForFunction(()=>memoryState.job?.state==='running'&&memoryState.job.next_index>=2);
  await page.locator('#scan-pause').click();
  await page.waitForFunction(()=>memoryState.job?.state==='paused');
  const paused=await page.evaluate(()=>memoryState.capture_count);
  await page.waitForTimeout(700);
  assert.equal(await page.evaluate(()=>memoryState.capture_count),paused);
  await page.screenshot({path:'/private/tmp/openmhs-agent-memory.png',fullPage:true});
  assert.deepEqual(await page.evaluate(()=>viewportBounds()),before.view,'Scan moved the human viewport');
  assert.equal(await page.evaluate(()=>selection.id),before.prompt);
  await page.reload();
  await page.waitForFunction(()=>typeof memoryState!=='undefined'&&memoryState?.job?.state==='paused');
  assert.equal(await page.evaluate(()=>memoryState.capture_count),paused);
  await page.locator('#scan-resume').click();
  await page.waitForFunction(()=>memoryState.job?.state==='completed',{},{timeout:30000});
  assert.equal(await page.evaluate(()=>memoryState.coverage_fraction),1);
  await page.locator('#follow').check();
  await page.locator('#move-roi').click();
  await page.waitForTimeout(800);
  assert.notDeepEqual(await page.evaluate(()=>viewportBounds()),before.view);
  assert.equal(await page.evaluate(()=>selection.id),before.prompt);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:true,checks:['2.5/5/10/20/40/60 calibration','capture before access','fit local captured area','all captures option','independent whole-slide stage map','live scan','pause/resume','reload persistence','complete coverage','independent human viewport/ROI','opt-in follow'],screenshot:'/private/tmp/openmhs-memory-fit.png'}));
 }finally{
  if(browser)await browser.close();server.kill('SIGTERM');
  await new Promise(resolve=>server.exitCode!==null?resolve():server.once('exit',resolve));
  rmSync(fixture,{recursive:true,force:true});
 }
})().catch(e=>{console.error(e);process.exit(1)});
