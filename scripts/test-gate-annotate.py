#!/usr/bin/env python3
"""Show `standards test-gate` in a GitHub Actions log.

Reads the command's output on stdin and copies it through, grouping each concern under the
`== bin/<concern>.sh` line the command prints before running it. At the end it turns
reports/test-gate.json into annotations: an error for each problem and a notice for each
Opt-out. A line the command writes when it could not check becomes an error. It never fails:
the command's exit status decides the leg.
"""

import json
from pathlib import Path
import re
import sys

HEADER = re.compile(r'== (bin/[a-z][a-z0-9-]*\.sh)')
RESULT = Path('reports/test-gate.json')


def escape(text):
    """Workflow command data: % and line breaks would end or forge the command."""
    return text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')


def copy(lines, out):
    grouped = False
    for line in lines:
        text = line.rstrip('\n')
        header = HEADER.fullmatch(text)
        if header or text.startswith(('test-gate: ', 'standards test-gate: ')):
            if grouped:
                out.write('::endgroup::\n')
            grouped = False
        if header:
            out.write(f'::group::{header.group(1)}\n')
            grouped = True
        elif text.startswith('standards test-gate: '):
            out.write(f'::error::{escape(text.removeprefix("standards test-gate: "))}\n')
            continue
        out.write(f'{text}\n')
        out.flush()
    if grouped:
        out.write('::endgroup::\n')


def annotate(out):
    try:
        result = json.loads(RESULT.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    for concern in result.get('concerns', []):
        if concern.get('status') == 'opted-out':
            notice = '{} is opted out: {}'.format(concern.get('name'), concern.get('optOut'))
            out.write(f'::notice::{escape(notice)}\n')
    for problem in result.get('problems', []):
        out.write(f'::error::{escape(problem)}\n')


def main():
    # A concern's output need not be UTF-8: pass its bytes through rather than fail the leg
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(errors='surrogateescape')
    copy(sys.stdin, sys.stdout)
    annotate(sys.stdout)
    sys.stdout.flush()


if __name__ == '__main__':
    main()
