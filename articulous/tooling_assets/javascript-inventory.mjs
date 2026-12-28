import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {parseJavaScript} from './javascript-syntax.mjs';

const [mode, input, ...paths] = process.argv.slice(2);

function compact(tree, kinds) {
  const body = [];
  const stack = [tree];
  while (stack.length) {
    const current = stack.pop();
    const {type, start, end, loc, value} = current;
    if (kinds.has(type) || type === 'StaticBlock') body.push({type, start, end, loc});
    if (type === 'PropertyDefinition' && value) {
      body.push({type, start, end, loc, value:{start:value.start,end:value.end,loc:value.loc}});
    }
    for (const child of Object.values(current)) {
      if (child && typeof child === 'object') stack.push(child);
    }
  }
  return {type:'Program', body};
}

function inventory(path, kinds) {
  const bytes = readFileSync(path);
  try {
    const {tree} = parseJavaScript(bytes.toString('utf8'), false);
    return [path, createHash('sha256').update(bytes).digest('hex'), compact(tree, kinds)];
  } catch (error) {
    throw new Error(path + ': ' + error.message, {cause:error});
  }
}

if (mode === 'parser') {
  const require = createRequire(import.meta.url);
  const name = process.env.ARTICULOUS_ACORN || 'acorn';
  process.stdout.write(JSON.stringify([require(name).version, require.resolve(name)]));
} else if (mode === 'tree') {
  const {tree} = parseJavaScript(readFileSync(input,'utf8'),false);
  process.stdout.write(JSON.stringify(tree, (_,value) => typeof value === 'bigint' ? null : value));
} else {
  const kinds = new Set(JSON.parse(input));
  process.stdout.write(JSON.stringify(paths.map(path => inventory(path, kinds))));
}
