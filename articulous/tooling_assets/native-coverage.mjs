// REV-064: union native execution across page loads, without excluding any asset.
import assert from 'node:assert/strict';
import {parseJavaScript} from './javascript-syntax.mjs';

function subscribe(command, socket, listener) {
  if (command.subscribe) return command.subscribe(listener);
  const receive = event => listener(JSON.parse(event.data));
  socket.addEventListener('message', receive);
  return () => socket.removeEventListener('message', receive);
}

// Capture on scriptParsed, before navigation can destroy the owning context.
// Cache by native ID, never by URL: each measured version must match its file bytes.
function scriptSources(command, expected, socket) {
  const sources = new Map();
  function retain(scriptId) {
    if (!sources.has(scriptId)) {
      sources.set(scriptId, command('Debugger.getScriptSource', {scriptId})
        .then(result => ({source:result.scriptSource}), error => ({error})));
    }
    return sources.get(scriptId);
  }
  function parsed(message) {
    if (message.method !== 'Debugger.scriptParsed') return;
    const script = message.params;
    if (!script.url.startsWith('http')) return;
    if (expected.has(new URL(script.url).pathname)) retain(script.scriptId);
  }
  const unsubscribe = subscribe(command, socket, parsed);
  async function sourceFor(scriptId) {
    const result = await retain(scriptId);
    if (result.error) throw result.error;
    return result.source;
  }
  sourceFor.dispose = () => {
    unsubscribe();
    sources.clear();
  };
  return sourceFor;
}

function decodedSources(files) {
  const decoder = new TextDecoder('utf-8', {fatal:true});
  return new Map([...files].map(([file, bytes]) => [file, decoder.decode(bytes)]));
}

function assertMeasured(files, expected) {
  assert.deepEqual([...files.keys()].sort(), [...expected.keys()].sort(), 'REV-064 missing native counters for a production asset');
}

// V8 can keep a called function of a document the page has left, but without the
// ranges that say which lines ran. It proves nothing, so other runs must cover it.
function lostDetail(fn) {
  return fn.isBlockCoverage === false && fn.ranges?.length === 1 && fn.ranges[0].count > 0;
}

export function collector(command, expectedFiles, socket) {
  const expected = decodedSources(expectedFiles);
  const files = new Map();
  const sourceFor = scriptSources(command, expected, socket);
  let closed = false;
  function dispose() {
    if (closed) return;
    closed = true;
    sourceFor.dispose();
  }
  async function capture() {
    if (closed) return;
    const precise = await command('Profiler.takePreciseCoverage');
    if (closed) return;
    for (const script of precise.result) {
      if (!script.url.startsWith('http')) continue;
      const file = new URL(script.url).pathname;
      if (!expected.has(file)) continue;
      const source = await sourceFor(script.scriptId);
      if (closed) return;
      assert.equal(source, expected.get(file), `REV-064 measured source differs from its expected file: ${file}`);
      record(file, source, script.functions);
    }
  }
  function record(file, source, functions) {
    if (files.get(file)?.error) return;
    try {
      if (!files.has(file)) files.set(file, sourceCounters(file, source));
      files.get(file).add(functions.filter(fn => !lostDetail(fn)));
    } catch (error) {
      files.set(file, {error});
    }
  }
  function report() {
    assertMeasured(files, expected);
    return reportCoverage(files);
  }
  // JSON values for mergeCounters, so separate browsers can share one report.
  function counters() {
    return [...files].map(([file, measured]) => {
      if (measured.error) throw measured.error;
      return {file, functions:measured.rows()};
    });
  }

  return {capture, report, counters, dispose};
}

export function mergeCounters(expectedFiles, runs) {
  const expected = decodedSources(expectedFiles), files = new Map();
  for (const {file, functions} of runs.flat()) {
    assert.ok(expected.has(file), `Unexpected measured file: ${file}`);
    if (!files.has(file)) files.set(file, sourceCounters(file, expected.get(file)));
    files.get(file).merge(functions);
  }
  assertMeasured(files, expected);
  return reportCoverage(files);
}

function sourceLines(source) {
  const lines=[{begin:0}];
  for (const match of source.matchAll(/\r\n|[\n\r\u2028\u2029]/g)) {
    lines.push({begin:match.index+match[0].length});
  }
  return lines;
}

const nonExecutableTokens=new Set(['{','}','(',')','[',']',';',',','eof']);

function indexExecutableTokens(lines,tokens,children) {
  const regionAt=intervalCursor(children.toSorted(compareRegions));
  for (const token of tokens) {
    if (nonExecutableTokens.has(token.type.label)) continue;
    const line=lines[sourceLine(lines,token.start)-1];
    (line.positions ??= []).push({offset:token.start,owner:regionAt(token.start)});
  }
}

function executablePosition(line,outer) {
  const positions=line.positions;
  if (!positions) return;
  for (let i=lowerBound(positions,'offset',outer.startOffset);i<positions.length;i++) {
    const {offset,owner}=positions[i];
    if (offset>=outer.endOffset) break;
    if (!childOwns(owner,outer,offset)) return offset;
  }
}

function compareRegions(left,right) {
  return left.startOffset-right.startOffset || right.endOffset-left.endOffset;
}

function intervalCursor(regions) {
  const active=[];
  let next=0;
  function retire(position) {
    while (active.length && active.at(-1).endOffset<=position) active.pop();
  }
  return position=>{
    while (next<regions.length && regions[next].startOffset<=position) {
      const region=regions[next++];
      retire(region.startOffset);
      active.push(region);
    }
    retire(position);
    return active.at(-1);
  };
}

function childOwns(child,outer,position) {
  return child && child.startOffset>=outer.startOffset && child.endOffset<=outer.endOffset
    && (child.startOffset!==outer.startOffset || child.endOffset!==outer.endOffset)
    && child.startOffset<=position;
}

function measureFunction(measured,fn,lines) {
  const outer=fn.ranges[0];
  measured.called ||= outer.count>0;
  const rangeAt=intervalCursor(fn.ranges);
  const end=sourceLine(lines,outer.endOffset-1);
  for (let index=sourceLine(lines,outer.startOffset)-1;index<end;index++) {
    const position=executablePosition(lines[index],outer);
    if (position===undefined) continue;
    const range=rangeAt(position) || outer;
    measured.executable.add(index);
    if (range.count>0) measured.covered.add(index);
  }
}

function sourceLine(lines, offset) {
  let low=0, high=lines.length;
  while (low<high) {
    const middle=Math.floor((low+high)/2);
    if (lines[middle].begin<=offset) low=middle+1;
    else high=middle;
  }
  return low;
}

function measuredFunction(functions,identity,file,name,line) {
  if (!functions.has(identity)) functions.set(identity,{file,function:name,line,
    executable:new Set(),covered:new Set(),called:false});
  return functions.get(identity);
}

function recordFunction(file,fn,functions,lines,identity) {
  const line=sourceLine(lines,fn.ranges[0].startOffset);
  measureFunction(measuredFunction(functions,identity,file,fn.functionName || '(module/callback)',line),fn,lines);
}

function functionRow(fn) {
  return {file:fn.file,function:fn.function,line:fn.line,covered:fn.covered.size,executable:fn.executable.size,
    percent:fn.executable.size ? fn.covered.size*100/fn.executable.size : (fn.called ? 100 : 0)};
}

function sourceCounters(file,source) {
  const lines=sourceLines(source), functions=new Map();
  const {tree,tokens}=parseJavaScript(source);
  const children=sourceFunctions(tree,tokens);
  const expected=new Set(children.map(rangeIdentity)), seen=new Set();
  indexExecutableTokens(lines,tokens,children);
  function add(run) {
    const identities=runCounters(run,source.length,expected);
    identities.forEach((identity,index)=>{
      seen.add(identity);
      recordFunction(file,run[index],functions,lines,identity);
    });
  }
  function rows() {
    return [...functions].map(([identity,fn])=>({identity,function:fn.function,line:fn.line,
      executable:[...fn.executable],covered:[...fn.covered],called:fn.called}));
  }
  function merge(run) {
    for (const row of run) {
      assert.ok(row.identity==='module' || expected.has(row.identity),'Unexpected native function boundary');
      const measured=measuredFunction(functions,row.identity,file,row.function,row.line);
      seen.add(row.identity);
      measured.called ||= row.called;
      for (const line of row.executable) measured.executable.add(line);
      for (const line of row.covered) measured.covered.add(line);
    }
  }
  function complete() {
    for (const identity of expected) assert.ok(seen.has(identity),`Missing native counters for function ${identity}`);
    assert.ok(seen.has('module'),'Missing native counters for module');
    return functions.values();
  }
  return {add,rows,merge,complete};
}

export function coverageRows(files) {
  const measured=new Map();
  for (const [file,{source,runs}] of files) {
    const counters=sourceCounters(file,source);
    for (const run of runs) counters.add(run);
    measured.set(file,counters);
  }
  return reportCoverage(measured);
}

function reportCoverage(files) {
  const coverage=[];
  for (const counters of files.values()) {
    if (counters.error) throw counters.error;
    for (const fn of counters.complete()) coverage.push(functionRow(fn));
  }
  for (const fn of coverage) assert.ok(fn.percent>=80,`Per-function coverage below 80%: ${JSON.stringify(fn)}`);
  return coverage;
}

function lowerBound(entries,key,offset) {
  let low=0, high=entries.length;
  while (low<high) {
    const middle=Math.floor((low+high)/2);
    if (entries[middle][key]<offset) low=middle+1;
    else high=middle;
  }
  return low;
}

function methodStart(node,parent,tokens) {
  if (parent?.type==='MethodDefinition') {
    return parent.static ? tokens[lowerBound(tokens,'start',parent.start+1)].start : parent.start;
  }
  if (parent?.type==='Property' && (parent.method || parent.kind!=='init')) return parent.start;
  return node.start;
}

function sourceFunctions(tree,tokens) {
  const pending=[[tree,null]], functions=[];
  while (pending.length) {
    const [node,parent]=pending.pop();
    assert.ok(!['PropertyDefinition','StaticBlock'].includes(node.type),'Native coverage for implicit class scopes is unsupported');
    if (['FunctionDeclaration','FunctionExpression','ArrowFunctionExpression'].includes(node.type)) {
      functions.push({startOffset:methodStart(node,parent,tokens),endOffset:node.end});
    }
    for (const child of syntaxChildren(node)) pending.push([child,node]);
  }
  return functions;
}

function syntaxChildren(node) {
  return Object.values(node).flat().filter(value=>value && typeof value==='object' && typeof value.type==='string');
}

function checkedRange(range,length) {
  assert.ok(Number.isSafeInteger(range.startOffset) && Number.isSafeInteger(range.endOffset),'Invalid native counter offsets');
  assert.ok(range.startOffset>=0 && (range.startOffset<range.endOffset || length===0) && range.endOffset<=length,'Invalid native counter bounds');
  assert.ok(Number.isSafeInteger(range.count) && range.count>=0,'Invalid native counter count');
}

function checkedDetail(fn) {
  assert.equal(typeof fn.isBlockCoverage,'boolean','Invalid native block coverage flag');
  assert.ok(fn.isBlockCoverage || (fn.ranges.length===1 && fn.ranges[0].count===0),'Missing native block coverage for a called function');
}

function checkedFunction(fn,length) {
  assert.equal(typeof fn.functionName,'string','Invalid native function name');
  assert.ok(Array.isArray(fn.ranges) && fn.ranges.length>0,'Invalid native counter ranges');
  const parents=[];
  for (const range of fn.ranges) {
    checkedRange(range,length);
    while (parents.length && range.startOffset>=parents.at(-1).endOffset) parents.pop();
    if (parents.length) {
      const parent=parents.at(-1);
      assert.ok(range.startOffset>=parent.startOffset && range.endOffset<=parent.endOffset,'Invalid native counter nesting');
      assert.ok(range.startOffset!==parent.startOffset || range.endOffset!==parent.endOffset,'Invalid native counter duplicate range');
    }
    parents.push(range);
  }
  const outer=fn.ranges[0];
  assert.ok(fn.ranges.every(range=>range.startOffset>=outer.startOffset && range.endOffset<=outer.endOffset),'Invalid native counter containment');
  checkedDetail(fn);
}

function rangeIdentity(range) {
  return `${range.startOffset}:${range.endOffset}`;
}

function counterIdentity(fn,index,length) {
  const range=fn.ranges[0];
  if (index===0 && fn.functionName==='' && range.startOffset===0 && range.endOffset===length) return 'module';
  return rangeIdentity(range);
}

function runCounters(run,length,expected) {
  const current=new Set();
  return run.map((fn,index)=>{
    checkedFunction(fn,length);
    const identity=counterIdentity(fn,index,length);
    assert.ok(identity==='module' || expected.has(identity),'Unexpected native function boundary');
    assert.ok(!current.has(identity),'Duplicate native function counter');
    current.add(identity);
    return identity;
  });
}
