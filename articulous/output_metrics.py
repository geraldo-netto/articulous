"""Local output byte accounting; gzip values are estimates, not HTTP evidence."""
import zlib
from heapq import nlargest
from collections import Counter
from pathlib import Path
from statistics import median
from typing import TypedDict

import lxml.etree as etree
from lxml import html

from .filesystem import regular_size
from .tree_entries import tree_entries
from .html_documents import HTMLParsers, parse_html


class OutputMetrics(TypedDict):
    extensions: Counter[str]
    sections: Counter[str]
    regions: Counter[str]
    region_pages: Counter[str]
    recipes: Counter[str]
    sizes: list[int]
    raw: int
    gzip: int
    class_bytes: int


def megabytes(value: int) -> str:
    return f'{value/1048576:.1f} MiB'


def _class_metrics(document, metrics: OutputMetrics):
    for element in document.iter():
        value = element.get('class')
        if value:
            size = len(value.encode('utf-8'))
            metrics['class_bytes'] += size
            if size >= 40:
                metrics['recipes'][value] += 1


def _html_document(raw, parsers=None):
    try:
        return parse_html(raw, parsers)
    except etree.ParserError:
        return None


class _ByteCount:
    size = 0

    def write(self, data):
        self.size += len(data)


def _region_bytes(elements):
    counter = _ByteCount()
    for element in elements:
        # Tree serialization adds the doctype and siblings for a document root.
        if element.getparent() is None:
            counter.write(html.tostring(element, encoding='utf-8', with_tail=False))
        else:
            etree.ElementTree(element).write(counter, encoding='utf-8', method='html', with_tail=False)
    return counter.size


def _gzip_size(raw):
    compressor = zlib.compressobj(6, wbits=31)
    with memoryview(raw) as data:
        size = sum(len(compressor.compress(data[i:i + 65536])) for i in range(0, len(data), 65536))
    return size + len(compressor.flush())


def _output_entries(output):
    try:
        output.stat()
    except FileNotFoundError:
        return
    yield from tree_entries(output, ordered=True)


def scan(output: Path, *, regions=()) -> OutputMetrics:
    """Accumulate counters in one pass, retaining no page bytes or DOMs."""
    metrics: OutputMetrics = {
        'extensions': Counter(), 'sections': Counter(), 'regions': Counter(),
        'region_pages': Counter(), 'recipes': Counter(), 'sizes': [],
        'raw': 0, 'gzip': 0, 'class_bytes': 0,
    }
    regions = _compile_regions(regions)
    parsers = HTMLParsers()
    for path in _output_entries(output):
        size = regular_size(path)
        if size is None:
            continue
        metrics['extensions'][path.suffix or 'none'] += size
        metrics['sections'][path.relative_to(output).parts[0]] += size
        if path.suffix != '.html':
            continue
        _count_page(path, regions, metrics, parsers)
    return metrics


def _compile_regions(regions):
    compiled = {}
    result = []
    for label, selector in regions:
        if selector not in compiled:
            try:
                compiled[selector] = etree.XPath(selector)
            except etree.XPathSyntaxError as error:
                raise etree.XPathEvalError(f'Invalid XPath for {label!r} ({selector!r}): {error}') from error
        result.append((label, compiled[selector]))
    return result


def _selector_size(document, selector, label):
    matches = selector(document)
    if not isinstance(matches, list) or not all(isinstance(getattr(node, 'tag', None), str) for node in matches):
        raise ValueError(f'Region {label!r} ({selector.path!r}) must select HTML elements')
    return _region_bytes(matches) if matches else None


def _region_sizes(document, regions):
    sizes = Counter()
    measured = {}
    for label, selector in regions:
        if selector not in measured:
            measured[selector] = _selector_size(document, selector, label)
        if measured[selector] is not None:
            sizes[label] += measured[selector]
    return sizes.items()


def _count_page(path, regions, metrics: OutputMetrics, parsers):
    raw = path.read_bytes()
    metrics['sizes'].append(len(raw))
    metrics['raw'] += len(raw)
    metrics['gzip'] += _gzip_size(raw)
    if not raw.strip():
        return
    document = _html_document(raw, parsers)
    if document is None:
        return
    for label, size in _region_sizes(document, regions):
        metrics['regions'][label] += size
        metrics['region_pages'][label] += 1
    _class_metrics(document, metrics)


def _rank_bucket(sizes, prefix, shift, rank):
    counts = [0] * 1024
    for size in sizes:
        if size >> (shift + 10) == prefix:
            counts[(size >> shift) & 1023] += 1
    bucket = 0
    while rank >= counts[bucket]:
        rank -= counts[bucket]
        bucket += 1
    return (prefix << 10) + bucket, rank, counts[bucket]


def _page_median(sizes, largest):
    if len(sizes) < 8192 or min(sizes) < 0:
        return median(sizes)
    rank = (len(sizes) - 1) // 2
    shift = max(0, largest.bit_length() - 1) // 10 * 10
    lower, rank, count = _rank_bucket(sizes, 0, shift, rank)
    while shift:
        shift -= 10
        lower, rank, count = _rank_bucket(sizes, lower, shift, rank)
    if len(sizes) % 2:
        return lower
    upper = lower if rank + 1 < count else min(size for size in sizes if size > lower)
    return (lower + upper) / 2


def overall(metrics: OutputMetrics) -> None:
    by_extension, by_section = metrics['extensions'], metrics['sections']
    print(f'output total {megabytes(sum(by_extension.values()))}')
    print('  by type:    ' + ', '.join(f'{e}={megabytes(s)}' for e, s in by_extension.most_common(5)))
    print('  by section: ' + ', '.join(f'{d}={megabytes(s)}' for d, s in by_section.most_common(6)))
    raw, estimated_gzip = metrics['raw'], metrics['gzip']
    sizes = metrics['sizes']
    print(f'\n{len(sizes)} pages: {megabytes(raw)} raw, {megabytes(estimated_gzip)} estimated gzip '
          f'({estimated_gzip/raw if raw else 0:.0%} of raw)')
    if sizes:
        largest = max(sizes)
        print(f'  median {_page_median(sizes, largest)/1024:.0f} KiB, largest {largest/1024:.0f} KiB')


def repeated_markup(metrics: OutputMetrics) -> None:
    """What each repeated region costs across the whole site."""
    print('\nreserialized UTF-8 blocks, summed over every page that carries one:')
    for label, size in metrics['regions'].most_common():
        print(f'  {label:22} {megabytes(size):>9}  on {metrics["region_pages"][label]} pages')


def class_weight(metrics: OutputMetrics) -> None:
    """Class attributes are the usual hidden cost: the same recipe, everywhere."""
    total, spent, repeats = metrics['raw'], metrics['class_bytes'], metrics['recipes']
    print(f'\nUTF-8 bytes of decoded class values: {megabytes(spent)} against {megabytes(total)} raw HTML ({spent/total if total else 0:.0%})')
    if repeats:
        print('  recipes ranked by total UTF-8 bytes:')
        def recipe_weight(item):
            return len(item[0].encode('utf-8')) * item[1]
        for value, count in nlargest(5, repeats.items(), key=recipe_weight):
            size = len(value.encode('utf-8'))
            print(f'    {size:4}b x {count:6} = {megabytes(size*count):>8}  {value[:52]}...')


def one_page(path: Path, *, regions=()) -> None:
    regions = _compile_regions(regions)
    raw = path.read_bytes()
    if not raw.strip():
        print(f'{path}: empty HTML file')
        return
    document = _html_document(raw)
    print(f'{path}: {len(raw)/1024:.0f} KiB raw, {_gzip_size(raw)/1024:.0f} KiB estimated gzip')
    if document is None:
        return
    for label, size in _region_sizes(document, regions):
        if size:
            print(f'   {label:22} {size/1024:7.1f} KiB  {size/len(raw):5.0%} (UTF-8 reserialization / raw file bytes)')


