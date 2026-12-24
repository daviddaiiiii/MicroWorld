// Synthetic remote and local workspaces. This never connects to the GPU server.
const {chromium}=require('@playwright/test');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {mkdtempSync,rmSync}=require('node:fs');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const root=mkdtempSync(join(tmpdir(),'microworld-server-browser-'));
const code=`import sys
from test_server_workspace import ServerFixture
from werkzeug.serving import make_server
fixture=ServerFixture(sys.argv[1])
server=make_server('127.0.0.1',8768,fixture.local,threaded=True)
print('ready',flush=True)
server.serve_forever()
`;
(async()=>{
 const process=spawn(join(__dirname,'.venv/bin/python'),['-u','-c',code,root],{cwd:__dirname,stdio:['ignore','pipe','pipe']});
 let browser;let log='';process.stderr.on('data',chunk=>{log=(log+chunk).slice(-3000);});
 try{
  await new Promise((resolve,reject)=>{
   const timeout=setTimeout(()=>reject(Error('Fixture startup timed out '+log)),15000);
   process.stdout.on('data',chunk=>{if(chunk.toString().includes('ready')){clearTimeout(timeout);resolve();}});
   process.once('exit',exit=>{clearTimeout(timeout);reject(Error('Fixture exited '+exit+' '+log));});
  });
  browser=await chromium.launch({channel:'chrome',headless:true});
  const page=await browser.newPage({viewport:{width:1200,height:900}});page.setDefaultTimeout(15000);
  const requests=[],errors=[];
  page.on('request',request=>requests.push(request.url()));page.on('pageerror',error=>errors.push(error.message));
  await page.goto('http://127.0.0.1:8768/');
  await page.locator('#workspace-source').selectOption('server');
  await page.waitForURL(/storage=server/);
  await page.waitForFunction(()=>!document.querySelector('#open-upload').disabled);
  assert.match(await page.locator('#server-connection-status').textContent(),/Connected/);
  await page.getByRole('button',{name:'＋ Add slide'}).click();
  assert.equal(await page.locator('#source-local').isVisible(),false);
  await page.getByRole('option',{name:/Shared slides/}).click();
  await page.getByRole('option',{name:/synthetic-sample.png/}).click();
  await page.getByRole('button',{name:'Open selected slide'}).click();
  await page.waitForFunction(()=>document.querySelector('#slide-title').textContent==='synthetic-sample.png' && viewer.world.getItemAt(0));
  await page.waitForFunction(()=>viewer.world.getItemAt(0)?.getFullyLoaded());
  assert.ok(requests.some(url=>url.includes('/server/api/slides/') && url.includes('/slide_files/')),'Remote display tiles were not streamed');
  assert.equal((await (await page.request.get('http://127.0.0.1:8768/api/slides')).json()).slides.length,0);
  const remote=await (await page.request.get('http://127.0.0.1:8768/server/api/agent/slides')).json();
  assert.equal(remote.slides.length,1);assert.equal(remote.slides[0].name,'synthetic-sample.png');
  await page.locator('#workspace-source').selectOption('local');
  await page.waitForURL('http://127.0.0.1:8768/');
  await page.waitForFunction(()=>document.querySelector('#slide-title').textContent==='Open a slide to begin');
  assert.equal(await page.locator('.slide-card').count(),0);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:true,checks:['GPU server picker','index in place','remote pyramid stream','separate local library','restricted agent metadata','storage switching']}));
 }finally{
  if(browser)await browser.close();
  process.kill('SIGTERM');
  await new Promise(resolve=>process.exitCode!==null?resolve():process.once('exit',resolve));
  rmSync(root,{recursive:true,force:true});
 }
})().catch(error=>{console.error(error);globalThis.process.exit(1);});
