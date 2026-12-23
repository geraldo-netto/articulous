import {readFileSync} from 'node:fs';
const {coverageRows}=await import(process.env.ARTICULOUS_NATIVE_COVERAGE);
const tools=['browser-session.mjs','javascript-syntax.mjs','native-coverage.mjs'];
const expected=new Map(tools.map(name=>[name,readFileSync(new URL(name,process.env.ARTICULOUS_NATIVE_COVERAGE),'utf8')]));
const files=new Map();
for(const path of process.argv.slice(2))for(const script of JSON.parse(readFileSync(path,'utf8'))){
 if(!expected.has(script.name)||expected.get(script.name)!==script.source)throw new Error('Unexpected native tooling source: '+script.name);
 if(!files.has(script.name))files.set(script.name,{source:script.source,runs:[]});
 files.get(script.name).runs.push(script.functions);
}
if(files.size!==expected.size)throw new Error('Missing native tooling counters');
console.log(JSON.stringify(coverageRows(files)));
