import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {appendFile,mkdtemp,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {debuggingPort} from './browser-startup.mjs';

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
