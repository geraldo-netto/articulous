import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {access,appendFile,mkdtemp,rm,writeFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {debuggingPort,withBrowser,withCDP} from './browser-startup.mjs';
const {createProfile,stopBrowser}=await import(process.env.ARTICULOUS_BROWSER_SESSION);

for(const stage of ['profile','spawn','connect','fence']) {
  const server=createServer();
  let owned,closed=false;
  async function allocate(prefix) {
    if(stage==='profile') throw new Error(stage);
    owned=await createProfile(prefix);
    return owned;
  }
  function launch() {
    if(stage==='spawn') throw new Error(stage);
    return {exitCode:0,signalCode:null};
  }
  function stop(chrome,http,profile) {
    return stopBrowser(chrome,http,profile,200,async()=>{
      if(stage==='fence') throw new Error(stage);
    });
  }
  function run() {
    return withCDP({close(){closed=true;}},async()=>{throw new Error('connect');},assert.fail);
  }
  try {
    await assert.rejects(withBrowser(server,{createProfile:allocate,launch,stopBrowser:stop},run),new RegExp(stage));
    assert.equal(server.listening,false);
    assert.equal(closed,stage==='connect'||stage==='fence');
    if(stage==='fence') await access(owned.path);
    else if(owned) await assert.rejects(access(owned.path),{code:'ENOENT'});
  } finally {
    if(owned) await rm(owned.path,{recursive:true,force:true});
  }
}

function child() {
  return Object.assign(new EventEmitter(),{stderr:new EventEmitter(),exitCode:null,signalCode:null});
}

const profile={path:await mkdtemp(join(tmpdir(),'articulous-port-'))};
const file=join(profile.path,'DevToolsActivePort');
try {
  const failed=child();
  const startup=debuggingPort(profile,failed,500);
  failed.emit('error',new Error('spawn failure'));
  await assert.rejects(startup,/spawn failure/);
  const stopped=child();
  stopped.signalCode='SIGTERM';
  await assert.rejects(debuggingPort(profile,stopped,500),/Chromium exited/);
  await writeFile(file,'');
  const partial=debuggingPort(profile,child(),1000);
  await delay(30);
  await appendFile(file,'42');
  await delay(30);
  await appendFile(file,'13\n/devtools/browser');
  assert.equal(await partial,4213);
  for(const port of [1,65535]) {
    await writeFile(file,port+'\r\n');
    assert.equal(await debuggingPort(profile,child()),port);
  }
  let seed=31011;
  for(const invalid of ['','0','65536','-1','1.5','2e3','1 ',...Array.from({length:20},()=>{
    seed=(1664525*seed+1013904223)>>>0;
    return String(65536+seed);
  })]) {
    await writeFile(file,invalid+'\n');
    await assert.rejects(debuggingPort(profile,child()),/Invalid Chromium debugging port/);
  }
  await writeFile(file,'12');
  await assert.rejects(debuggingPort(profile,child(),25),/timed out/);
} finally {await rm(profile.path,{recursive:true,force:true});}
