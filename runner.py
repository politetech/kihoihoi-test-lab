#!/usr/bin/env python3
"""Run a checksum-pinned private test bundle without publishing its output."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


def validate_result(path):
    result = json.loads(Path(path).read_text())
    for key in ('tests', 'failures', 'skipped'):
        if type(result.get(key)) is not int or result[key] < 0:
            raise ValueError('invalid result')
    if result['tests'] == 0 or result['failures'] or result['skipped']:
        raise ValueError('tests failed, skipped, or absent')


def unpack(archive, destination):
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if sum(entry.file_size for entry in entries) > 4 * 1024**3:
            raise ValueError('bundle too large')
        for entry in entries:
            target = (destination / entry.filename).resolve()
            if not target.is_relative_to(destination.resolve()):
                raise ValueError('unsafe archive path')
            mode = entry.external_attr >> 16
            if mode & 0o170000 == 0o120000:
                raise ValueError('archive symlinks are forbidden')
        bundle.extractall(destination)
    if not (destination / 'run.sh').is_file():
        raise ValueError('missing entrypoint')


def main():
    os.umask(0o077)
    url = os.environ.get('PRIVATE_BUNDLE_URL', '')
    digest = os.environ.get('PRIVATE_BUNDLE_SHA256', '')
    if not url.startswith('https://') or not re.fullmatch('[a-fA-F0-9]{64}', digest):
        raise ValueError('configuration missing')
    extra_env = json.loads(os.environ.get('PRIVATE_TEST_ENV_JSON', '{}'))
    if not isinstance(extra_env, dict) or not all(
            re.fullmatch('[A-Z][A-Z0-9_]*', key) and isinstance(value, str)
            for key, value in extra_env.items()):
        raise ValueError('invalid test environment')
    with tempfile.TemporaryDirectory(prefix='private-test-') as folder:
        root = Path(folder)
        archive = root / 'bundle.zip'
        # No redirects: a bearer token must never be forwarded to another host.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        request = urllib.request.Request(url)
        token = os.environ.get('PRIVATE_BUNDLE_TOKEN', '')
        if token:
            request.add_header('Authorization', 'Bearer ' + token)
        with urllib.request.build_opener(NoRedirect).open(request, timeout=90) as response:
            with archive.open('wb') as output:
                total = 0
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > 2 * 1024**3:
                        raise ValueError('download too large')
                    output.write(chunk)
        with archive.open('rb') as content:
            actual = hashlib.file_digest(content, 'sha256').hexdigest()
        if actual.lower() != digest.lower():
            raise ValueError('checksum mismatch')
        payload = root / 'payload'
        unpack(archive, payload)
        env = dict(os.environ)
        for key in ('PRIVATE_BUNDLE_URL', 'PRIVATE_BUNDLE_TOKEN', 'PRIVATE_TEST_ENV_JSON'):
            env.pop(key, None)
        env.update(extra_env)
        env['PRIVATE_RESULT_PATH'] = str(root / 'result.json')
        # Private entrypoint owns device setup, test invocation, and optional authenticated
        # upload of diagnostics to PRIVATE storage. No stdout/stderr or artifacts are public.
        with (root / 'private.log').open('wb') as log:
            result = subprocess.run(['bash', str(payload / 'run.sh')], cwd=payload,
                                    env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1200)
        if result.returncode:
            raise ValueError('private entrypoint failed')
        validate_result(env['PRIVATE_RESULT_PATH'])
    print('Private smoke passed.')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Exception strings can contain private URLs, headers, paths, and test output.
        print('Private smoke failed. Check configuration or the approved private diagnostics channel.',
              file=sys.stderr)
        sys.exit(1)
