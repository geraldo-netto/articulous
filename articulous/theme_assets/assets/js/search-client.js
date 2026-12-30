/* Optional search controller. Callers own paths, matching, rendering and UI text. */
globalThis.SearchClient = (() => {
  function prepareTags(raw) {
    if (raw == null) return Object.freeze([]);
    if (!Array.isArray(raw)) throw new Error('Invalid search entry');
    const tags = [...raw];
    if (!tags.every(tag => typeof tag === 'string')) throw new Error('Invalid search entry');
    return Object.freeze(tags);
  }

  function validateRow(url, title, description) {
    if (typeof url !== 'string' || !url.trim() ||
        typeof title !== 'string' || typeof description !== 'string') {
      throw new Error('Invalid search entry');
    }
  }

  function isRecordPrototype(prototype) {
    return prototype === null || prototype === Object.prototype ||
      (Object.getPrototypeOf(prototype) === null && Object.hasOwn(prototype, 'isPrototypeOf'));
  }

  function admitValue(value, seen, pending) {
    if (value === null || typeof value !== 'object') return value;
    if (seen.has(value)) return seen.get(value);
    const prototype = Object.getPrototypeOf(value);
    const array = Array.isArray(value);
    // Each realm's Array.prototype is itself an array. A subclass prototype isn't.
    if (array ? !Array.isArray(prototype) : !isRecordPrototype(prototype)) {
      return value;
    }
    const result = array ? new Array(value.length) : Object.create(prototype);
    seen.set(value, result);
    pending.push({source:value, target:result, array});
    return result;
  }

  function copyProperties({source, target, array}, seen, pending) {
    for (const key of Reflect.ownKeys(source)) {
      if (array && key === 'length') continue;
      const {enumerable} = Object.getOwnPropertyDescriptor(source, key);
      Object.defineProperty(target, key, {enumerable, value:admitValue(source[key], seen, pending)});
    }
    Object.freeze(target);
  }

  function snapshotValue(value, seen) {
    const pending = [];
    const result = admitValue(value, seen, pending);
    while (pending.length) copyProperties(pending.pop(), seen, pending);
    return result;
  }

  function freezeEntry(record, tags) {
    let seen;
    for (const key of Reflect.ownKeys(record)) {
      const value = record[key];
      if (value === tags || value === null || typeof value !== 'object') continue;
      seen ??= new WeakMap([[tags, tags]]);
      record[key] = snapshotValue(value, seen);
    }
    return Object.freeze(record);
  }

  function sparseIndices(items, start) {
    const indices = [];
    let ordered = true;
    for (const key of Object.getOwnPropertyNames(items)) {
      const index = Number(key);
      if (Number.isInteger(index) && index >= start && index < items.length && String(index) === key) {
        if (indices.length && indices[indices.length-1] > index) ordered = false;
        indices.push(index);
      }
    }
    return ordered ? indices : indices.sort((a,b) => a-b);
  }

  function sparseTail(items, start, snapshot) {
    for (const index of sparseIndices(items,start)) {
      if (!Object.hasOwn(items,index)) continue;
      const item = items[index];
      if (item !== undefined) snapshot.push(item);
    }
  }

  function snapshotEntries(items) {
    const snapshot = items.length <= 1_048_576 ? new Array(items.length) : [];
    let gaps = 0, size = 0;
    for (let index=0;index<items.length;index++) {
      if (!Object.hasOwn(items,index)) {
        if (++gaps < 2048) continue;
        snapshot.length = size;
        sparseTail(items,index+1,snapshot);
        return snapshot;
      }
      gaps = 0;
      const item = items[index];
      if (item !== undefined) snapshot[size++] = item;
    }
    snapshot.length = size;
    return snapshot;
  }

  function validateMetadata(metadata) {
    if (metadata === null || typeof metadata !== 'object' || !isRecordPrototype(Object.getPrototypeOf(metadata))) {
      throw new TypeError('Search preparation must return a plain record');
    }
  }

  function prepareRow(item, origin, prepare) {
    const {url, title, description, tags:rawTags} = item ?? {};
    validateRow(url, title, description);
    const tags = prepareTags(rawTags);
    const destination = new URL(url, origin);
    if (destination.protocol !== 'http:' && destination.protocol !== 'https:') throw new Error('Invalid search URL');
    const metadata = prepare(item, destination);
    validateMetadata(metadata);
    return freezeEntry({...metadata, url, title, description, tags,
      haystack:[title, description, ...tags].join(' ').toLowerCase()}, tags);
  }

  function allocateIndex(data) {
    if (!Array.isArray(data)) throw new Error('Invalid search index');
    return snapshotEntries(data);
  }

  function prepareIndex(data, origin, prepare) {
    const prepared = allocateIndex(data);
    prepareBatch(prepared, 0, prepared.length, origin, prepare);
    return Object.freeze(prepared);
  }

  function prepareBatch(prepared, start, end, origin, prepare) {
    for (let index=start;index<end;index++) {
      prepared[index]=prepareRow(prepared[index],origin,prepare);
    }
  }

  function normalizeSlug(name) {
    return String(name).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  }

  function yieldTask(signal) {
    return new Promise((resolve,reject) => {
      const channel = new MessageChannel();
      function finish(error) {
        channel.port1.onmessage = null;
        channel.port1.close(); channel.port2.close();
        signal.removeEventListener('abort', abort);
        error ? reject(error) : resolve();
      }
      const abort = () => finish();
      channel.port1.onmessage = () => finish();
      signal.addEventListener('abort', abort, {once:true});
      try {
        if (signal.aborted) finish();
        else channel.port2.postMessage(null);
      } catch (error) { finish(error); }
    });
  }

  function create({origin, load, prepare, select, match, renderer, batchSize=200, schedule=yieldTask}) {
    if (!Number.isSafeInteger(batchSize) || batchSize < 1) throw new RangeError('Invalid search batch size');
    const lifetime = new AbortController();
    let entries, request, revision=0, closed=false;
    const active = current => !closed && current === revision;

    let queryWait;
    function supersede() {
      const current = ++revision;
      const previous = queryWait;
      queryWait = undefined;
      previous?.abort();
      return current;
    }

    async function interruptible(operation) {
      const controller = new AbortController();
      queryWait = controller;
      const {signal} = controller;
      let cancel;
      const cancelled = new Promise(resolve => {cancel = resolve;});
      signal.addEventListener('abort', cancel, {once:true});
      try {
        return await Promise.race([operation(signal), cancelled]);
      } finally {
        signal.removeEventListener('abort', cancel);
        if (queryWait === controller) queryWait = undefined;
      }
    }

    function reset() {
      if (closed) return;
      if (active(supersede())) renderer.clear();
    }

    function dispose() {
      if (closed) return;
      closed=true;supersede();
      lifetime.abort();
      entries=undefined;request=null;renderer=null;
      load=null;prepare=null;select=null;match=null;schedule=null;
    }

    function requireOpen() {
      if (closed) throw new Error('Search disposed');
    }

    function prepareActive(item, url) {
      requireOpen();
      return prepare(item, url);
    }

    async function prepareLoaded(data) {
      const prepared = allocateIndex(data);
      const size=200;
      for (let offset=0;offset<prepared.length;offset+=size) {
        if (offset && !closed) await schedule(lifetime.signal);
        requireOpen();
        prepareBatch(prepared,offset,Math.min(offset+size,prepared.length),origin,prepareActive);
      }
      return Object.freeze(prepared);
    }

    async function selectedIndex(data) {
      requireOpen();
      const prepared=await prepareLoaded(data);
      requireOpen();
      const selected=await select(prepared);
      requireOpen();
      if (!Array.isArray(selected)) throw new TypeError('Search selection must return an array');
      return selected === prepared ? prepared : Object.freeze(snapshotEntries(selected));
    }

    function startLoad() {
      try {return Promise.resolve(load(lifetime.signal));}
      catch (error) {return Promise.reject(error);}
    }

    function loadEntries() {
      if (entries !== undefined) return Promise.resolve(entries);
      if (request) return request;
      let begin;
      const loaded=new Promise(resolve => {begin=()=>resolve(startLoad());});
      const pending=loaded.then(selectedIndex).then(items => {
        if (!closed) entries=items;
        return items;
      }).catch(error => { request=null;throw error; });
      request=pending;
      begin();
      return pending;
    }

    function stableMatches(matches) {
      if (!Object.isFrozen(matches)) return false;
      for (let index=0;index<matches.length;index++) {
        if (Object.getOwnPropertyDescriptor(matches,index)?.value === undefined) return false;
      }
      return true;
    }

    async function matching(items, query, signal) {
      const result = match(items, query, signal);
      const matches = Array.isArray(result) ? result : await result;
      if (signal.aborted) return;
      if (!Array.isArray(matches)) throw new TypeError('Search matching must return an array');
      return matches === items || stableMatches(matches) ? matches : snapshotEntries(matches);
    }

    function appendBatch(container, items, offset, current) {
      const end = Math.min(offset+batchSize,items.length);
      for (let index=offset;index<end;index++) {
        const item = items[index];
        if (!active(current)) return false;
        renderer.append(container, item);
      }
      return true;
    }

    async function renderMatches(matches, current) {
      if (!active(current)) return null;
      const container = renderer.create();
      for (let offset=0;offset<matches.length;offset+=batchSize) {
        if (!active(current)) return null;
        if (offset) await interruptible(schedule);
        if (!active(current)) return null;
        if (!appendBatch(container,matches,offset,current)) return null;
      }
      return container;
    }

    function beginRendering(current) {
      if (!active(current)) return false;
      renderer.loading();
      return active(current);
    }

    async function search(query) {
      if (closed) return;
      if (typeof query !== 'string') throw new TypeError('Search query must be text');
      if (!query) {reset();return;}
      const current=supersede();
      try {
        if (!beginRendering(current)) return;
        const items=await loadEntries();
        if (!active(current)) return;
        const matches=await interruptible(signal => matching(items,query,signal));
        const container=await renderMatches(matches,current);
        if (active(current)) renderer.publish(container,matches.length);
      } catch (error) {
        if (active(current)) renderer.failed(error);
      }
    }
    return {search,reset,dispose};
  }
  return {create,prepareIndex,normalizeSlug};
})();
