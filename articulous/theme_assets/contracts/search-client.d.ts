/** Optional shared search: immutable records, caller-owned matching and rendering. */
export interface SearchRecord {
  readonly url: string;
  readonly title: string;
  readonly description: string;
  readonly tags: readonly string[];
  readonly haystack: string;
}
/**
 * Plain record returned by `prepare`; only its own enumerable properties reach the entry.
 * Class instances, arrays and interface-typed values are rejected: describe the shape with a type alias.
 */
export type SearchMetadata = Readonly<Record<string, unknown>>;
type Callable = (...args: never[]) => unknown;
type SnapshotFields<Value> = { readonly [Key in keyof Value]: Snapshot<Value[Key]> };
/** Data-only interfaces are readonly. Use type aliases for plain records with methods. */
type Snapshot<Value> = Value extends SearchMetadata | readonly unknown[]
  ? SnapshotFields<Value>
  : Value extends Callable ? Value
  : Value extends object
    ? Extract<Value[keyof Value], Callable> extends never ? SnapshotFields<Value> : Value
    : Value;
export type PreparedSearchEntry<Metadata extends SearchMetadata> =
  SearchRecord & Snapshot<Omit<Metadata, keyof SearchRecord>>;

export interface SearchRenderer<Entry, Container> {
  clear(): void;
  loading(): void;
  failed(error: unknown): void;
  create(): Container;
  append: (container: Container, entry: Entry) => void;
  publish(container: Container, count: number): void;
}
type SearchResults<Metadata extends SearchMetadata> =
  readonly (PreparedSearchEntry<NoInfer<Metadata>> | undefined)[];
export interface SearchOptions<Metadata extends SearchMetadata, Container> {
  origin: string;
  load(signal: AbortSignal): Promise<unknown>;
  prepare(raw: SearchIndexRow, url: URL): Metadata;
  select: (entries: readonly PreparedSearchEntry<NoInfer<Metadata>>[]) =>
    SearchResults<Metadata> | PromiseLike<SearchResults<Metadata>>;
  /** The result is copied before rendering unless it has frozen, dense, defined data properties, so a mutable array may be reused. */
  match: (entries: readonly PreparedSearchEntry<NoInfer<Metadata>>[], query: string, signal: AbortSignal) =>
    SearchResults<Metadata> | PromiseLike<SearchResults<Metadata>>;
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
  create<Metadata extends SearchMetadata, Container>(options: SearchOptions<Metadata, Container>): SearchController;
  prepareIndex<Metadata extends SearchMetadata>(
    data: unknown,
    origin: string,
    prepare: (row: SearchIndexRow, url: URL) => Metadata,
  ): readonly PreparedSearchEntry<Metadata>[];
  normalizeSlug(name: string): string;
}
