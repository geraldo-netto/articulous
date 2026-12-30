import type { SearchClientAPI, SearchRecord } from '../../articulous/theme_assets/contracts/search-client';

declare const client: SearchClientAPI;
const origin = 'https://example.test';
const renderer = {
  clear() {},
  loading() {},
  failed() {},
  create() { return [] as string[]; },
  append(container: string[], entry: SearchRecord) { container.push(entry.url); },
  publish() {},
};

client.create({
  origin,
  async load() { return []; },
  prepare(row, destination) {
    return { route: { segments: [row.title, destination.pathname] }, title: 99 };
  },
  select(items) {
    const title: string = items[0].title;
    const segment: string = items[0].route.segments[0];
    // @ts-expect-error Prepared metadata properties are readonly.
    items[0].route = { segments: [] };
    // @ts-expect-error The nested array property is frozen.
    items[0].route.segments = [];
    // @ts-expect-error Arrays inside metadata are readonly.
    items[0].route.segments.push(segment);
    return items.filter(entry => entry.title === title && entry.route.segments.includes(segment));
  },
  match: (items, query) => items.filter(entry => entry.route.segments.includes(query)),
  renderer: {
    ...renderer,
    append: (container, entry) => { container.push(entry.route.segments[0]); },
  },
});

client.create({
  origin,
  async load() { return []; },
  prepare: () => ({ present: true }),
  select: items => items,
  // @ts-expect-error Matching cannot require metadata absent from preparation.
  match: (items: readonly (SearchRecord & { invented: number })[]) => items,
  renderer,
});

const prepared = client.prepareIndex([], origin, () => ({ annotation: { count: 1 }, tags: false }));
const count: number = prepared[0].annotation.count;
const tags: readonly string[] = prepared[0].tags;
// @ts-expect-error Top-level metadata properties are readonly.
prepared[0].annotation = { count: count + tags.length };
// @ts-expect-error Nested plain records are frozen.
prepared[0].annotation.count++;
// @ts-expect-error The entries expose only declared metadata and base fields.
prepared[0].invented;

const custom = client.prepareIndex([], origin, (_row, destination) => ({ when: new Date(), destination, action: () => 'ok' }));
const year: number = custom[0].when.getFullYear();
custom[0].when.setFullYear(year);
custom[0].destination.pathname = '/other/';
const result: string = custom[0].action();

client.create({
  origin,
  async load() { return []; },
  prepare: row => ({ route: { segments: [row.title] } }),
  select: async items => items.filter(entry => entry.route.segments.length > 0),
  match: (items, query) => items.filter(entry => entry.route.segments.includes(query)),
  renderer: {
    ...renderer,
    append: (container, entry) => { container.push(entry.route.segments[0]); },
  },
});

client.create({
  origin,
  async load() { return []; },
  prepare: () => ({ present: true }),
  // @ts-expect-error Promised selections must resolve to prepared entries.
  select: async () => [{ present: true }],
  match: items => items,
  renderer,
});

client.create({
  origin,
  async load() { return []; },
  prepare: () => ({ present: true }),
  // @ts-expect-error Promised selections must resolve to an array.
  select: async items => items[0],
  match: items => items,
  renderer,
});

class ClassMetadata {
  route = '/item/';
  get label() { return this.route; }
  describe() { return this.route; }
}
// @ts-expect-error Class metadata would lose its prototype members.
client.prepareIndex([], origin, () => new ClassMetadata());
// @ts-expect-error Array metadata would lose its array members.
client.prepareIndex([], origin, () => ['item']);
// @ts-expect-error Preparation is synchronous.
client.prepareIndex([], origin, async () => ({ present: true }));
// @ts-expect-error Preparation must return a record.
client.prepareIndex([], origin, () => 'item');
client.create({
  origin,
  async load() { return []; },
  // @ts-expect-error The controller applies the same record boundary.
  prepare: () => new ClassMetadata(),
  select: items => items,
  match: items => items,
  renderer,
});

type RouteMetadata = { route: string; nested?: ClassMetadata };
const plain = client.prepareIndex([], origin, (): RouteMetadata => ({ route: '/item/' }));
const route: string = plain[0].route;
const label: string | undefined = plain[0].nested?.label;
if (plain[0].nested) plain[0].nested.route = '/other/';
client.prepareIndex([], origin, () => ({}));

const sparse = {
  origin,
  async load() { return []; },
  prepare: () => ({}),
  renderer,
};
client.create({
  ...sparse,
  select: items => [items[0], undefined],
  match: items => [undefined, items[0]],
});
client.create({
  ...sparse,
  select: async items => [undefined, items[0]],
  match: async (items, query, signal) => {
    signal.throwIfAborted();
    return items.filter(item => item.title.includes(query));
  },
});
client.create({
  ...sparse,
  // @ts-expect-error Null selection rows are not gaps.
  select: async () => [null],
  // @ts-expect-error Null matches are not gaps.
  match: () => [null],
});

interface NestedData { route: { segments: string[] }; label: string }
const details: NestedData = { route: { segments: [] }, label: 'title' };
const nested = client.prepareIndex([], origin, () => ({ details, instance: new ClassMetadata() }));
// @ts-expect-error Data-only interfaces are frozen like plain record aliases.
nested[0].details.label = 'replacement';
// @ts-expect-error Nested arrays are frozen too.
nested[0].details.route.segments.push('replacement');
nested[0].instance.route = '/caller-owned/';
