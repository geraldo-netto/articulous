import assert from 'node:assert/strict';
import vm from 'node:vm';
import {evaluate,measureMode,navigate} from './page-navigation.mjs';

const origin='http://127.0.0.1:8080/?mode=';

for(const fault of [false,true]) {
  const listeners=new Set();
  async function command(method,params) {
    if(method==='Page.navigate') return {};
    if(params.expression==='CodeTest.run()') {
      if(fault) setTimeout(()=>{
        for(const listener of listeners) listener({method:'Runtime.exceptionThrown',params:{exceptionDetails:{text:'late callback'}}});
      },0);
      return {result:{value:['rejection']}};
    }
    await new Promise(resolve=>setTimeout(resolve,0));
    return {result:{value:true}};
  }
  command.subscribe=listener=>{listeners.add(listener);return ()=>listeners.delete(listener);};
  const mode=measureMode(command,'normal',origin+'normal',{capture:async()=>{}});
  if(fault) await assert.rejects(mode,/normal.*late callback/);
  else assert.deepEqual(await mode,['rejection']);
  assert.equal(listeners.size,0);
}

function browser(delay) {
  const runs=[];
  let current=vm.createContext({location:{href:'about:blank'},document:{readyState:'complete'}});
  const pending=[];
  function load(url) {
    const document={readyState:'loading'}, page=vm.createContext({location:{href:url},document});
    pending.push(()=>{current=page;},()=>{page.CodeTest={run:()=>{runs.push(url);return url;}};},()=>{document.readyState='complete';});
  }
  let polls=0;
  async function command(method,params) {
    if(method==='Page.navigate') {
      if(params.url.endsWith('refused')) return {errorText:'net::ERR_CONNECTION_REFUSED'};
      load(params.url);polls=0;return {};
    }
    if(++polls>delay) pending.shift()?.();
    return {result:{value:vm.runInContext(params.expression,current)}};
  }
  return {command,runs};
}

for(const delay of [0,1,3]) {
  const page=browser(delay), urls=['normal','unsupported','missing-toolbar','missing-prism'].map(mode=>origin+mode);
  for(const url of urls) {
    await navigate(page.command,url);
    assert.equal(await evaluate(page.command,'CodeTest.run()'),url);
  }
  assert.deepEqual(page.runs,urls);
}
{
  const page=browser(0);
  await navigate(page.command,origin+'normal');
  await assert.rejects(navigate(page.command,origin+'refused'),/ERR_CONNECTION_REFUSED/);
  const stalled=browser(Infinity);
  await assert.rejects(navigate(stalled.command,origin+'normal',30),/Page load protocol timed out/);
}
