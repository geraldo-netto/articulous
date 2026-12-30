"""Explicitly invoked OpenAI-compatible provider; never starts a model server."""
from dataclasses import dataclass
import json
import urllib.error
from urllib.parse import urlsplit
import urllib.request


def _open_response(request, timeout):
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        error.close()
        raise


@dataclass(frozen=True)
class HttpProvider:
    endpoint: str
    model: str
    temperature: float = 0.2
    timeout: int = 900

    def _url(self, suffix=''):
        parts = urlsplit(self.endpoint)
        return parts._replace(path=parts.path.rstrip('/') + suffix, fragment='').geturl()

    @property
    def identity(self):
        return ('openai-compatible', self._url(), self.model, self.temperature)

    def post(self, system, user):
        payload = json.dumps({'model': self.model, 'messages': [
            {'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
            'temperature': self.temperature, 'stream': False}).encode()
        request = urllib.request.Request(self._url('/v1/chat/completions'),
                                        data=payload, headers={'Content-Type': 'application/json'})
        try:
            with _open_response(request, self.timeout) as response:
                body = json.load(response)
            content = body['choices'][0]['message']['content']
            if not isinstance(content, str):
                raise TypeError('Message content must be text')
        except (ValueError, TypeError, KeyError, IndexError, RecursionError) as error:
            raise urllib.error.URLError('Invalid translation response') from error
        return content.strip()
