import assert from 'node:assert/strict';

export async function evaluate(command,expression) {
  const result=await command('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
  assert.ok(!result.exceptionDetails,JSON.stringify(result.exceptionDetails));
  return result.result.value;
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
