r"""A1 shared working context for FF Bus.

Fetches A1.md from a private GitHub repository and injects it as system context into chats
that pass through the bus. The fetch is cached with a short TTL and refreshed in the
background (stale-while-revalidate), so a warm cache never blocks a chat. If GitHub is
unreachable, the last good copy (in memory, then a local cache file) is used. If there is no
copy at all, chats continue without injection. A1 problems never fail a chat.

The token is read from the A1_GITHUB_TOKEN environment variable, falling back to the user
registry value HKCU\Environment on Windows. The token is never logged or returned.
"""
import hashlib
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_REPO = 'solodevrico/a1-context'
DEFAULT_PATH = 'A1.md'
DEFAULT_REF = 'main'
DEFAULT_TTL = 60.0
DEFAULT_TIMEOUT = 3.0
TOKEN_ENV = 'A1_GITHUB_TOKEN'
DEFAULT_CACHE_FILE = Path(__file__).resolve().parent / '.a1_cache.md'
HEADER_PREFIX = '# A1 shared working context'
MARKER = '<!-- ff-bus:a1-context -->'
MAX_BYTES = 1024 * 1024


def _env_bool(name, default=True):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in ('0', 'false', 'no', 'off')


def _env_float(name, default):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


def read_token(name=TOKEN_ENV):
    """Return the token from the environment, else from HKCU\\Environment on Windows."""
    token = os.environ.get(name, '').strip()
    if token:
        return token
    if sys.platform == 'win32':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
                value, _ = winreg.QueryValueEx(key, name)
                return str(value).strip()
        except OSError:
            pass
    return ''


def github_fetch(repo, path, ref, token, timeout=DEFAULT_TIMEOUT):
    """Fetch the raw bytes of one file through the GitHub contents API."""
    url = 'https://api.github.com/repos/{}/contents/{}?ref={}'.format(
        repo, urllib.parse.quote(path), urllib.parse.quote(ref, safe=''))
    headers = {'Accept': 'application/vnd.github.raw',
               'X-GitHub-Api-Version': '2022-11-28',
               'User-Agent': 'ff-bus-a1-context'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('A1 file is larger than 1 MiB')
    return data


def git_blob_sha(data):
    """The same SHA-1 GitHub shows for the file blob."""
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def _describe(error):
    if isinstance(error, urllib.error.HTTPError):
        return f'HTTP {error.code} {error.reason}'
    if isinstance(error, urllib.error.URLError):
        return f'URLError: {error.reason}'
    return f'{type(error).__name__}: {error}'


def _texts(content):
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [p.get('text') for p in content
                if isinstance(p, dict) and isinstance(p.get('text'), str)]
    return []


def has_a1(messages):
    for message in messages:
        if not isinstance(message, dict):
            continue
        for text in _texts(message.get('content')):
            if MARKER in text or text.lstrip().startswith(HEADER_PREFIX):
                return True
    return False


class A1Context:
    def __init__(self, repo=DEFAULT_REPO, path=DEFAULT_PATH, ref=DEFAULT_REF,
                 ttl=DEFAULT_TTL, timeout=DEFAULT_TIMEOUT, enabled=True,
                 cache_file=DEFAULT_CACHE_FILE, fetcher=github_fetch,
                 token_source=read_token, log=print, clock=time.monotonic):
        self.repo, self.path, self.ref = repo, path, ref
        self.ttl, self.timeout, self.enabled = float(ttl), float(timeout), bool(enabled)
        self.cache_file = Path(cache_file) if cache_file else None
        self._fetcher, self._token_source = fetcher, token_source
        self._log, self._clock = log, clock
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._done.set()
        self._data = None
        self._fetched_at = None
        self._failed_at = None
        self.source = None
        self.last_error = None
        self.last_fetch_ms = None
        self.fetches = 0
        self.injections = 0
        if self.enabled:
            self._load_cache_file()

    @classmethod
    def from_env(cls, **overrides):
        options = {
            'repo': os.environ.get('FFBUS_A1_REPO') or DEFAULT_REPO,
            'path': os.environ.get('FFBUS_A1_PATH') or DEFAULT_PATH,
            'ref': os.environ.get('FFBUS_A1_REF') or DEFAULT_REF,
            'ttl': _env_float('FFBUS_A1_TTL', DEFAULT_TTL),
            'timeout': _env_float('FFBUS_A1_TIMEOUT', DEFAULT_TIMEOUT),
            'enabled': _env_bool('FFBUS_A1', True),
        }
        if os.environ.get('FFBUS_A1_CACHE'):
            options['cache_file'] = os.environ['FFBUS_A1_CACHE']
        options.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**options)

    @property
    def header(self):
        return f'{HEADER_PREFIX} ({self.repo} {self.path})'

    def _say(self, message):
        try:
            self._log(message, flush=True)
        except Exception:
            pass

    def _load_cache_file(self):
        try:
            if self.cache_file and self.cache_file.is_file():
                data = self.cache_file.read_bytes()
                if data.strip():
                    self._data, self.source = data, 'cache_file'
        except OSError:
            pass

    def _write_cache_file(self, data):
        if not self.cache_file:
            return
        try:
            tmp = self.cache_file.with_name(self.cache_file.name + '.tmp')
            tmp.write_bytes(data)
            os.replace(tmp, self.cache_file)
        except OSError as e:
            self._say(f'[A1] WARNING could not write cache file: {_describe(e)}')

    def _claim(self):
        with self._lock:
            if not self._done.is_set():
                return False
            self._done.clear()
            return True

    def refresh(self):
        """Fetch now (blocking). Returns True when fresh content was loaded."""
        if not self._claim():
            self._done.wait(self.timeout + 1)
            return self._fetched_at is not None and self.last_error is None
        return self._run()

    def _run(self):
        start = self._clock()
        try:
            token = self._token_source()
            if not token:
                raise RuntimeError(f'{TOKEN_ENV} is not set')
            data = self._fetcher(self.repo, self.path, self.ref, token, self.timeout)
            if isinstance(data, str):
                data = data.encode('utf-8')
            if not data.strip():
                raise ValueError('A1 file is empty')
            elapsed = (self._clock() - start) * 1000
            changed = data != self._data
            with self._lock:
                self._data, self.source = data, 'github'
                self._fetched_at = self._clock()
                self._failed_at = None
                self.last_error = None
                self.last_fetch_ms = round(elapsed, 1)
                self.fetches += 1
            if changed:
                self._write_cache_file(data)
            self._say(f'[A1] fetched {self.repo}/{self.path}@{self.ref} '
                      f'{len(data)} bytes sha {git_blob_sha(data)[:12]} in {elapsed:.0f} ms')
            return True
        except Exception as e:
            elapsed = (self._clock() - start) * 1000
            with self._lock:
                self.last_error = _describe(e)
                self._failed_at = self._clock()
                self.last_fetch_ms = round(elapsed, 1)
                fallback = self.source if self._data else None
            self._say(f'[A1] WARNING fetch failed after {elapsed:.0f} ms ({self.last_error}); '
                      + (f'using last good copy from {fallback}' if fallback
                         else 'no cached copy, chats continue without A1'))
            return False
        finally:
            self._done.set()

    def refresh_in_background(self):
        if not self._claim():
            return None
        thread = threading.Thread(target=self._run, name='a1-refresh', daemon=True)
        thread.start()
        return thread

    def _stale(self):
        now = self._clock()
        if self._fetched_at is not None and now - self._fetched_at < self.ttl:
            return False
        if self._failed_at is not None and now - self._failed_at < min(self.ttl, 30.0):
            return False
        return True

    def text(self):
        """Current A1 text or None. Blocks only when nothing at all is cached."""
        if not self.enabled:
            return None
        if self._data is None:
            if not self._done.is_set():
                self._done.wait(self.timeout + 1)
            elif self._stale():
                self.refresh()
        elif self._stale():
            self.refresh_in_background()
        data = self._data
        return data.decode('utf-8', errors='replace') if data is not None else None

    def block(self, text):
        return f'{self.header}\n{MARKER}\n\n{text.strip()}\n'

    def inject(self, messages):
        """Return (messages, state). state is injected, present, unavailable or off."""
        if not self.enabled:
            return messages, 'off'
        if not isinstance(messages, list):
            return messages, 'unavailable'
        if has_a1(messages):
            return messages, 'present'
        text = self.text()
        if not text:
            return messages, 'unavailable'
        block = self.block(text)
        out = list(messages)
        first = out[0] if out else None
        if isinstance(first, dict) and first.get('role') == 'system':
            first = dict(first)
            content = first.get('content')
            if isinstance(content, str):
                first['content'] = block + '\n---\n\n' + content if content.strip() else block
            elif isinstance(content, list):
                first['content'] = [{'type': 'text', 'text': block}] + content
            else:
                first['content'] = block
            out[0] = first
        else:
            out.insert(0, {'role': 'system', 'content': block})
        with self._lock:
            self.injections += 1
        return out, 'injected'

    def status(self):
        data = self._data
        age = None
        if self._fetched_at is not None:
            age = round(self._clock() - self._fetched_at, 1)
        return {
            'enabled': self.enabled,
            'loaded': data is not None,
            'bytes': len(data) if data is not None else 0,
            'sha': git_blob_sha(data) if data is not None else None,
            'source': self.source,
            'age_seconds': age,
            'ttl_seconds': self.ttl,
            'last_error': self.last_error,
            'last_fetch_ms': self.last_fetch_ms,
            'fetches': self.fetches,
            'injections': self.injections,
            'repo': self.repo,
            'path': self.path,
            'ref': self.ref,
        }
