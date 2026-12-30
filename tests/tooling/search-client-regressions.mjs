// THEME-002: neutral consumer, bounded batches, invalid data and lifecycle interleavings.
import assert from 'node:assert/strict';
import {runInNewContext} from 'node:vm';
await import(process.env.ARTICULOUS_SEARCH_CLIENT);
const api=globalThis.SearchClient;
const rows=Array.from({length:503},(_,index)=>({url:`https://example.test/prefix/entry-${index}/`,title:`Title ${index}`,description:'Description',tags:['Some Tag']}));
function metadata(item,url){return {path:url.pathname,language:'neutral',tagRoot:'/custom/taxonomy/'};}
{
 const NativeMap=globalThis.WeakMap;
 let maps=0;
 globalThis.WeakMap=class extends NativeMap {
  constructor(...args){super(...args);maps++;}
 };
 try {
  const scalar=api.prepareIndex(rows,'https://example.test',()=>({n:1,key:'text',nullable:null}));
  assert.equal(maps,0);
  assert.ok(scalar.every(entry=>Object.isFrozen(entry.tags)));
  const shared=Object.freeze([{value:1}]);
  const [first,second]=api.prepareIndex(rows.slice(0,2),'https://example.test',()=>({shared,alias:shared}));
  assert.equal(maps,2);
  assert.equal(first.shared,first.alias);
  assert.notEqual(first.shared,second.shared);
  assert.notEqual(first.shared[0],second.shared[0]);
  assert.ok(Object.isFrozen(first.shared[0]));
 } finally {globalThis.WeakMap=NativeMap;}
}
function select(items){return items;}
function match(items,query){return items.filter(item=>item.haystack.includes(query));}
function deferred(){let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};}
function fixture(overrides={}){
 const events={loads:0,prepared:0,selected:0,clear:0,loading:0,failed:[],published:[],appended:[]};
 const options={origin:'https://example.test/prefix',
  load:async()=>{events.loads++;return rows;},
  prepare(item,url){events.prepared++;return metadata(item,url);},
  select(items){events.selected++;return select(items);},match,
  renderer:{clear(){events.clear++;},loading(){events.loading++;},failed(error){events.failed.push(error);},
   create(){return [];},append(container,item){events.appended.push(item);container.push(item);},
   publish(container,count){events.published.push({container,count});}},...overrides};
 return {options,events,controller:api.create(options)};
}
{
 const f=fixture();await f.controller.search('title');
 assert.equal(f.events.published[0].count,503);assert.equal(f.events.published[0].container.length,503);
 assert.equal(f.events.prepared,503);assert.equal(f.events.selected,1);
 await f.controller.search('description');assert.equal(f.events.loads,1);
 await f.controller.search('');assert.equal(f.events.clear,1);
 f.controller.dispose();f.controller.reset();f.controller.dispose();await f.controller.search('title');
 assert.equal(f.events.clear,1);
}
{
 // The haystack is lower-cased the same way whatever language the browser runs in.
 const native=String.prototype.toLocaleLowerCase;
 String.prototype.toLocaleLowerCase=function(){return this.replace(/I/g,'ı').toLowerCase();};
 try{
  const prepared=api.prepareIndex([{url:'/x',title:'INTEL Title',description:'Init',tags:['IPv6']}],'https://example.test',metadata);
  assert.equal(prepared[0].haystack,'intel title init ipv6');
 }finally{String.prototype.toLocaleLowerCase=native;}
}
for(const invalid of [null,false,0,{},'data'])assert.throws(()=>api.prepareIndex(invalid,'https://example.test',metadata),/index/);
for(const invalid of [null,{}, {url:'',title:'x',description:'x'},
 {url:'/x',title:4,description:'x'}, {url:'/x',title:'x',description:null},
 {url:'/x',title:'x',description:'x',tags:'tag'}, {url:'/x',title:'x',description:'x',tags:[4]},
 {url:'javascript:bad()',title:'x',description:'x'}, {url:'http://[',title:'x',description:'x'}]){
 assert.throws(()=>api.prepareIndex([invalid],'https://example.test',metadata));
}
{
 const prepared=api.prepareIndex([{url:'/prefix/item/',title:'É',description:'Text'}],'https://example.test',metadata);
 assert.equal(prepared[0].language,'neutral');assert.ok(Object.isFrozen(prepared[0].tags));assert.ok(Object.isFrozen(prepared[0]));
 assert.equal(api.normalizeSlug(' C++ / C# '),'c-c');
 assert.equal(api.normalizeSlug('Some Tag'),'some-tag');
 assert.equal(api.normalizeSlug('日本語'),'');
}
for(const batchSize of [0,-1,1.5,NaN,Infinity,Number.MAX_SAFE_INTEGER+1])assert.throws(()=>fixture({batchSize}),/batch size/);
{
 const f=fixture();await assert.rejects(f.controller.search(null),/must be text/);f.controller.dispose();
}
{
 let fail=true;const f=fixture({load:async()=>{if(fail)throw new Error('offline');return rows;}});
 await f.controller.search('title');assert.equal(f.events.failed.length,1);
 fail=false;await f.controller.search('title');assert.equal(f.events.published[0].count,503);f.controller.dispose();
}
{
 let fail=true;const f=fixture({match:items=>fail?{}:items});
 await f.controller.search('title');assert.equal(f.events.failed.length,1);
 fail=false;await f.controller.search('title');assert.equal(f.events.published[0].count,503);f.controller.dispose();
}
{
 const pending=deferred();let loads=0;
 const f=fixture({load:()=>{loads++;return pending.promise;}});
 const first=f.controller.search('absent'),last=f.controller.search('title');
 pending.resolve(rows);await Promise.all([first,last]);
 assert.equal(loads,1);assert.equal(f.events.published.length,1);assert.equal(f.events.published[0].count,503);f.controller.dispose();
}
{
 const pending=deferred();const f=fixture({load:()=>pending.promise});
 const work=f.controller.search('title');await Promise.resolve();f.controller.dispose();pending.resolve(rows);await work;
 assert.equal(f.events.prepared,0);assert.equal(f.events.published.length,0);
}
{
 const f=fixture();const work=f.controller.search('title');f.controller.dispose();await work;
 assert.equal(f.events.loads,1);assert.equal(f.events.published.length,0);
}
{
 let controller,prepared=0;
 const f=fixture({prepare(item,url){prepared++;controller.dispose();return metadata(item,url);}});controller=f.controller;
 await controller.search('title');assert.equal(prepared,1);assert.equal(f.events.published.length,0);
}
{
 let controller;
 const f=fixture({select(items){controller.dispose();return items;}});controller=f.controller;
 await controller.search('title');assert.equal(f.events.published.length,0);
}
{
 let controller;
 const f=fixture({prepare(item,url){controller.dispose();return metadata(item,url);},load:async()=>rows.slice(0,1)});controller=f.controller;
 await controller.search('title');assert.equal(f.events.published.length,0);
}
{
 let controller;
 const f=fixture({renderer:{...fixture().options.renderer,loading(){controller.reset();}}});controller=f.controller;
 await controller.search('title');assert.equal(f.events.loads,0);
}
{
 let controller,appended=0,published=0;
 const f=fixture({renderer:{clear(){},loading(){},failed(error){throw error;},create(){return [];},
  append(){appended++;controller.reset();},publish(){published++;}}});controller=f.controller;
 await controller.search('title');assert.equal(appended,1);assert.equal(published,0);controller.dispose();
}
{
 const pending=deferred();const f=fixture({load:async()=>rows.slice(0,200),schedule:()=>pending.promise,batchSize:2});
 const work=f.controller.search('title');
 while(f.events.appended.length<2)await new Promise(resolve=>setImmediate(resolve));
 f.controller.reset();pending.resolve();await work;
 assert.equal(f.events.appended.length,2);assert.equal(f.events.published.length,0);f.controller.dispose();
}
{
 let controller,appended=0;
 const f=fixture({batchSize:2,renderer:{clear(){},loading(){},failed(error){throw error;},create(){return [];},
  append(){appended++;if(appended===2)controller.dispose();},publish(){throw new Error('late publish');}}});controller=f.controller;
 await controller.search('title');assert.equal(appended,2);
}
{
 let controller;
 const f=fixture({batchSize:2,renderer:{clear(){},loading(){},failed(error){throw error;},create(){return [];},
  append(){queueMicrotask(()=>controller.dispose());},publish(){throw new Error('late publish');}}});controller=f.controller;
 await controller.search('title');
}
{
 const native=globalThis.MessageChannel;
 globalThis.MessageChannel=class extends native{constructor(){super();this.port2.postMessage=()=>{throw new Error('post fault');};}};
 try{const f=fixture({batchSize:2});await f.controller.search('title');assert.equal(f.events.failed.length,1);f.controller.dispose();}
 finally{globalThis.MessageChannel=native;}
}
console.log('THEME-002 neutral search consumer and lifecycle passed');

{
 let admitted=false;
 const f=fixture({load:()=>{admitted=true;return Promise.resolve(rows);}});
 const work=f.controller.search('title');
 assert.ok(admitted,'THEME-002 preserves synchronous load admission');
 await work;f.controller.dispose();
}
{
 let fail=true;
 const f=fixture({load(){if(fail)throw new Error('synchronous loader failure');return Promise.resolve(rows);}});
 await f.controller.search('title');assert.equal(f.events.failed.length,1);
 fail=false;await f.controller.search('title');assert.equal(f.events.published[0].count,503);f.controller.dispose();
}

{
 const native=globalThis.MessageChannel, admitted=deferred();
 globalThis.MessageChannel=class extends native{
  constructor(){super();this.port2.postMessage=()=>admitted.resolve();}
 };
 try {
  const f=fixture();
  const work=f.controller.search('title');
  await admitted.promise;
  assert.equal(f.events.prepared,200);
  assert.equal(f.events.selected,0);
  f.controller.dispose();
  await work;
  assert.equal(f.events.prepared,200);
  assert.equal(f.events.published.length,0);
 } finally {
  globalThis.MessageChannel=native;
 }
}
{
 const f=fixture({load:async()=>null});
 await f.controller.search('title');
 assert.match(f.events.failed[0].message,/Invalid search index/);
 f.controller.dispose();
}
{
 const sparse=rows.slice(0,2);delete sparse[0];
 const f=fixture({load:async()=>sparse,match:items=>items.filter(Boolean)});
 await f.controller.search('title');
 assert.equal(f.events.prepared,1);
 assert.equal(f.events.published[0].count,1);
 f.controller.dispose();
}

// AUDIT26-11: a synchronous loader can trigger a second query.
{
 let calls=0, nested;
 const pending=deferred();
 const f=fixture({load(){
  if (++calls===1) nested=f.controller.search('description');
  return pending.promise;
 }});
 const first=f.controller.search('title');
 assert.equal(calls,1);
 pending.resolve(rows.slice(0,1));
 await Promise.all([first,nested]);
 await f.controller.search('title');
 assert.equal(calls,1);
 assert.deepEqual(f.events.published.map(result=>result.count),[1,1]);
 f.controller.dispose();
}

{
  let controller, creates = 0;
  const f = fixture({
    match(items) { controller.reset(); return items; },
    renderer: {...fixture().options.renderer, create() { creates++; return []; }}
  });
  controller = f.controller;
  await controller.search('title');
  assert.equal(creates, 0, 'REVIEW27-15 reset during matching stops renderer admission');
  controller.dispose();
}

{
 const item={url:'/original',title:'Title',description:'Text',tags:['tag']};
 const [record]=api.prepareIndex([item],'https://example.test',(raw,url)=>{
  raw.url='/different';raw.title=null;raw.description=42;raw.tags.push('changed');
  return {destination:url.pathname};
 });
 assert.deepEqual(record,{destination:'/original',url:'/original',title:'Title',
  description:'Text',tags:['tag'],haystack:'title text tag'},'REVIEW29-20 retain validated row fields');
}

{
 const row={url:'/item',title:'Item',description:'Text',tags:[]};
 for(const size of [1,2,7]){
  for(let index=0;index<size;index++){
   const sparse=Array(size).fill('tag');delete sparse[index];
   assert.throws(()=>api.prepareIndex([{...row,tags:sparse}],'https://example.test',metadata),
    /Invalid search entry/,'REVIEW29-21 every tag slot must contain a string');
  }
 }
 for(const tags of [[],[''],['a','']]){
  assert.deepEqual(api.prepareIndex([{...row,tags}],'https://example.test',metadata)[0].tags,tags);
 }
}

// REVIEW28-56: the injected scheduler owns preparation yields independently of rendering.
{
 const native=globalThis.MessageChannel;
 globalThis.MessageChannel=undefined;
 try {
  for(const size of [199,200,201,400,401]){
   let calls=0;
   const f=fixture({load:async()=>rows.slice(0,size),batchSize:503,
    schedule:async signal=>{assert.equal(signal.aborted,false);calls++;}});
   await f.controller.search('title');
   assert.deepEqual(f.events.failed,[]);
   assert.equal(calls,Math.floor((size-1)/200));
   assert.equal(f.events.published[0].count,size);
   f.controller.dispose();
  }
 } finally {globalThis.MessageChannel=native;}
}
{
 const started=deferred();
 const f=fixture({load:async()=>rows.slice(0,201),
  schedule:signal=>new Promise(resolve=>{
   signal.addEventListener('abort',resolve,{once:true});
   started.resolve(signal);
  })});
 const work=f.controller.search('title');
 const signal=await started.promise;
 assert.equal(f.events.prepared,200);
 f.controller.dispose();await work;
 assert.ok(signal.aborted);
 assert.equal(f.events.prepared,200);
 assert.equal(f.events.published.length,0);
 assert.deepEqual(f.events.failed,[]);
}
{
 let prepared=0,scheduled=0;
 const f=fixture({load:async()=>rows.slice(0,201),
  prepare(item,url){if(++prepared===200)f.controller.dispose();return metadata(item,url);},
  schedule:async()=>{scheduled++;}});
 await f.controller.search('title');
 assert.equal(prepared,200);
 assert.equal(scheduled,0);
 assert.equal(f.events.published.length,0);
}

{
 const invalidSelections=[null,undefined,false,0,'selection',{},new Set()];
 for(const invalid of invalidSelections){
  let attempts=0,loads=0,matches=0;
  const f=fixture({
   load:async()=>{loads++;return rows.slice(0,1);},
   select(items){attempts++;return attempts===1?invalid:items;},
   match(items){matches++;return items;}
  });
  await f.controller.search('title');
  assert.match(f.events.failed[0].message,/Search selection must return an array/);
  assert.equal(matches,0);
  await f.controller.search('title');
  await f.controller.search('title');
  assert.deepEqual([attempts,loads,matches],[2,2,2]);
  assert.deepEqual(f.events.published.map(result=>result.count),[1,1]);
  f.controller.dispose();
 }
}
{
 const f=fixture({load:async()=>rows.slice(0,1),select:()=>[]});
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[]);
 assert.equal(f.events.published[0].count,0);
 f.controller.dispose();
}

{
 const f=fixture({load:async()=>rows.slice(0,1),select:async items=>items});
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[]);
 assert.equal(f.events.published[0].count,1);
 f.controller.dispose();
}

{
 const row=rows[0], links=['one'], meta=Object.create(null);
 meta.links=links;meta.alias=links;meta.self=meta;
 const f=fixture({
  load:async()=>[row],
  prepare:()=>({meta}),
  match(items){
   assert.ok(Object.isFrozen(items));
   return items;
  }
 });
 await f.controller.search('title');
 const first=f.events.published[0].container[0];
 links.push('two');meta.owner='mutated';
 await f.controller.search('title');
 const second=f.events.published[1].container[0];
 assert.equal(first,second);
 assert.deepEqual(second.meta.links,['one']);assert.equal(second.meta.links,second.meta.alias);
 assert.equal(second.meta.self,second.meta);assert.equal(second.meta.owner,undefined);
 assert.ok(Object.isFrozen(second.meta));assert.ok(Object.isFrozen(second.meta.links));
 f.controller.dispose();
}

{
 let retained;
 const f=fixture({load:async()=>rows.slice(0,2),
  select(items){retained=items.slice();return retained;}
 });
 await f.controller.search('title');
 retained.reverse();retained.pop();
 await f.controller.search('title');
 assert.deepEqual(f.events.published.map(item=>item.container.map(entry=>entry.title)),[
  ['Title 0','Title 1'],['Title 0','Title 1']
 ]);
 f.controller.dispose();
}

{
 const metadata=[undefined,1,'immutable',null,Symbol('atom')];
 delete metadata[1];
 const [entry]=api.prepareIndex([rows[0]],'https://example.test',()=>({metadata}));
 assert.ok(Object.isFrozen(entry.metadata));
 assert.ok(!(1 in entry.metadata));
 assert.notEqual(entry.metadata,metadata);
 class CustomList extends Array {}
 for(const borrowed of [new Date(0),new Map(),new Set(),new URL('/item','https://example.test'),()=>{},new CustomList()]){
  const [record]=api.prepareIndex([rows[0]],'https://example.test',()=>({borrowed}));
  assert.equal(record.borrowed,borrowed);
  assert.equal(Object.isFrozen(borrowed),false);
 }
}

{
 const foreign=runInNewContext(`
  class CustomList extends Array {}
  class Route {}
  const route={segments:['one']};
  route.segments.push(route);
  ({route,alias:route.segments,list:new CustomList(),instance:new Route(),date:new Date()})
 `);
 const [entry]=api.prepareIndex([rows[0]],'https://example.test',()=>foreign);
 foreign.route.segments[0]='two';
 foreign.route.alias='changed';
 assert.ok(Object.isFrozen(entry.route));
 assert.ok(Object.isFrozen(entry.route.segments));
 assert.equal(entry.route.alias,undefined);
 assert.equal(entry.route.segments[0],'one');
 assert.equal(entry.route.segments[1],entry.route);
 assert.equal(entry.alias,entry.route.segments);
 for(const key of ['list','instance','date']){
  assert.equal(entry[key],foreign[key]);
  assert.equal(Object.isFrozen(entry[key]),false);
 }
}

function nest(depth,leaf){
 let value=leaf;
 for(let level=0;level<depth;level++)value=level%2?[value]:{next:value};
 return value;
}
function unnest(value,leaf){
 let depth=0;
 while(value!==leaf){assert.ok(Object.isFrozen(value));value=Array.isArray(value)?value[0]:value.next;depth++;}
 return depth;
}
{
 const leaf=new Date(0);
 for(const depth of [0,1,2,8000,50000]){
  const [entry]=api.prepareIndex([rows[0]],'https://example.test',()=>({deep:nest(depth,leaf)}));
  assert.equal(unnest(entry.deep,leaf),depth,'REVIEW31-018 nesting depth is not bounded by the call stack');
 }
}
{
 let attempts=0;
 const leaf=new Date(0);
 const f=fixture({load:async()=>rows.slice(0,1),prepare(){
  const deep=nest(50000,leaf);
  if(++attempts===1)Object.defineProperty(deep,'late',{enumerable:true,get(){throw new Error('unreadable metadata');}});
  return {deep};
 }});
 await f.controller.search('title');assert.match(f.events.failed[0].message,/unreadable metadata/);
 await f.controller.search('title');assert.equal(f.events.published[0].count,1);
 assert.equal(unnest(f.events.published[0].container[0].deep,leaf),50000);
 f.controller.dispose();
}

function seeded(seed){
 return limit=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed%limit;};
}
function randomGraph(pick){
 const leaves=[null,undefined,NaN,'text',7,new Date(0),new Map(),()=>{}];
 const nodes=Array.from({length:1+pick(30)},()=>[()=>[],()=>({}),()=>Object.create(null)][pick(3)]());
 for(const node of nodes)for(let edge=pick(6);edge>0;edge--){
  const value=pick(4)?nodes[pick(nodes.length)]:leaves[pick(leaves.length)];
  node[Array.isArray(node)?node.length:'key'+pick(9)]=value;
 }
 return nodes[0];
}
function assertSameGraph(source,copy){
 const pairs=new Map([[source,copy]]);
 for(const [original,snapshot] of pairs){
  assert.notEqual(snapshot,original);assert.ok(Object.isFrozen(snapshot));
  assert.equal(Object.getPrototypeOf(snapshot),Object.getPrototypeOf(original));
  assert.deepEqual(Reflect.ownKeys(snapshot),Reflect.ownKeys(original));
  for(const key of Object.keys(original))assertSameValue(original[key],snapshot[key],pairs);
 }
 assert.equal(new Set(pairs.values()).size,pairs.size);
}
function assertSameValue(original,snapshot,pairs){
 const plain=Array.isArray(original)||[null,Object.prototype].includes(Object.getPrototypeOf(Object(original)));
 if(original==null||!plain){assert.ok(Object.is(snapshot,original));return;}
 if(pairs.has(original))assert.equal(snapshot,pairs.get(original));
 else pairs.set(original,snapshot);
}
for(let seed=0;seed<300;seed++){
 const graph=randomGraph(seeded(seed));
 const [entry]=api.prepareIndex([rows[0]],'https://example.test',()=>({graph}));
 assertSameGraph(graph,entry.graph);
}

function deferredSelection(){
 const selecting=deferred(),selection=deferred();
 let loads=0;
 const f=fixture({load:async()=>{loads++;return rows.slice(0,2);},
  select(items){selecting.resolve(items);return selection.promise;}});
 return {f,selecting,selection,loads:()=>loads};
}
{
 const {f,selecting,selection}=deferredSelection();
 const work=f.controller.search('title');
 const items=await selecting.promise;
 let reads=0;
 const late=[...items];
 Object.defineProperty(late,0,{get(){reads++;return items[0];}});
 f.controller.dispose();selection.resolve(late);await work;
 assert.equal(reads,0,'REVIEW31-019 a selection settling after disposal is not read');
 assert.deepEqual([f.events.failed,f.events.published],[[],[]]);
}
{
 const {f,selecting,selection,loads}=deferredSelection();
 const work=f.controller.search('title');
 const items=await selecting.promise;
 f.controller.reset();selection.resolve(items);await work;
 assert.equal(f.events.published.length,0);
 await f.controller.search('title');
 assert.equal(loads(),1,'REVIEW31-019 reset keeps the settled selection reusable');
 assert.equal(f.events.published[0].count,2);
 f.controller.dispose();
}

{
 // REVIEW31-025: a matcher may reuse one scratch array between and during renders.
 const mutations=[scratch=>{scratch.length=0;},scratch=>{scratch.reverse();},scratch=>{scratch.push(scratch[0]);}];
 for(const mutate of mutations)for(const batchSize of [1,2,5]){
  const scratch=[];
  const f=fixture({load:async()=>rows.slice(0,5),batchSize,schedule:async()=>mutate(scratch),
   match(items){scratch.splice(0,Infinity,...items);return scratch;}});
  const {append}=f.options.renderer;
  f.options.renderer.append=(container,item)=>{append(container,item);if(batchSize===5)mutate(scratch);};
  await f.controller.search('title');
  assert.deepEqual(f.events.failed,[]);
  assert.equal(f.events.published[0].count,5);
  assert.deepEqual(f.events.published[0].container.map(item=>item.title),rows.slice(0,5).map(row=>row.title));
  f.controller.dispose();
 }
}
{
 let reads=0,readsBeforeRender;
 const f=fixture({load:async()=>rows.slice(0,3),
  batchSize:2,
  match:items=>new Proxy(items,{get(target,key){
   assert.notEqual(key,'slice','render batches borrow the frozen match array');
   if(/^\d+$/.test(String(key)))reads++;
   return target[key];
  }})});
 f.options.renderer.create=()=>{readsBeforeRender=reads;return [];};
 await f.controller.search('title');
 assert.equal(readsBeforeRender,0,'REVIEW33-021 inspect descriptors without invoking getters');
 assert.equal(reads,3,'REVIEW31-025 frozen matches are rendered without a copy');
 assert.equal(f.events.published[0].count,3);
 f.controller.dispose();
}

{
 class ClassMetadata {route='/item/';get label(){return this.route;}}
 const unsupported=[undefined,null,false,0,'text',Symbol('atom'),()=>{},[],['item'],new ClassMetadata(),
  new Date(0),new Map(),Promise.resolve({}),Object.create({inherited:true})];
 const supported=[()=>({}),()=>Object.create(null),()=>({nested:new ClassMetadata()}),()=>({url:null,isPrototypeOf:1})];
 for(const value of unsupported)assert.throws(()=>api.prepareIndex([rows[0]],'https://example.test',()=>value),
  /Search preparation must return a plain record/,'REVIEW31-022 reject metadata whose members would be dropped');
 for(const make of supported){
  const [entry]=api.prepareIndex([rows[0]],'https://example.test',make);
  assert.equal(entry.title,rows[0].title);
 }
 for(let seed=0;seed<100;seed++){
  const pick=seeded(seed),size=1+pick(450),position=pick(size),value=unsupported[pick(unsupported.length)];
  let index=0,valid=false;
  const f=fixture({load:async()=>rows.slice(0,size),schedule:async()=>{},
   prepare:()=>index++===position&&!valid?value:supported[pick(supported.length)]()});
  await f.controller.search('title');
  assert.match(f.events.failed[0].message,/must return a plain record/);
  assert.equal(index,position+1);
  valid=true;await f.controller.search('title');
  assert.equal(f.events.published[0].count,size);
  f.controller.dispose();
 }
}

// REVIEW31-024: gaps and undefined entries are dropped at every array boundary.
{
 const withGaps=(items,pick)=>{
  const result=[];
  for(const item of items){
   for(let extra=pick(3);extra>0;extra--)pick(2)?result.push(undefined):result.length++;
   result.push(item);
  }
  result.length+=pick(3);
  return result;
 };
 const wanted=rows.slice(0,3),titles=wanted.map(row=>row.title);
 const published=async overrides=>{
  const f=fixture({load:async()=>wanted,match:items=>items,...overrides});
  await f.controller.search('title');
  assert.deepEqual(f.events.failed,[]);
  const [{container,count}]=f.events.published;
  f.controller.dispose();
  assert.equal(count,container.length);
  return container.map(item=>item.title);
 };
 for(let seed=0;seed<100;seed++){
  const gap=items=>withGaps(items,seeded(seed));
  assert.deepEqual(api.prepareIndex(gap(wanted),'https://example.test',metadata).map(item=>item.title),titles);
  assert.deepEqual(await published({load:async()=>gap(wanted)}),titles);
  assert.deepEqual(await published({select:gap}),titles);
  assert.deepEqual(await published({match:gap}),titles);
  assert.deepEqual(await published({match:items=>Object.freeze(gap(items))}),titles);
 }
 for(const length of [4,2048,2049,1000000]){
  const gaps=items=>{
   const result=new Array(length);
   Object.setPrototypeOf(result,{1:null,[length-1]:null});
   result[0]=items[0];
   return result;
  };
  const expected=[titles[0]];
  assert.deepEqual(await published({load:async()=>gaps(wanted)}),expected);
  assert.deepEqual(await published({select:gaps}),expected);
  assert.deepEqual(await published({match:items=>Object.freeze(gaps(items))}),expected);
 }
 for(const empty of [Array(3),[undefined],[]]){
  assert.deepEqual(api.prepareIndex(empty,'https://example.test',metadata),[]);
  for(const boundary of [{load:async()=>empty},{select:()=>empty},{match:()=>empty}])assert.deepEqual(await published(boundary),[]);
 }
 for(let seed=0;seed<30;seed++){
  const pick=seeded(seed),size=[1,199,200,201,401][pick(5)];
  const malformed=rows.slice(0,size);
  malformed[pick(size)]=[null,false,1,{},'row'][pick(5)];
  const data=withGaps(malformed,pick);
  assert.throws(()=>api.prepareIndex(data,'https://example.test',metadata),/Invalid search entry/);
  const f=fixture({load:async()=>data,schedule:async()=>{}});
  await f.controller.search('title');
  assert.match(f.events.failed[0].message,/Invalid search entry/);
  assert.equal(f.events.selected,0);
  f.controller.dispose();
 }
}

for(let seed=0;seed<32;seed++){
 const pick=seeded(seed),size=2+pick(10),index=1+pick(size-1);
 let yielded=false,reads=0;
 const f=fixture({load:async()=>rows.slice(0,size),batchSize:1,schedule:async()=>{yielded=true;},
  match(items){
   const result=[...items];
   Object.defineProperty(result,index,{get(){reads++;return yielded?undefined:items[index];}});
   return Object.freeze(result);
  }});
 await f.controller.search('title');
 assert.equal(reads,1);
 assert.deepEqual(f.events.appended.map(entry=>entry.title),rows.slice(0,size).map(row=>row.title));
 f.controller.dispose();
}

{
 let selected;
 const f=fixture({select:async items=>{selected=items;return items;},match(items){
  assert.equal(items,selected,'identity selection retains the prepared index');
  return items;
 }});
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[]);
 assert.equal(f.events.appended.length,rows.length);
 f.controller.dispose();
}

for(let seed=0;seed<12;seed++){
 const pick=seeded(seed),size=[199,200,201,401][pick(4)],input=new Array(2**32-1);
 const wanted=rows.slice(0,size);
 for(let i=0;i<size;i++)Object.defineProperty(input,10000*i,{value:wanted[i],configurable:true});
 input['010000']=null;
 input['4294967295']=null;
 input[3000.5]=null;
 const f=fixture({load:async()=>input,match:items=>items,schedule:async()=>{input.length=0;}});
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[]);
 assert.deepEqual(f.events.appended.map(entry=>entry.title),wanted.map(row=>row.title));
 f.controller.dispose();
}

{
 const f=fixture(), failure=new Error('loading failed');
 const original=f.options.renderer.loading;
 f.options.renderer.loading=()=>{throw failure;};
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[failure]);
 assert.equal(f.events.loads,0);
 f.options.renderer.loading=()=>{f.controller.reset();throw failure;};
 await f.controller.search('title');
 assert.deepEqual(f.events.failed,[failure]);
 f.options.renderer.loading=original;
 await f.controller.search('title');
 assert.equal(f.events.published.length,1);
 f.controller.dispose();
}

{
 const paused=deferred(), signals=[];
 const f=fixture({load:async()=>rows.slice(0,20),batchSize:1,
  schedule(signal){signals.push(signal);return paused.promise;}});
 const first=f.controller.search('title');
 while (!signals.length) await Promise.resolve();
 const second=f.controller.search('title');
 await first;
 assert.ok(signals[0].aborted);
 while (signals.length<2) await Promise.resolve();
 f.controller.reset();
 await second;
 assert.ok(signals[1].aborted);
 assert.equal(f.events.published.length,0);
 assert.equal(f.events.prepared,20);
 paused.resolve();
 f.controller.dispose();
}

for (const action of ['search','reset','dispose']) {
 const waiting=deferred(), started=deferred();
 const f=fixture({async match(items,query,signal){
  if(query==='old'){started.resolve(signal);return waiting.promise;}
  assert.equal(signal.aborted,false);
  assert.equal(items.length,rows.length);
  return [...items].reverse();
 }});
 const old=f.controller.search('old');
 const signal=await started.promise;
 await f.controller[action]('new');
 await old;
 assert.ok(signal.aborted);
 let reads=0;
 waiting.resolve(Object.defineProperty([],0,{get(){reads++;return rows[0];}}));
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(reads,0);
 const expected=action==='search' ? [...rows].reverse() : [];
 assert.deepEqual(f.events.appended.map(item=>item.title),expected.map(item=>item.title));
 assert.equal(f.events.published.length,Number(action==='search'));
 assert.deepEqual(f.events.failed,[]);
 f.controller.dispose();
}

for(let seed=0;seed<12;seed++){
 const pick=seeded(seed),size=[0,1,199,200,201,503][pick(6)];
 const invalid=[null,false,1,{},'text',{length:2**32}][pick(6)];
 const f=fixture({async match(items,query){
  if(query==='bad')return invalid;
  if(query==='error')throw new Error('matcher failed');
  return items.slice(0,size);
 }});
 await f.controller.search('bad');
 await f.controller.search('error');
 await f.controller.search('valid');
 assert.match(f.events.failed[0].message,/must return an array/);
 assert.match(f.events.failed[1].message,/matcher failed/);
 assert.equal(f.events.published[0].count,size);
 f.controller.dispose();
}

for (const reversed of [false,true]) {
 const input=new Array(10001), reads=[];
 for (const index of [4000,8000,10000]) {
  Object.defineProperty(input,index,{get(){reads.push(index);return rows[0];}});
 }
 const selected=reversed ? new Proxy(input,{ownKeys:target=>Reflect.ownKeys(target).reverse()}) : input;
 assert.equal(api.prepareIndex(selected,'https://example.test',metadata).length,3);
 assert.deepEqual(reads,[4000,8000,10000]);
}

for (const length of [2047,2048,2049,1_048_575,1_048_576,1_048_577]) {
 const input=new Array(length);
 let reads=0;
 Object.defineProperty(input,0,{get(){reads++;return rows[0];}});
 input[length-1]=rows[1];
 const admitted=api.prepareIndex(input,'https://example.test',metadata);
 assert.equal(reads,1);
 assert.deepEqual(admitted.map(row=>row.title),[rows[0].title,rows[1].title]);
}
