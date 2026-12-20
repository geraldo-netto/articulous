"""Optional loopback preview with owned sockets and configurable publication policy."""
import argparse
import functools
import http.server
import io
import os
from pathlib import Path
import socket
import threading
from urllib.parse import unquote, urlsplit
import webbrowser


class PreviewServer(http.server.ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True

    def __init__(self, address, handler):
        self._clients = set()
        self._client_lock = threading.Lock()
        self._closing = False
        super().__init__(address, handler)

    def get_request(self):
        client, address = super().get_request()
        with self._client_lock:
            if self._closing:
                client.close()
                raise OSError('Preview is closing')
            self._clients.add(client)
        return client, address

    def close_request(self, request):
        with self._client_lock:
            self._clients.discard(request)
            super().close_request(request)

    def server_close(self):
        with self._client_lock:
            self._closing = True
            for client in self._clients:
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        super().server_close()


def _protected_parts(parts, internal):
    return any(part.startswith('.') or part in internal for part in parts)


def _visible_target(root, target, internal):
    try:
        if _protected_parts(target.relative_to(root).parts, internal):
            return None
        resolved = target.resolve().relative_to(root.resolve())
        if _protected_parts(resolved.parts, internal):
            return None
        return target
    except (ValueError, RuntimeError, OSError):
        return None


def _decoded_route(value):
    path = urlsplit(value).path
    try:
        return unquote(path, errors='surrogatepass')
    except UnicodeDecodeError:
        return unquote(path)


def preview_path(root, value, internal):
    try:
        path = Path(_decoded_route(value))
        relative = Path(*path.parts[1:]) if path.is_absolute() else path
        return _visible_target(root, root / relative, internal)
    except ValueError:
        return None


class Handler(http.server.SimpleHTTPRequestHandler):
    timeout = 10

    def __init__(self, *args, directory, internal=(), not_found=None, **kwargs):
        self.root = Path(directory).resolve()
        self.internal = frozenset(internal)
        self.not_found_route = not_found
        super().__init__(*args, directory=str(self.root), **kwargs)

    def translate_path(self, path):
        target = preview_path(self.root, path, self.internal)
        if target is None:
            raise ValueError('Preview path is not public')
        return str(target)

    def _file_target(self, route, *, directory_index=False):
        target = preview_path(self.root, route, self.internal)
        try:
            if target is None:
                return None
            if directory_index and target.is_dir():
                target = _visible_target(self.root, target / 'index.html', self.internal)
            elif urlsplit(route).path.endswith('/'):
                return None
            return target if target is not None and target.is_file() else None
        except OSError:
            return None

    def send_head(self):
        if self._file_target(self.path, directory_index=True) is None:
            return self.not_found()
        return super().send_head()

    def not_found(self):
        target = self._file_target(self.not_found_route) if self.not_found_route else None
        if target is not None:
            fallback = self._custom_not_found(target)
            if fallback is not None:
                return fallback
        body = b'Not found\n'
        self._error_headers('text/plain', len(body))
        return io.BytesIO(body)

    def _custom_not_found(self, target):
        try:
            source = target.open('rb')
        except OSError:
            return None
        try:
            size = os.fstat(source.fileno()).st_size
        except OSError:
            source.close()
            return None
        try:
            self._error_headers('text/html', size)
        except BaseException:
            source.close()
            raise
        return source

    def _error_headers(self, media, size):
        self.send_response(404)
        self.send_header('Content-Type', media + '; charset=utf-8')
        self.send_header('Content-Length', str(size))
        self.end_headers()

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def log_message(self, format, *args):
        if not args or not str(args[1] if len(args) > 1 else '').startswith('2'):
            super().log_message(format, *args)


def serve(root, port=8000, *, internal=(), not_found=None, open_browser=False):
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('port must be from 0 through 65535')
    if not root.is_dir():
        print(f'{root} does not exist yet: build the site first')
        return 1
    handler = functools.partial(Handler, directory=str(root), internal=frozenset(internal), not_found=not_found)
    with PreviewServer(('127.0.0.1', port), handler) as server:
        url = f'http://127.0.0.1:{server.server_port}/'
        print(f'serving {root} at {url}  (only non-200s are logged)')
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('\nstopped')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--not-found')
    parser.add_argument('--internal', action='append', default=[])
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('--port must be from 0 through 65535')
    return serve(args.root, args.port, internal=args.internal, not_found=args.not_found, open_browser=args.open)


if __name__ == '__main__':
    raise SystemExit(main())
