"""TAG-007: literal taxonomy requirements, independent of XML and Articulous."""
from dataclasses import dataclass
import re
from collections.abc import Iterable, Mapping, Sequence


def text_field(value: object, allow_blank: bool = False) -> None:
    if not isinstance(value, str) or (not allow_blank and not value.strip()):
        raise ValueError('TAG-007: expected a string tag/identity or textual summary field')


@dataclass(frozen=True)
class TagSummary:
    key: str
    source: str
    title: str
    description: str
    tags: tuple[str, ...]

    def __post_init__(self) -> None:
        for value in (self.key, self.source):
            text_field(value)
        for value in (self.title, self.description):
            text_field(value, allow_blank=True)
        if not isinstance(self.tags, tuple):
            raise ValueError('TAG-007: tags must be an immutable tuple of names')
        for value in self.tags:
            text_field(value)


def tag_pattern(name: str) -> re.Pattern:
    text_field(name)
    name = name.strip()
    parts = re.split(r'[\s-]+', name)
    if not any(parts):
        return re.compile(r'(?<![\w-])' + re.escape(name) + r'(?![\w-])')
    phrase = r'[\s-]+'.join(map(re.escape, parts))
    return re.compile(r'(?<!\w)' + phrase + r'(?!\w)', re.IGNORECASE)


_WORD = re.compile(r'\w+')
# Python's IGNORECASE includes both Turkish I variants for the ASCII letter i.
_ASCII_I = str.maketrans({'İ': 'i', 'ı': 'i'})


def _assigned_tags(group):
    return {tag for summary in group for tag in summary.tags}


class _PatternIndex:
    def __init__(self, vocabulary):
        self.size = len(vocabulary)
        self.by_word = {}
        self.fallback = []
        for name in vocabulary:
            anchor = _WORD.search(name) if name.isascii() else None
            patterns = self.by_word.setdefault(anchor[0].lower(), []) if anchor else self.fallback
            patterns.append((name, tag_pattern(name)))

    def candidates(self, text):
        yield from self.fallback
        if not self.by_word:
            return
        seen = set()
        for word in _WORD.finditer(text):
            token = word[0]
            key = token.lower() if token.isascii() else token.translate(_ASCII_I).casefold()
            if key in self.by_word and key not in seen:
                seen.add(key)
                yield from self.by_word[key]

    def required(self, group):
        required = _assigned_tags(group)
        if len(required) == self.size:
            return required
        for row in group:
            for text in (row.title, row.description):
                if text:
                    required.update(name for name, pattern in self.candidates(text)
                                    if name not in required and pattern.search(text))
        return required


def required_tags(group: Sequence[TagSummary], patterns: Mapping[str, re.Pattern]) -> set[str]:
    required = _assigned_tags(group)
    for name, pattern in patterns.items():
        if any(pattern.search(row.title) or pattern.search(row.description) for row in group):
            required.add(name)
    return required


def summary_groups(summaries: object) -> dict[str, list[TagSummary]]:
    if isinstance(summaries, (str, bytes, Mapping)) or not isinstance(summaries, Iterable):
        raise ValueError('TAG-007: expected a collection of TagSummary records')
    groups: dict[str, list[TagSummary]] = {}
    sources = set()
    for summary in summaries:
        if not isinstance(summary, TagSummary):
            raise ValueError('TAG-007: expected TagSummary records')
        if summary.source in sources:
            raise ValueError('TAG-007: duplicate summary source')
        sources.add(summary.source)
        groups.setdefault(summary.key, []).append(summary)
    return groups


def missing_tags(summaries: object) -> dict[str, tuple[str, ...]]:
    groups = summary_groups(summaries)
    vocabulary = {name for group in groups.values() for row in group for name in row.tags}
    index = _PatternIndex(vocabulary)
    missing = {}
    for group in groups.values():
        required = index.required(group)
        for summary in group:
            names = tuple(sorted(required - set(summary.tags)))
            if names:
                missing[summary.source] = names
    return missing
