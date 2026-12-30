"""Schema-independent translation discovery, provenance selection and job execution."""
import os

from .languages import validate_languages
from .source_files import require_edit_flag
from .source_transactions import fingerprint


def _xml_names(directory):
    try:
        entries = os.scandir(directory)
    except FileNotFoundError:
        return []
    with entries:
        return sorted(entry.name for entry in entries if entry.name.endswith('.xml') and entry.is_file())


def collect_variants(content, languages):
    validate_languages(languages)
    catalog = {}
    for language in languages:
        directory = content / language
        for name in _xml_names(directory):
            catalog.setdefault(name, {})[language] = directory / name
    return catalog


def original_resolver(root, read_origin):
    """Build a resolver for one stable discovery pass over a content tree."""
    root = root.resolve()
    terminals = {}

    def resolve(path):
        chain = []
        result = _trace_original(path, root, read_origin, terminals, chain)
        for visited in chain:
            terminals[visited] = result
        return result

    return resolve


def _trace_original(path, root, read_origin, terminals, chain):
    seen = set()
    while path not in terminals:
        chain.append(path)
        if not path.is_file():
            return None
        resolved = path.resolve()
        if resolved in seen:
            return None
        if not resolved.is_relative_to(root):
            raise ValueError(f'Translation original escapes content directory: {path}')
        seen.add(resolved)
        origin = read_origin(path)
        if origin is None:
            return None
        language, source = origin
        if source is None:
            return language, path
        path = source
    return terminals[path]


def select_original(variants, default_language, resolve):
    originals = {}
    for path in variants.values():
        original = resolve(path)
        if original is not None:
            language, source = original
            resolved = source.resolve()
            _, previous = originals.setdefault(language, (source, resolved))
            if previous != resolved:
                raise ValueError(f'Conflicting translation originals for language: {language}')
    if not originals:
        raise ValueError('Translation original unavailable (missing or cyclic provenance)')
    language = default_language if default_language in originals else min(originals)
    return language, originals[language][0]


def pending_jobs(jobs, generated, current, *, force=False):
    require_edit_flag(force, "force")
    pending = []
    for job in jobs:
        if job.target.exists():
            if not generated(job.target):
                continue
            if not force and current(job):
                continue
        pending.append(job)
    return pending


def file_budget(jobs, limit):
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError('Translation file limit must be a non-negative integer')
    if not limit:
        return list(jobs)
    return [job for _, job in zip(range(limit), jobs)]


def _destinations(jobs):
    destinations = [job.target.resolve() for job in jobs]
    targets = set(destinations)
    if len(targets) != len(destinations):
        raise ValueError('Duplicate translation target')
    for job, destination in zip(jobs, destinations, strict=True):
        source = job.source.resolve()
        if source != destination and source in targets:
            raise ValueError(f'Translation source is another job target: {job.source}')
    return destinations


def run_jobs(jobs, execute):
    jobs = tuple(jobs)
    destinations = _destinations(jobs)
    snapshots = [fingerprint(job.target) for job in jobs]
    for job, destination, snapshot in zip(jobs, destinations, snapshots, strict=True):
        if job.target.resolve() != destination or fingerprint(job.target) != snapshot:
            raise ValueError(f'Translation target changed: {job.target}')
        execute(job)
