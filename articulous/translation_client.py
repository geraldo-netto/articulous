"""Sequential translation retries/cache with caller-owned prompt and cleanup sponsors."""
import hashlib
import http.client
import json
import time
import urllib.error
from .markup import placeholder_signature, validated_fragment
from .translation_contracts import TranslationCache, TranslationProvider
from .xml_fields import xml_text_valid


def scalar_error(value):
    if not isinstance(value, str):
        return 'non-text translation'
    if not xml_text_valid(value):
        return 'invalid XML characters'
    if not value.strip():
        return 'empty translation'
    return None


class Translator:
    def __init__(self, provider: TranslationProvider, cache: TranslationCache, prompt, normalize, log, *, retries=2):
        if type(retries) is not int or retries < 0:
            raise ValueError('Translation retries must be a non-negative integer')
        self.provider = provider
        self.cache = cache
        self.prompt = prompt
        self.normalize = normalize
        self.log = log
        self.retries = retries
        self.calls = 0
        self.cache_hits = 0

    @property
    def model(self):
        return self.provider.model

    def _key(self, text, source, target, keep_placeholders=True, *, system=None):
        if system is None:
            system = self.prompt(source, target, keep_placeholders)
        value = [3, self.provider.identity, self.model, system, source, target, text, keep_placeholders]
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

    def _rejection(self, value, wanted, markup, accept, accept_fragment):
        invalid = scalar_error(value)
        if invalid:
            return invalid
        if markup:
            if placeholder_signature(value) != wanted:
                return 'placeholder mismatch'
            return self._markup_rejection(value, accept, accept_fragment)
        if accept is not None and not accept(value):
            return 'translation rejected by policy'
        return None

    def _markup_rejection(self, value, accept, accept_fragment):
        fragment = validated_fragment(value)
        if fragment is None:
            return 'invalid translation markup'
        if accept is not None and not accept(value):
            return 'translation rejected by policy'
        if accept_fragment is not None and not accept_fragment(fragment):
            return 'markup rejected by policy'
        return None

    def _evaluate(self, candidate, wanted, markup, accept, accept_fragment):
        value = self.normalize(candidate) if isinstance(candidate, str) else candidate
        return value, self._rejection(value, wanted, markup, accept, accept_fragment)

    def _cache_hit(self, key, wanted, markup, accept, accept_fragment):
        candidate = self.cache.get(key)
        if candidate is None:
            return None
        value, reason = self._evaluate(candidate, wanted, markup, accept, accept_fragment)
        if reason is None:
            self.cache_hits += 1
            return value
        self.cache.delete(key)
        return None

    def _report_failure(self, reason, attempt, *, backoff=False):
        retry = attempt < self.retries
        suffix = f'; retry {attempt + 1}' if retry else ''
        self.log(f'    ! {reason}{suffix}')
        if retry and backoff:
            time.sleep(2)

    def _attempt(self, system, text, wanted, markup, attempt, accept, accept_fragment):
        try:
            self.calls += 1
            candidate = self.provider.post(system, text)
        except (urllib.error.URLError, KeyError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
            self._report_failure(f'endpoint error ({error})', attempt, backoff=True)
            return None
        value, reason = self._evaluate(candidate, wanted, markup, accept, accept_fragment)
        if reason is None:
            return candidate, value
        self._report_failure(reason, attempt)
        return None

    def translate(self, text, source, target, keep_placeholders=True, *, accept=None, accept_fragment=None):
        if not text.strip():
            return text
        system = self.prompt(source, target, keep_placeholders)
        key = self._key(text, source, target, keep_placeholders, system=system)
        wanted = placeholder_signature(text) if keep_placeholders else None
        hit = self._cache_hit(key, wanted, keep_placeholders, accept, accept_fragment)
        if hit is not None:
            return hit
        for attempt in range(self.retries + 1):
            result = self._attempt(system, text, wanted, keep_placeholders, attempt, accept, accept_fragment)
            if result is not None:
                candidate, value = result
                self.cache.put(key, candidate)
                return value
        return None
