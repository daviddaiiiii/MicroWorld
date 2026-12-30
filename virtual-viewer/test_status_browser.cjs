// Isolated fixture workspace: never changes the operator's reference ROI/view.
const {chromium}=require('@playwright/test');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {mkdtempSync,rmSync}=require('node:fs');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const fixture=mkdtempSync(join(tmpdir(),'openmhs-status-'));
const code=`from pathlib import Path
import sys
from PIL import Image
from app import create_app
from store import write_json,now
from werkzeug.serving import make_server
root=Path(sys.argv[1]);image=root/'fixture.png'
Image.new('RGB',(600,400),(215,225,215)).save(image)
app=create_app(root/'data');store=app.store
meta=store.ingest(image);sid=meta['id'];store.activate(sid)
p=store.freeze(sid,[100,100,200,150])
write_json(store.root/'runs/test_case/case_status.json',dict(run_id='test_case',slide_id=sid,prompt_id=p['id'],case_state='ACTIVE',model_status='blocked',result_verified=False,task_scale='structure',analysis_scope='roi',next_action='Select a compatible tissue model. No prediction has run.',updated_at=now()))
agent=store.freeze(sid,[100,100,100,100],actor='agent')
session=app.memory.session(sid)
write_json(store.root/'runs/agent_case/case_status.json',dict(run_id='agent_case',slide_id=sid,prompt_id=agent['id'],case_state='ACTIVE',model_status='blocked',result_verified=False,task_scale='nuclear',analysis_scope='roi',next_action='Agent region awaiting a model.',updated_at=now()))
write_json(store.root/'runs/agent_case/source_record.json',dict(slide_id=sid,memory_session_id=session['id']))
server=make_server('127.0.0.1',8768,app,threaded=True)
print('ready',flush=True)
server.serve_forever()
`;
(async()=>{
 const server=spawn(join(__dirname,'.venv/bin/python'),['-u','-c',code,fixture],{cwd:__dirname,stdio:['ignore','pipe','pipe']});
 let browser;
 try{
  await new Promise((resolve,reject)=>{
   const timer=setTimeout(()=>reject(Error('Fixture server startup timed out')),15000);
   server.stdout.on('data',chunk=>{if(chunk.toString().includes('ready')){clearTimeout(timer);resolve();}});
   server.once('exit',exit=>{clearTimeout(timer);reject(Error('Fixture server exited '+exit));});
  });
  browser=await chromium.launch({channel:'chrome',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://127.0.0.1:8768');
  await page.waitForFunction(()=>document.querySelector('#analysis-badge').textContent==='MODEL NEEDED');
  assert.equal(await page.title(), 'MicroWorld · Virtual Viewer');
  await page.setViewportSize({width:720,height:850});
  assert.equal(await page.locator('.slide-card').isVisible(),true);
  assert.equal(await page.locator('#viewer').isVisible(),true);
  await page.setViewportSize({width:1440,height:1000});
  assert.match(await page.locator('#analysis-status').textContent(),/No prediction has run/);
  assert.equal(await page.locator('#analysis-links').isVisible(),false);
  await page.screenshot({path:'/private/tmp/openmhs-analysis-status.png',fullPage:true});
  await page.getByRole('button',{name:'Clear selection'}).click();
  await page.waitForFunction(()=>document.querySelector('#analysis-detail').textContent.includes('Agent region'));
  assert.match(await page.locator('#analysis-status').textContent(),/Agent region awaiting a model/);
  await page.evaluate(async()=>{const sid=(await (await fetch('/api/slides')).json()).active_slide_id;await fetch(`/api/agent/slides/${sid}/memory/clear`,{method:'POST',headers:{'Content-Type':'application/json','X-OpenMHS-Client':'virtual-viewer'},body:'{}'});});
  await page.waitForFunction(()=>document.querySelector('#analysis-badge').textContent==='NO ANALYSIS FOR THIS ROI');
  assert.match(await page.locator('#analysis-detail').textContent(),/another selection/);
  await page.goto('http://127.0.0.1:8768/?embedded=1');
  await page.waitForFunction(()=>document.querySelector('#analysis-badge').textContent==='NO ANALYSIS FOR THIS ROI');
  assert.equal(await page.locator('header').isVisible(),false);
  assert.equal(await page.getByRole('button',{name:'＋ Add slide'}).isVisible(),true);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:true,checks:['blocked case status','no unverified results','selection-specific status','agent region status scoped to current session','no browser errors'],workspace:'isolated generated fixture'}));
 } finally {
  if(browser)await browser.close();
  server.kill('SIGTERM');
  await new Promise(resolve=>server.exitCode!==null?resolve():server.once('exit',resolve));
  rmSync(fixture,{recursive:true,force:true});
 }
})().catch(e=>{console.error(e);process.exit(1)});
