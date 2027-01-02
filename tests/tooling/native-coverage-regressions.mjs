// BUILD-012: retain sources while their native script contexts still exist.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {getEventListeners} from 'node:events';
const {collector,mergeCounters} = await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
const file='/assets/js/example.js', source='function run() { return 1; }';
const expected=new Map([[file,Buffer.from(source)]]);
function fixture() {
  const socket=new EventTarget(), scripts=new Map();
  let counters=[];
  async function command(method,params) {
    if(method==='Profiler.takePreciseCoverage')return {result:counters};
    assert.ok(scripts.has(params.scriptId),'No script for id: '+params.scriptId);
    return {scriptSource:scripts.get(params.scriptId)};
  }
  function parsed(id,body=source) {
    scripts.set(id,body);
    socket.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({method:'Debugger.scriptParsed',params:{scriptId:id,url:'http://localhost'+file}})}));
    counters=[{scriptId:id,url:'http://localhost'+file,functions:[counter(body,''),counter(body,'run')]}];
    return counters[0].functions;
  }
  return {socket,command,parsed,forget:()=>scripts.clear()};
}
{
  const f=fixture(), native=collector(f.command,expected,f.socket);
  f.parsed('lost');await Promise.resolve();f.forget();
  await native.capture();assert.equal(native.report()[0].percent,100);
}
{
  const f=fixture(), native=collector(f.command,expected,f.socket);
  f.parsed('first');await native.capture();
  f.parsed('second','function run() { return 2; }');
  await assert.rejects(native.capture(),/differs from its expected file/);
}
{
  const substituted='function run() { return 2; }';
  const f=fixture(), native=collector(f.command,expected,f.socket);
  for(const id of ['first','second']) {
    f.parsed(id,substituted);
    await assert.rejects(native.capture(),/differs from its expected file/);
  }
  assert.throws(()=>native.report(),/missing native counters/);
}
{
  const unicode="function run() { return '🎨é'; }", f=fixture();
  for(const bytes of [Buffer.from(unicode),Buffer.from('\ufeff'+unicode)]) {
    const native=collector(f.command,new Map([[file,bytes]]),f.socket);
    f.parsed(bytes.length,unicode);await native.capture();
    assert.equal(native.report().length,2);
  }
  assert.throws(()=>collector(f.command,new Map([[file,Buffer.from([0x2f,0x2f,0xff])]]),f.socket),{name:'TypeError'});
}
{
  let seed=31006;
  const random=limit=>(seed=(seed*1103515245+12345)%2147483648)%limit;
  for(let round=0;round<64;round++) {
    const offset=random(source.length), changed=source.slice(0,offset)+' '+source.slice(offset+random(2));
    const f=fixture(), native=collector(f.command,expected,f.socket);
    f.parsed('round',changed);
    if(changed===source) await native.capture();
    else await assert.rejects(native.capture(),/differs from its expected file/);
  }
}
{
  const f=fixture(), native=collector(f.command,expected,f.socket);
  assert.throws(()=>native.report(),/missing native counters/);
  f.parsed('gone');f.forget();await native.capture();
  assert.equal(native.report().length,2);
}
{
  const f=fixture();
  for(let index=0;index<10;index++) {
    const native=collector(f.command,expected,f.socket);
    assert.equal(getEventListeners(f.socket,'message').length,1);
    f.parsed(String(index));
    await native.capture();
    native.report();
    native.dispose();
    native.dispose();
    assert.equal(getEventListeners(f.socket,'message').length,0);
  }
}
{
  const f=fixture(), native=collector(f.command,expected,f.socket);
  const first=f.parsed('one');
  first.pop();
  await native.capture();
  assert.throws(()=>native.report(),/Missing native counters for function/);
  first[0].ranges.length=0;
  const second=f.parsed('two');
  second.shift();
  await native.capture();
  assert.ok(native.report().every(row=>row.percent===100));
  const invalid=f.parsed('three');
  invalid.push(invalid[1]);
  await native.capture();
  await native.capture();
  assert.throws(()=>native.report(),/Duplicate native function/);
  native.dispose();
}
console.log('BUILD-012 source lifetime regressions passed');
{
  const withoutDetail=(functions,index)=>{functions[index].isBlockCoverage=false;};
  const measure=async (...runs)=>{
    const f=fixture(), native=collector(f.command,expected,f.socket);
    for(const [id,change] of runs.entries()) {change(f.parsed(String(id)));await native.capture();}
    return native;
  };
  const detailed=()=>{}, leftFunction=run=>withoutDetail(run,1), leftModule=run=>withoutDetail(run,0);
  for(const runs of [[detailed,leftFunction],[leftFunction,detailed],[leftModule,detailed],[leftModule,leftFunction]]) {
    assert.ok((await measure(...runs)).report().every(row=>row.percent===100));
  }
  const onlyLeft=await measure(leftFunction);
  assert.throws(()=>onlyLeft.report(),/Missing native counters for function/);
  const uncalled=run=>{withoutDetail(run,1);run[1].ranges[0].count=0;};
  const neverRun=await measure(leftFunction,uncalled);
  assert.throws(()=>neverRun.report(),/below 80/);
  for(const flag of [undefined,null,0,'false']) {
    const malformed=await measure(detailed,run=>{run[1].isBlockCoverage=flag;});
    assert.throws(()=>malformed.report(),/block coverage/);
    assert.throws(()=>malformed.counters(),/block coverage/);
  }

  const transfer=native=>JSON.parse(JSON.stringify(native.counters()));
  const [module,called]=await Promise.all([measure(leftFunction),measure(leftModule)].map(async run=>transfer(await run)));
  for(const runs of [[module,called],[called,module]]) {
    assert.deepEqual(mergeCounters(expected,runs).map(row=>row.percent),[100,100]);
  }
  assert.throws(()=>mergeCounters(expected,[module]),/Missing native counters for function/);
  assert.throws(()=>mergeCounters(expected,[called]),/Missing native counters for module/);
  assert.throws(()=>mergeCounters(expected,[]),/missing native counters/);
  assert.throws(()=>mergeCounters(new Map(),[module]),/Unexpected measured file/);
  const foreign=structuredClone(called);
  foreign[0].functions[0].identity='1:2';
  assert.throws(()=>mergeCounters(expected,[foreign]),/Unexpected native function boundary/);
}
{
  const body='function f(a){\n if(a) return 1;\n else return 2;\n}\nf();';
  const bytes=new Map([[file,Buffer.from(body)]]), branch=text=>{
    const startOffset=body.indexOf(text);return {startOffset,endOffset:startOffset+text.length,count:0};
  };
  const run=async missed=>{
    const command=async method=>method==='Debugger.getScriptSource' ? {scriptSource:body}
      : {result:[{scriptId:'1',url:'http://localhost'+file,functions:[counter(body,''),
        {functionName:'f',isBlockCoverage:true,ranges:[{startOffset:0,endOffset:body.indexOf('\nf();'),count:1},branch(missed)]}]}]};
    const native=collector(command,bytes,new EventTarget());
    await native.capture();
    return native;
  };
  const parts=await Promise.all([run('return 1;'),run('else return 2;')]);
  assert.throws(()=>parts[1].report(),/below 80/);
  const rows=mergeCounters(bytes,parts.map(part=>part.counters()));
  assert.ok(rows.every(row=>row.percent===100));
  assert.deepEqual(rows.map(row=>row.line),[1,1]);
}
{
 const socket=new EventTarget();
 const native=collector(async method=>{
  if(method==='Profiler.takePreciseCoverage')return {result:[{scriptId:'missing',url:'http://localhost'+file,functions:[]}]};
  throw new Error('unavailable source');
 },expected,socket);
 await assert.rejects(native.capture(),/unavailable source/);
}
{
 const {coverageRows}=await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
 const body='function parent() {\n function child() { return 1; }\n return 2;\n}';
 const childStart=body.indexOf('function child'),childEnd=body.indexOf('}',childStart)+1;
 const parent={functionName:'parent',isBlockCoverage:true,ranges:[{startOffset:0,endOffset:body.length,count:1},{startOffset:body.indexOf('return 2'),endOffset:body.length,count:1}]};
 const child={functionName:'child',isBlockCoverage:false,ranges:[{startOffset:childStart,endOffset:childEnd,count:0}]};
 const module=counter(body,'');
 assert.throws(()=>coverageRows(new Map([[file,{source:body,runs:[[module,parent],[module,parent,child]]}]])),/below 80/);
}

{
 const {coverageRows}=await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
 const body=readFileSync(new URL('../../articulous/theme_assets/assets/js/code-blocks.js',import.meta.url),'utf8');
 assert.throws(()=>coverageRows(new Map([[file,{source:body,runs:[[]]}]])),/missing native counters/i);
}

function counter(body,name,fragment=body,count=1) {
 const startOffset=body.indexOf(fragment);
 return {functionName:name,isBlockCoverage:count>0,ranges:[{startOffset,endOffset:startOffset+fragment.length,count}]};
}

const {coverageRows}=await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
function checked(body,functions) {
 return coverageRows(new Map([[file,{source:body,runs:[functions]}]]));
}

{
 const body='function f(){return 1;}\nf();', module=counter(body,''), fn=counter(body,'f','function f(){return 1;}');
 assert.equal(checked(body,[module,fn]).length,2);
 assert.throws(()=>checked(body,[module]),/Missing native counters for function/);
 assert.throws(()=>checked(body,[fn]),/Missing native counters for module/);
 assert.throws(()=>checked(body,[module,fn,fn]),/Duplicate native function/);
 assert.throws(()=>checked(body,[module,counter(body,'wrong','return 1;')]),/Unexpected native function boundary/);
 for(const field of ['startOffset','endOffset','count']) {
  for(const value of [-1,0.5,NaN,Infinity,true,undefined]) {
   const invalid=structuredClone(fn);invalid.ranges[0][field]=value;
   assert.throws(()=>checked(body,[module,invalid]),/Invalid native counter/);
  }
 }
 for(const ranges of [[],[{startOffset:0,endOffset:body.length+1,count:1}],
   [fn.ranges[0],{...fn.ranges[0],count:0}],
   [{startOffset:2,endOffset:2,count:1}],
   [fn.ranges[0],{startOffset:2,endOffset:fn.ranges[0].endOffset+1,count:1}],
   [fn.ranges[0],{startOffset:2,endOffset:10,count:1},{startOffset:4,endOffset:12,count:1}]]) {
  assert.throws(()=>checked(body,[module,{functionName:'f',ranges}]),/Invalid native counter/);
 }
 assert.throws(()=>checked(body,[module,{...fn,functionName:1}]),/Invalid native function name/);
 assert.throws(()=>checked(body,[module,counter(body,'f','function f(){return 1;}',0)]),/below 80/);
}

{
 const body='function outer(){function nested(){return 1;}return 2;}\nouter();';
 assert.throws(()=>checked(body,[counter(body,''),counter(body,'outer',body.split('\n')[0])]),/Missing native counters for function/);
 const whole='function f(){return 1;}';
 assert.throws(()=>checked(whole,[counter(whole,''),counter(whole,'f',whole,0)]),/below 80/);
 assert.equal(checked('',[counter('','')])[0].percent,100);
 for(const body of ['class A{x=1;}', 'class A{static {void 0;}}']) {
  assert.throws(()=>checked(body,[counter(body,'')]),/implicit class scopes is unsupported/);
 }
}

{
 const methods=['m(){return 1;}','get x(){return 2;}','async n(){}','*g(){}','["q"](){}'];
 const body='class A{static /*gap*/ m(){return 1;} get x(){return 2;} async n(){} *g(){} ["q"](){}}';
 assert.equal(checked(body,[counter(body,''),...methods.map(text=>counter(body,'method',text))]).length,6);
 const object='const o={m(){return 1;},get x(){return 2;},f:function(){return 3;}};';
 const parts=['m(){return 1;}','get x(){return 2;}','function(){return 3;}'];
 assert.equal(checked(object,[counter(object,''),...parts.map(text=>counter(object,'method',text))]).length,4);
}

{
 const inner='function inner(){ return 1; }';
 const fragment='function outer(){\r\n '+inner+'\r\n return 2;\r\n}';
 const body='// 🎨\r\n'+fragment;
 const mod=counter(body,''), outer=counter(body,'outer',fragment), inside=counter(body,'inner',inner);
 const statement=body.indexOf('return 2');
 outer.ranges.push({startOffset:statement,endOffset:statement+9,count:1});
 const rows=checked(body,[mod,outer,inside]);
 assert.equal(rows.find(row=>row.function==='outer').line,2);
 assert.equal(rows.find(row=>row.function==='inner').line,3);
 assert.ok(rows.every(row=>row.percent===100));
}

{
 const fn='function first(){\n'+' void 0;\n'.repeat(16)+'}';
 const body=fn+'\nfirst();\nvoid 0;\nvoid 0;\nvoid 0;\nvoid 0;';
 const mod=counter(body,'');
 mod.ranges.push({startOffset:body.indexOf('void 0;',fn.length),endOffset:body.length,count:0});
 assert.throws(()=>checked(body,[mod,counter(body,'first',fn)]),/below 80/); // REVIEW28-64
}

{
 const body='function run(){\n /* comment */ work();\n /* start\n prose without an asterisk\n end */\n return 0;\n}';
 const module=counter(body,''), fn=counter(body,'run');
 const measured=checked(body,[module,fn]).find(row=>row.function==='run');
 assert.equal(measured.executable,3);
 assert.equal(measured.covered,3);
 const startOffset=body.indexOf('work();');
 fn.ranges.push({startOffset,endOffset:startOffset+'work();'.length,count:0});
 assert.throws(()=>checked(body,[module,fn]),/below 80%/);
}

{
 const fragment='function run(){\u2028 first();\u2029 second();\r\n third();\n}';
 const body="void '🧪';\r"+fragment;
 const module=counter(body,''), fn=counter(body,'run',fragment);
 const measured=checked(body,[module,fn]).find(row=>row.function==='run');
 assert.equal(measured.line,2);
 assert.equal(measured.executable,4);
 assert.equal(measured.covered,4);
 const startOffset=body.indexOf('second();');
 fn.ranges.push({startOffset,endOffset:startOffset+'second();'.length,count:0});
 assert.throws(()=>checked(body,[module,fn]),/below 80%/);
}

{
 const body='function f(){\n return 1;\n}\nf();', module=counter(body,''), fragment=body.slice(0,body.indexOf('}')+1);
 const detailed=counter(body,'f',fragment), uncalled=counter(body,'f',fragment,0);
 const merged=(...runs)=>coverageRows(new Map([[file,{source:body,runs:runs.map(fn=>[module,fn])}]]));
 for(const isBlockCoverage of [false,undefined,null,0,1,'true']) {
  const functionOnly={...detailed,isBlockCoverage};
  assert.throws(()=>checked(body,[module,functionOnly]),/block coverage/);
  assert.throws(()=>merged(detailed,functionOnly),/block coverage/);
  assert.throws(()=>merged(functionOnly,detailed),/block coverage/);
 }
 assert.throws(()=>checked(body,[{...module,isBlockCoverage:false},detailed]),/block coverage/);
 const hidden={...uncalled,ranges:[...uncalled.ranges,{startOffset:0,endOffset:fragment.length-1,count:1}]};
 assert.throws(()=>checked(body,[module,hidden]),/block coverage/);
 assert.throws(()=>checked(body,[module,uncalled]),/below 80/);
 assert.ok(merged(uncalled,detailed).every(row=>row.percent===100));
 const empty='function f(){}\nf();';
 assert.ok(checked(empty,[counter(empty,''),counter(empty,'f','function f(){}')]).every(row=>row.percent===100));
}

{
 const methods=Array.from({length:256},(_,i)=>'get ["key'+i+'"](){return '+i+';}');
 const body='class A{'+methods.map(method=>'static /* gap */ '+method).join('')+'}';
 const rows=checked(body,[counter(body,''),...methods.map(text=>counter(body,'getter',text))]);
 assert.equal(rows.length,methods.length+1);
}

{
 const callbacks=Array.from({length:2048},(_,i)=>'()=>('+i+')');
 const body='['+callbacks.join(',')+'];';
 const rows=checked(body,[counter(body,''),...callbacks.map(text=>counter(body,'callback',text))]);
 assert.equal(rows.length,callbacks.length+1);
 assert.ok(rows.every(row=>row.line===1 && row.percent===100));
}

for (const stage of ['Profiler.takePreciseCoverage','Debugger.getScriptSource']) {
  const waiting=Promise.withResolvers(), resume=Promise.withResolvers();
  let requests=0;
  async function command(method) {
    requests++;
    if (stage===method) {waiting.resolve(); await resume.promise;}
    if (method==='Debugger.getScriptSource') return {scriptSource:source};
    return {result:[{scriptId:'test',url:'http://localhost'+file,functions:[]}]};
  }
  const native=collector(command,expected,new EventTarget());
  const pending=native.capture();
  await waiting.promise;
  native.dispose();
  native.dispose();
  resume.resolve();
  await pending;
  await native.capture();
  assert.equal(requests,stage==='Profiler.takePreciseCoverage'?1:2);
  assert.throws(()=>native.report(),/missing native counters/);
}
