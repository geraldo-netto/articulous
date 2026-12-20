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
// @ts-expect-error The entries expose only declared metadata and base fields.
prepared[0].invented;

const custom = client.prepareIndex([], origin, () => ({ when: new Date(), action: () => 'ok' }));
const year: number = custom[0].when.getFullYear();
const result: string = custom[0].action();
