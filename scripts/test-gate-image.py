#!/usr/bin/env python3
"""Require the pull request's own App Image pipeline run to succeed.

A ruleset workflow cannot call a repository's image.yml: `uses:` is static and resolves in
Rubio-Enterprises/.github. So the Test Gate waits for the image.yml run GitHub created for
the pull request head instead (docs/test-gate.md, "App Image pipeline").

Run it in a checkout holding the repository's .github/ files. Environment: GH_TOKEN with
actions: read, HEAD_SHA, PR_NUMBER, GITHUB_REPOSITORY, GITHUB_API_URL and IMAGE_WAIT_MINUTES.
IMAGE_POLL_SECONDS and IMAGE_START_GRACE_SECONDS default to 60 and 300.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

POLICY = Path('.github/standards.toml')
WORKFLOWS = (Path('.github/workflows/image.yml'), Path('.github/workflows/image.yaml'))
FILTERS = {'branches', 'branches-ignore', 'paths', 'paths-ignore', 'types'}
PASSED = ('success', 'neutral', 'skipped')
KEY = re.compile(r'''^(?:"([^"]*)"|'([^']*)'|([^\s"'#{}\[\],:-][^#:]*?))\s*:(?:\s+(.*))?$''')
FLOW_KEY = re.compile(r'''(?:^|[\s,])["']?([\w-]+)["']?\s*:''')


def fail(message):
    print(f'::error::{message}', flush=True)
    sys.exit(1)


def app_image_off():
    if not POLICY.exists() and not POLICY.is_symlink():
        return None
    import tomllib

    with POLICY.open('rb') as stream:
        section = tomllib.load(stream).get('app-image', {})
    if not isinstance(section, dict):
        raise ValueError('app-image must be a table')
    if 'off' not in section:
        return None
    if not isinstance(section['off'], str) or not section['off'].strip():
        raise ValueError('app-image.off must be a non-empty reason string')
    return section['off'].strip()


def uncomment(line):
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in '"\'' and (index == 0 or line[index - 1] in ' \t:[{,'):
            quote = char
        elif char == '#' and (index == 0 or line[index - 1] in ' \t'):
            return line[:index].rstrip()
    return line.rstrip()


def key(content):
    match = KEY.match(content)
    if not match:
        return None, None
    name = next(group for group in match.groups()[:3] if group is not None)
    return name.strip(), (match.group(4) or '').strip()


def unquote(text):
    text = text.strip()
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in '"\'' else text


def braced(text):
    depth = 0
    for index, char in enumerate(text):
        depth += {'{': 1, '[': 1, '}': -1, ']': -1}.get(char, 0)
        if depth == 0:
            return text[:index + 1]
    raise ValueError('unbalanced flow collection')


def flow_keys(mapping):
    """The top-level keys of a flow mapping such as {paths: [a], types: [opened]}."""
    top, depth = [], 0
    for char in braced(mapping)[1:-1]:
        if char in '{[':
            depth += 1
        top.append(char if depth == 0 else ' ')
        if char in '}]':
            depth -= 1
    return set(FLOW_KEY.findall(''.join(top)))


def filters_of(value):
    if value in ('', 'null', '~', '{}'):
        return []
    if value.startswith('{'):
        return sorted(flow_keys(value) & FILTERS)
    raise ValueError(f'unreadable pull_request value: {value}')


def flow_trigger(value):
    if value.startswith('['):
        return [] if 'pull_request' in [unquote(item) for item in braced(value)[1:-1].split(',')] else None
    if value.startswith('{'):
        found = re.search(r'''(?:^|[{,\s])["']?pull_request["']?\s*:\s*''', value)
        if not found:
            return None
        rest = value[found.end():]
        return filters_of(braced(rest) if rest.startswith('{') else re.split(r'[,}]', rest, maxsplit=1)[0].strip())
    return [] if unquote(value) == 'pull_request' else None


def pull_request_filters(text):
    """None when the workflow has no pull_request trigger, else the filters that trigger sets."""
    lines = []
    for raw in text.splitlines():
        content = uncomment(raw)
        if content.strip() and content.strip() not in ('---', '...'):
            lines.append((len(content) - len(content.lstrip()), content.strip()))
    for index, (indent, content) in enumerate(lines):
        name, value = key(content)
        if indent == 0 and name == 'on':
            break
    else:
        raise ValueError('no top-level on: key')
    if value:
        return flow_trigger(value)
    block = []
    for indent, content in lines[index + 1:]:
        if indent == 0:
            break
        block.append((indent, content))
    if not block:
        raise ValueError('empty on: key')
    child = block[0][0]
    for position, (indent, content) in enumerate(block):
        if indent != child:
            continue
        if content.startswith('- '):
            if unquote(content[2:]) == 'pull_request':
                return []
            continue
        name, value = key(content)
        if name != 'pull_request':
            continue
        if value:
            return filters_of(value)
        nested = []
        for deeper, entry in block[position + 1:]:
            if deeper <= child:
                break
            nested.append((deeper, entry))
        level = nested[0][0] if nested else None
        return sorted({key(entry)[0] for deeper, entry in nested if deeper == level} & FILTERS)
    return None


class Api:
    def __init__(self):
        self.root = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{os.environ['GITHUB_REPOSITORY']}"
        self.token = os.environ['GH_TOKEN']

    def get(self, path, **query):
        url = f'{self.root}/{path}' + ('?' + urllib.parse.urlencode(query) if query else '')
        request = urllib.request.Request(url, headers={
            'Accept': 'application/vnd.github+json', 'Authorization': f'Bearer {self.token}',
            'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if error.code in (401, 403) and 'rate limit' not in error.read().decode(errors='replace').lower():
                fail(f'the Actions API refused {path} ({error.code}): the Test Gate image job needs actions: read')
            raise


def describe(run):
    return f"image.yml run #{run['run_number']} ({run['html_url']})"


def no_run(api, workflow, filters, readable, head, grace):
    state = (api.get(f'actions/workflows/{workflow.name}') or {}).get('state')
    if state not in (None, 'active'):
        fail(f'{workflow} is {state}, so it did not run for {head}. Enable it, or opt out with '
             f'[app-image] off = "<reason>" in {POLICY}')
    if readable and filters:
        print(f"::notice::{workflow.name} did not start for this pull request: its pull_request trigger is "
              f"filtered by {', '.join(filters)}. Nothing to wait for")
        return
    fail(f'{workflow} runs on pull_request, but GitHub created no run for {head} within {grace / 60:g} minutes. '
         'Look for a startup error in the Actions tab, then push again or re-run this Test Gate image job')


def pull_request_number():
    # Older runs still check out this script from main at step execution time.
    number = os.environ.get('PR_NUMBER')
    if number is None and os.environ.get('GITHUB_EVENT_PATH'):
        number = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())['pull_request']['number']
    if not re.fullmatch(r'[1-9][0-9]*', str(number)):
        fail('Missing or invalid pull request number for image.yml')
    return int(number)


def newest_run(page, head, number, linked):
    if page is None:  # Workflow not found (404).
        return None, None
    runs = page.get('workflow_runs')
    if not isinstance(runs, list) or page.get('total_count', len(runs)) != len(runs):
        return None, f'ambiguous image.yml history for {head}: incomplete run list'
    reason = None
    for item in sorted(runs, key=lambda run: (run['run_number'], run['id']), reverse=True):
        if item.get('head_sha') != head:
            continue
        links = item.get('pull_requests')
        if (isinstance(links, list) and len(links) == 1 and isinstance(links[0], dict)
                and type(links[0].get('number')) is int and links[0]['number'] > 0):
            linked[item['id']] = links[0]['number']
        elif links != [] or item['id'] not in linked:  # GitHub clears the links when the PR closes.
            return None, (f'ambiguous pull request for {describe(item)} at {head}. '
                          'GitHub must link the run to one PR; fork runs can lack that link')
        if linked[item['id']] == number:
            return item, None
        reason = f'image.yml runs for {head} are linked only to other pull requests, not PR #{number}'
    return None, reason


def main():
    workflow = next((path for path in WORKFLOWS if path.is_file()), None)
    if workflow is None:
        print('No .github/workflows/image.yml: this repository has no App Image pipeline to wait for')
        return
    try:
        reason = app_image_off()
    except (OSError, ValueError) as error:
        fail(f'invalid {POLICY}: {error}')
    if reason is not None:
        print(f'::notice::App Image opted out in {POLICY}; not waiting for {workflow.name}')
        return
    try:
        filters, readable = pull_request_filters(workflow.read_text()), True
    except ValueError as error:
        print(f'::warning::Could not read the triggers of {workflow}: {error}')
        filters, readable = [], False
    if readable and filters is None:
        fail(f'{workflow} does not run on pull_request, so the Test Gate cannot wait for the App Image pipeline. '
             f'Add a pull_request trigger, or opt out with [app-image] off = "<reason>" in {POLICY}')

    api = Api()
    head = os.environ['HEAD_SHA']
    number = pull_request_number()
    poll = float(os.environ.get('IMAGE_POLL_SECONDS', '60'))
    grace = float(os.environ.get('IMAGE_START_GRACE_SECONDS', '300'))
    minutes = float(os.environ['IMAGE_WAIT_MINUTES'])
    print(f'Waiting for the {workflow.name} pull_request run of {head}: polling every {poll:g} s for up to {minutes:g} minutes')
    started, run, shown, errors = time.monotonic(), None, None, 0
    unresolved = None
    last_match = 0
    linked = {}
    while True:
        elapsed = time.monotonic() - started
        try:
            page = api.get(f'actions/workflows/{workflow.name}/runs', head_sha=head, event='pull_request', per_page=100)
            run, reason = newest_run(page, head, number, linked)
            if run is not None:
                last_match = elapsed
                unresolved = f'{describe(run)} went missing while waiting for PR #{number}'
            elif reason:
                unresolved = reason
            if run is None:
                if unresolved and elapsed >= min(last_match + grace, minutes * 60):
                    fail(unresolved)
                if not unresolved and elapsed >= grace:
                    no_run(api, workflow, filters, readable, head, grace)
                    return
        except (urllib.error.URLError, OSError, ValueError) as error:
            throttled = isinstance(error, urllib.error.HTTPError) and error.code in (403, 429)
            errors = 0 if throttled else errors + 1
            if errors >= 10 or elapsed >= minutes * 60:
                fail(f'could not read the {workflow.name} runs for {head}: {error}')
            print(f'::warning::Reading the {workflow.name} runs failed ({error}); retrying')
        else:
            errors = 0
            if run is not None and run['status'] == 'completed':
                if run['conclusion'] in PASSED:
                    print(f"{describe(run)} concluded {run['conclusion']}")
                    return
                fail(f"The App Image pipeline failed: {describe(run)} concluded {run['conclusion']}. "
                     'Fix or re-run it; once it passes, re-run this Test Gate image job')
            if run is not None and run['status'] != shown:
                shown = run['status']
                print(f'{describe(run)} is {shown}', flush=True)
        if elapsed >= minutes * 60:
            where = describe(run) if run else f'No {workflow.name} run'
            fail(f"{where} was still {run['status'] if run else 'missing'} after {minutes:g} minutes. "
                 'When it finishes, re-run this Test Gate image job')
        time.sleep(poll)


if __name__ == '__main__':
    main()
