// REV-095: disconnects, missing replies and dead/stubborn children are bounded.
import assert from 'node:assert/strict';
import {EventEmitter,getEventListeners} from 'node:events';
import childProcess from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
import {PassThrough} from 'node:stream';
import {access, rm, readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
const {connectCDP,stopBrowser,createProfile} = await import(process.env.ARTICULOUS_BROWSER_SESSION);
const pause=ms=>new Promise(done=>setTimeout(done,ms));
class Socket extends EventTarget {
  readyState=0;
  send(text){this.sent=JSON.parse(text);}
  close(){this.readyState=3;this.dispatchEvent(new Event('close'));}
  reply(data){this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(data)}));}
}
async function bounded(promise){return Promise.race([promise,pause(150).then(()=>{throw new Error('operation did not settle');})]);}
for(const failure of ['close','error','timeout']) {
  const socket=new Socket();const opening=connectCDP(socket,20);socket.readyState=1;socket.dispatchEvent(new Event('open'));
  const command=await bounded(opening);const result=command('Test');
  if(failure!=='timeout')socket.dispatchEvent(new Event(failure));
  await assert.rejects(bounded(result),/closed|error|timed out/);
}
{
 const socket=new Socket();await assert.rejects(bounded(connectCDP(socket,20)),/timed out/);
}
{
 const socket=new Socket();const opening=connectCDP(socket,20);socket.readyState=1;socket.dispatchEvent(new Event('open'));
 const command=await opening;const reply=command('Test');socket.reply({id:socket.sent.id,result:{ok:true}});assert.deepEqual(await reply,{ok:true});
 const failed=command('Fail');socket.reply({id:socket.sent.id,error:{message:'bad'}});await assert.rejects(failed,/bad/);
 socket.reply({id:999,result:{}});socket.reply({method:'Event'});socket.close();await assert.rejects(command('Closed'),/closed/);
}
{
 const socket=new Socket();socket.readyState=1;
 const command=await connectCDP(socket,100);
 const {collector}=await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
 const native=collector(command,new Map([['/fixture.js',Buffer.from('')]]),socket);
 const first=[],second=[];
 const unsubscribe=command.subscribe(event=>first.push(event));
 command.subscribe(event=>second.push(event));
 assert.equal(getEventListeners(socket,'message').length,1);
 socket.reply({method:'Debugger.scriptParsed',params:{scriptId:'1',url:'http://localhost/fixture.js'}});
 assert.equal(socket.sent.method,'Debugger.getScriptSource');
 assert.equal(first[0],second[0]);
 socket.reply({id:socket.sent.id,result:{scriptSource:''}});
 unsubscribe();native.dispose();
 socket.reply({method:'Runtime.exceptionThrown'});
 assert.deepEqual([first.length,second.length],[1,2]);
 const pending=command('Await');
 socket.dispatchEvent(new MessageEvent('message',{data:'{'}));
 await assert.rejects(pending,/message error/);
 assert.equal(getEventListeners(socket,'message').length,0);
 assert.throws(()=>command.subscribe(()=>{}),/message error/);
}
for(const dead of [true,false]) {
 const child=new EventEmitter();child.exitCode=null;child.signalCode=dead?'SIGTERM':null;
 const signals=[];child.kill=signal=>{signals.push(signal);if(signal==='SIGKILL'){child.signalCode=signal;child.emit('exit',null,signal);}};
 const profile=await createProfile('morpha-cleanup-test-');let closed=false;
 const server={closeAllConnections(){},close(done){closed=true;done();}};
 const control=async phase=>{if(phase==='terminate')child.kill('SIGTERM');else if(child.signalCode===null)child.kill('SIGKILL');};
 await bounded(stopBrowser(child,server,profile,20,control));assert.ok(closed);await assert.rejects(access(profile.path));
 assert.deepEqual(signals,dead?[]:['SIGTERM','SIGKILL']);
}
{
 const child=new EventEmitter();child.exitCode=null;child.signalCode=null;
 const profile=await createProfile('articulous-uncertain-');let closed=false;
 const server={closeAllConnections(){},close(done){closed=true;done();}};
 try {
  await assert.rejects(bounded(stopBrowser(child,server,profile,20,async()=>{})),/did not exit/);
  assert.ok(closed);await access(profile.path);
 } finally {await rm(profile.path,{recursive:true,force:true});}
}
{
 const socket=new Socket();socket.readyState=1;
 const command=await connectCDP(socket,20);
 const pending=command('Dispose');command.dispose();
 await assert.rejects(pending,/disposed/);await assert.rejects(command('After'),/disposed/);
}
{
 const socket=new Socket();socket.readyState=1;socket.send=()=>{throw new Error('send fault');};
 const command=await connectCDP(socket,20);await assert.rejects(command('Fail'),/send fault/);command.dispose();
}
{
 const socket=new Socket();socket.readyState=1;
 const command=await connectCDP(socket,20);const pending=command('Malformed');
 socket.dispatchEvent(new MessageEvent('message',{data:'broken'}));await assert.rejects(pending,/message error/);
}
{
 const profile=await createProfile('articulous-native-fence-');
 const child={exitCode:0,signalCode:null};
 const server={closeAllConnections(){},close(done){done();}};
 await stopBrowser(child,server,profile);
 await assert.rejects(access(profile.path));
}
for(const prefix of ['',null,'../escape','a/b','a\\b'])await assert.rejects(createProfile(prefix),/prefix/);
for(const event of ['error','close']) {
 const socket=new Socket(), opening=connectCDP(socket,20);
 socket.dispatchEvent(new Event(event));await assert.rejects(opening,/error|closed/);
}
{
 const child=new EventEmitter();child.exitCode=null;child.signalCode=null;
 const profile=await createProfile('articulous-cooperative-');
 const server={closeAllConnections(){},close(done){done();}};
 const control=async phase=>{if(phase==='terminate')setTimeout(()=>{child.exitCode=0;child.emit('exit',0,null);},0);};
 await stopBrowser(child,server,profile,20,control);
}
{
 const profile=await createProfile('articulous-server-uncertain-');
 try {await assert.rejects(stopBrowser({exitCode:0,signalCode:null},{closeAllConnections(){},close(){}},profile,20,async()=>{}),/HTTP server close/);await access(profile.path);}
 finally {await rm(profile.path,{recursive:true,force:true});}
}
{
 const python=process.env.ARTICULOUS_PYTHON;
 const server={closeAllConnections(){},close(done){done();}};
 try {
  delete process.env.ARTICULOUS_PYTHON;
  const missing=await createProfile('articulous-missing-control-');
  await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,missing),/owned Linux/);await access(missing.path);
  process.env.ARTICULOUS_PYTHON='/nonexistent/articulous-python';
  const failed=await createProfile('articulous-failed-control-');
  await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,failed),/ENOENT/);await access(failed.path);
  await checkStuckNativeFence(python,server);
  await checkNoisyNativeFence(python,server);
 } finally {process.env.ARTICULOUS_PYTHON=python;}
}


async function checkStuckNativeFence(python,server) {
 const fake=join(tmpdir(),'slow-python'), pidPath=join(tmpdir(),'slow-python.pid');
 await writeFile(fake,'#!'+python+'\nimport os,pathlib,sys,time\n'
  +'pathlib.Path(__file__+".pid").write_text(str(os.getpid()))\n'
  +'print("diagnostic",file=sys.stderr,flush=True)\ntime.sleep(60)\n',{mode:0o700});
 process.env.ARTICULOUS_PYTHON=fake;
 const profile=await createProfile('articulous-slow-control-');
 const start=performance.now();
 try {
  await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,profile,20),/fence timed out/);
  assert.ok(performance.now()-start<2500,'native watchdog settles before outer test timeout');
  await access(profile.path);
  const pid=Number(await readFile(pidPath,'utf8'));
  assert.throws(()=>process.kill(pid,0),{code:'ESRCH'});
 } finally {
  await rm(profile.path,{recursive:true,force:true});
 }
}


{
 const fake=new EventEmitter();
 fake.stderr=new PassThrough();
 const signals=[];
 fake.kill=signal=>signals.push(signal);
 let released=false;
 fake.unref=()=>{released=true;};
 const spawn=childProcess.spawn;
 childProcess.spawn=()=>fake;
 syncBuiltinESMExports();
 const profile=await createProfile('articulous-late-close-');
 const server={closeAllConnections(){},close(done){done();}};
 try {
  await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,profile,20),/fence timed out/);
  assert.deepEqual(signals,['SIGKILL']);
  assert.ok(released && fake.stderr.destroyed);
  assert.equal(fake.listenerCount('close'),0);
  assert.equal(fake.listenerCount('error'),0);
  assert.equal(fake.stderr.listenerCount('data'),0);
  fake.emit('close',null,'SIGKILL');
  await access(profile.path);
 } finally {
  childProcess.spawn=spawn;
  syncBuiltinESMExports();
  await rm(profile.path,{recursive:true,force:true});
 }
}

async function checkNoisyNativeFence(python,server) {
 const fake=join(tmpdir(),'noisy-python');
 await writeFile(fake,'#!'+python+'\nimport os,time\n'
  +'os.write(2,b"early"+b"x"*200000+b"late \\xe2")\ntime.sleep(.04)\n'
  +'os.write(2,b"\\x82\\xac")\nraise SystemExit(1)\n',{mode:0o700});
 process.env.ARTICULOUS_PYTHON=fake;
 const profile=await createProfile('articulous-noisy-control-');
 try {
  await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,profile),error=>{
   assert.match(error.message,/failed: \[truncated\] x+late €$/);
   assert.ok(error.message.length<66000);
   return true;
  });
 } finally {await rm(profile.path,{recursive:true,force:true});}
}

for (const mode of ['callback','throw','timeout']) {
  const profile=await createProfile('articulous-failed-cleanup-');
  const native=new Error('unable to fence'), http=new Error('unable to close');
  const server={closeAllConnections(){},close(done){
    if(mode==='throw') throw http;
    if(mode==='callback') done(http);
  }};
  try {
    await assert.rejects(stopBrowser({exitCode:0,signalCode:null},server,profile,20,async()=>{throw native;}),error=>{
      assert.ok(error instanceof AggregateError);
      assert.equal(error.cause,native);
      assert.equal(error.errors[0],native);
      if(mode==='timeout') assert.match(error.errors[1].message,/timed out/);
      else assert.equal(error.errors[1],http);
      return true;
    });
    await access(profile.path);
  } finally {await rm(profile.path,{recursive:true,force:true});}
}

{
 const profile=await createProfile('articulous-drain-admission-');
 let finish;
 const server={close(done){finish=done;},closeAllConnections(){finish();}};
 await stopBrowser({exitCode:0,signalCode:null},server,profile,20,async()=>{});
 await assert.rejects(access(profile.path));
}

for (const state of [0,2,3]) {
 const socket=new Socket();
 socket.readyState=state;
 const opening=connectCDP(socket);
 if (state===0) {
  socket.readyState=1;
  socket.dispatchEvent(new Event('open'));
  socket.close();
 }
 await assert.rejects(bounded(opening),/socket closed/);
 for (const event of ['close','open','error','message']) assert.equal(getEventListeners(socket,event).length,0);
}

{
 const fs=(await import('node:fs/promises')).default;
 const original=fs.lstat, cause=new Error('inspection failure');
 let retained;
 try {
  fs.lstat=async path=>{retained=path;throw cause;};
  syncBuiltinESMExports();
  await assert.rejects(createProfile(),error=>error.cause===cause && error.message.includes(retained));
  await access(retained);
 } finally {
  fs.lstat=original;
  syncBuiltinESMExports();
  if (retained) await rm(retained,{recursive:true});
 }
}
