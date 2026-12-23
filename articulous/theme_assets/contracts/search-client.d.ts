/** Optional shared search: immutable records, caller-owned matching and rendering. */
export interface SearchRecord {
  readonly url: string;
  readonly title: string;
  readonly description: string;
  readonly tags: readonly string[];
  readonly haystack: string;
}
export type PreparedSearchEntry<Metadata extends object> =
  SearchRecord & Readonly<Omit<Metadata, keyof SearchRecord>>;

export interface SearchRenderer<Entry, Container> {
  clear(): void;
  loading(): void;
  failed(error: unknown): void;
  create(): Container;
  append: (container: Container, entry: Entry) => void;
  publish(container: Container, count: number): void;
}
export interface SearchOptions<Metadata extends object, Container> {
  origin: string;
  load(signal: AbortSignal): Promise<unknown>;
  prepare(raw: SearchIndexRow, url: URL): Metadata;
  select: (entries: readonly PreparedSearchEntry<NoInfer<Metadata>>[]) =>
    readonly PreparedSearchEntry<NoInfer<Metadata>>[] |
    PromiseLike<readonly PreparedSearchEntry<NoInfer<Metadata>>[]>;
  /** The result is copied before rendering unless it is frozen, so a mutable array may be reused. */
  match: (entries: readonly PreparedSearchEntry<NoInfer<Metadata>>[], query: string) =>
    readonly PreparedSearchEntry<NoInfer<Metadata>>[];
  renderer: SearchRenderer<PreparedSearchEntry<NoInfer<Metadata>>, Container>;
  batchSize?: number;
  /** Yield between index preparation batches and between rendering batches. */
  schedule?(signal: AbortSignal): Promise<void>;
}
export interface SearchController {
  search(query: string): Promise<void>;
  reset(): void;
  dispose(): void;
}
export interface SearchIndexRow {
  readonly url: string;
  readonly title: string;
  readonly description: string;
  readonly tags?: readonly string[] | null;
  readonly [key: string]: unknown;
}
export interface SearchClientAPI {
  create<Metadata extends object, Container>(options: SearchOptions<Metadata, Container>): SearchController;
  prepareIndex<Metadata extends object>(
    data: unknown,
    origin: string,
    prepare: (row: SearchIndexRow, url: URL) => Metadata,
  ): readonly PreparedSearchEntry<Metadata>[];
  normalizeSlug(name: string): string;
}
