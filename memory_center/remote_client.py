"""Opt-in authenticated remote Memory Center transport; no local fallback on failure."""

import json
import os
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


def enabled():
    return bool(os.environ.get('MEMORY_CENTER_REMOTE_URL', '').strip())


def _endpoint(suffix):
    base = os.environ['MEMORY_CENTER_REMOTE_URL'].rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('invalid MEMORY_CENTER_REMOTE_URL')
    return base + '/' + suffix


def _token():
    token_file = os.environ.get('MEMORY_CENTER_REMOTE_TOKEN_FILE', '').strip()
    token = Path(token_file).read_text(encoding='utf-8').strip() if token_file else os.environ.get('MEMORY_CENTER_REMOTE_TOKEN', '').strip()
    if not token or '\n' in token or '\r' in token:
        raise ValueError('remote bearer token is required')
    return token


def _request(method, suffix, payload=None):
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = {'Authorization': 'Bearer ' + _token(), 'Accept': 'application/json'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    request = Request(_endpoint(suffix), data=data, headers=headers, method=method)
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def dashboard(path, query=''):
    suffix = quote(path, safe='/')
    if query:
        suffix += '?' + query
    return _request('GET', suffix)


def tool(name, arguments):
    return _request('POST', 'tools/' + quote(name, safe=''), arguments)
