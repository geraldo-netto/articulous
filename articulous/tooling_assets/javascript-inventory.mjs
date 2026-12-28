import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
const [mode, input, parser, ...paths] = process.argv.slice(2);
if (parser) process.env.ARTICULOUS_ACORN = parser;
const {parseJavaScript} = await import('./javascript-syntax.mjs');
const properties = new Set(['Property', 'MethodDefinition', 'PropertyDefinition']);

function span({type, start, end, loc}) {
  return {type, start, end, loc};
}

function collectScope(node, kinds, body) {
  const {type, value} = node;
  if (kinds.has(type) || type === 'StaticBlock') body.push(span(node));
  if (!properties.has(type) || !value) return;
  if (kinds.has(value.type)) {
    body.push({...span(node), value:span(value)});
    return value;
  }
  if (type === 'PropertyDefinition') body.push({...span(node), value:span(value)});
}

function compact(tree, kinds) {
  const body = [];
  const stack = [tree];
  while (stack.length) {
    const current = stack.pop();
    const captured = collectScope(current, kinds, body);
    for (const child of Object.values(current)) {
      if (!child || typeof child !== 'object') continue;
      stack.push(child === captured ? Object.values(child) : child);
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
