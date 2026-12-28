// Native CDP request ownership and explicit browser/profile settlement.
import {mkdtemp, lstat, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {spawn} from 'node:child_process';

export async function connectCDP(socket, timeout = 10000) {
  if (socket.readyState > 1) throw new Error('CDP socket closed');
  if (socket.readyState !== 1) await new Promise((resolve,reject)=>{
    const finish=error=>{clearTimeout(timer);for(const [event,listener] of listeners)socket.removeEventListener(event,listener);error?reject(error):resolve();};
    const listeners=[['open',()=>finish()],['error',()=>finish(new Error('CDP socket error'))],['close',()=>finish(new Error('CDP socket closed'))]];
    const timer=setTimeout(()=>finish(new Error('CDP open timed out')),timeout);
    for(const [event,listener] of listeners)socket.addEventListener(event,listener);
  });
  let sequence=0, closed;
  const pending=new Map(), subscribers=new Set();
  const stop=error=>{
    closed=error;
    for(const operation of pending.values()){clearTimeout(operation.timer);operation.reject(error);}
    pending.clear();
    subscribers.clear();
    for (const [event, listener] of listeners) socket.removeEventListener(event, listener);
  };
  function message(event) {
    let reply;
    try {
      reply=JSON.parse(event.data);
      if (reply?.method) for (const listener of subscribers) listener(reply);
    } catch (error) {
      stop(new Error('CDP message error',{cause:error}));
      return;
    }
    const operation=pending.get(reply?.id);
    if(!operation)return;
    pending.delete(reply.id);clearTimeout(operation.timer);
    if(reply.error)operation.reject(new Error(JSON.stringify(reply.error)));else operation.resolve(reply.result);
  }
  const listeners=[['close',()=>stop(new Error('CDP socket closed'))],['error',()=>stop(new Error('CDP socket error'))],['message',message]];
  for (const [event, listener] of listeners) socket.addEventListener(event,listener);
  if (socket.readyState !== 1) {
    stop(new Error('CDP socket closed'));
    throw closed;
  }
  const command=(method,params={})=>new Promise((resolve,reject)=>{
    if(closed || socket.readyState!==1){reject(closed || new Error('CDP socket closed'));return;}
    const id=++sequence;
    const timer=setTimeout(()=>{pending.delete(id);reject(new Error(`CDP ${method} timed out`));},timeout);
    pending.set(id,{resolve,reject,timer});
    try {socket.send(JSON.stringify({id,method,params}));}
    catch(error){pending.delete(id);clearTimeout(timer);reject(error);}
  });
  command.subscribe=listener=>{
    if (closed) throw closed;
    subscribers.add(listener);
    return ()=>subscribers.delete(listener);
  };
  command.dispose=()=>stop(new Error('CDP session disposed'));
  return command;
}

export async function createProfile(prefix='articulous-browser-') {
  if (typeof prefix!=='string' || !prefix || /[/\\]/.test(prefix)) throw new TypeError('Invalid browser profile prefix');
  const path=await mkdtemp(join(tmpdir(),prefix));
  try {
    const identity=await lstat(path,{bigint:true});
    return Object.freeze({path,dev:identity.dev,ino:identity.ino});
  } catch (cause) {
    throw new Error(`Browser profile identity unavailable; retained: ${path}`, {cause});
  }
}

async function removeProfile(profile) {
  const identity=await lstat(profile.path,{bigint:true});
  if (!identity.isDirectory() || identity.dev!==profile.dev || identity.ino!==profile.ino) throw new Error('Browser profile identity changed; retained');
  await rm(profile.path,{recursive:true,force:true,maxRetries:10,retryDelay:100});
}

function exited(child,timeout) {
  if(child.exitCode!==null || child.signalCode!==null)return Promise.resolve(true);
  return new Promise(resolve=>{
    const finish=value=>{clearTimeout(timer);child.removeListener('exit',done);resolve(value);};
    const done=()=>finish(true);
    const timer=setTimeout(()=>finish(false),timeout);
    child.once('exit',done);
  });
}

function awaitNativePhase(child,timeout) {
  return new Promise((resolve,reject)=>{
    const tail=Buffer.alloc(64*1024);
    let written=0, deadlineError, timer;
    function record(chunk) {
      const bytes=chunk.subarray(-tail.length);
      written+=chunk.length;
      const start=(written-bytes.length)%tail.length;
      const copied=bytes.copy(tail,start);
      bytes.copy(tail,0,copied);
    }
    function diagnostic() {
      if(written<=tail.length)return tail.toString('utf8',0,written);
      const end=written%tail.length;
      return '[truncated] '+Buffer.concat([tail.subarray(end),tail.subarray(0,end)]).toString('utf8');
    }
    function finish(error) {
      clearTimeout(timer);
      child.stderr.removeListener('data',record);
      child.removeListener('error',failed);
      child.removeListener('close',closed);
      if (error) reject(error);
      else resolve();
    }
    function failed(error) {
      if (!deadlineError) finish(error);
    }
    function closed(code) {
      if (deadlineError) finish(deadlineError);
      else finish(code===0 ? undefined : new Error('Native browser fence failed: '+diagnostic()));
    }
    function expire() {
      deadlineError=new Error('Native browser fence timed out; profile retained');
      timer=setTimeout(()=>{
        child.unref();
        finish(deadlineError);
      },250);
      child.stderr.removeListener('data',record);
      child.stderr.destroy();
      child.kill('SIGKILL');
    }
    timer=setTimeout(expire,timeout+1000);
    child.stderr.on('data',record);
    child.on('error',failed);
    child.on('close',closed);
  });
}

function nativePhase(phase, timeout) {
  const python=process.env.ARTICULOUS_PYTHON;
  if (!python) return Promise.reject(new Error('Browser fence requires Articulous-owned Linux session'));
  const child=spawn(python,['-m','articulous.backends.browser_fence',String(process.pid),phase,String(timeout/1000)],{stdio:['ignore','ignore','pipe']});
  return awaitNativePhase(child,timeout);
}

async function fenceBrowser(chrome,timeout,control) {
  if(chrome.exitCode===null && chrome.signalCode===null){
    await control('terminate',timeout);
    if(!await exited(chrome,timeout)){
      await control('fence',timeout);
      if(!await exited(chrome,timeout))throw new Error('Chromium did not exit after SIGKILL');
    }
  }
  await control('fence',timeout);
}

async function closeServer(server,timeout) {
  let timer;
  try {
    await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(new Error('HTTP server close timed out')),timeout);
      server.close(error=>error ? reject(error) : resolve());
    });
  } finally {
    clearTimeout(timer);
  }
}

export async function stopBrowser(chrome,server,profile,timeout=2000,control=nativePhase) {
  const failures=[];
  try {await fenceBrowser(chrome,timeout,control);}
  catch(error) {failures.push(error);}
  const closing=closeServer(server,timeout);
  try {server.closeAllConnections();}
  catch(error) {failures.push(error);}
  try {await closing;}
  catch(error) {failures.push(error);}
  if(failures.length===1) throw failures[0];
  if(failures.length) throw new AggregateError(failures,'Browser teardown failed',{cause:failures[0]});
  await removeProfile(profile);
}
