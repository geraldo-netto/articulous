import assert from 'node:assert/strict';

export async function evaluate(command,expression) {
  const result=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
  assert.ok(!result.exceptionDetails,JSON.stringify(result.exceptionDetails));
  return result.result.value;
}

export async function measureMode(command,mode,url,native) {
  const failures=[];
  const unsubscribe=command.subscribe(message=>{
    if(message.method==='Runtime.exceptionThrown') failures.push(message.params.exceptionDetails);
  });
  try {
    await navigate(command,url);
    const cases=await evaluate(command,'CodeTest.run()');
    await evaluate(command,'new Promise(resolve=>setTimeout(resolve,0))');
    await native.capture();
    assert.equal(failures.length,0,`Uncaught browser exception in ${mode}: ${JSON.stringify(failures)}`);
    return cases;
  } finally {unsubscribe();}
}

export async function navigate(command,url,timeout=10000) {
  const navigation=await command('Page.navigate',{url});
  assert.ok(!navigation.errorText,navigation.errorText);
  const deadline=Date.now()+timeout;
  const ready=`location.href===${JSON.stringify(url)} && document.readyState==='complete' && typeof CodeTest!=='undefined'`;
  while(!await evaluate(command,ready)) {
    assert.ok(Date.now()<deadline,'Page load protocol timed out');
    await new Promise(resolve=>setTimeout(resolve,10));
  }
}
