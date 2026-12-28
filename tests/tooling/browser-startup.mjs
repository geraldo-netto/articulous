import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

async function readPort(path) {
  let text;
  try {text=await readFile(path,'utf8');}
  catch(error) {
    if(error.code==='ENOENT') return;
    throw error;
  }
  if(!text.includes('\n')) return;
  const line=text.slice(0,text.indexOf('\n')).replace(/\r$/,'');
  const port=Number(line);
  if(!/^[0-9]+$/.test(line) || port<1 || port>65535) throw new Error('Invalid Chromium debugging port');
  return port;
}

export async function debuggingPort(profile,chrome,timeout=10000) {
  const deadline=Date.now()+timeout;
  const path=join(profile.path,'DevToolsActivePort');
  let diagnostic='',spawnError;
  chrome.stderr.on('data',data=>{diagnostic=(diagnostic+data).slice(-65536);});
  chrome.on('error',error=>{spawnError=error;});
  while(Date.now()<deadline) {
    const port=await readPort(path);
    if(spawnError) throw spawnError;
    if(chrome.exitCode!==null || chrome.signalCode!==null) throw new Error('Chromium exited: '+diagnostic);
    if(port) return port;
    await delay(10);
  }
  throw new Error('Chromium startup protocol timed out: '+diagnostic);
}
