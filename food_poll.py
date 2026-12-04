#!/usr/bin/env python3
"""Append-only synchronization of Google Forms CSV registrations to StrawPoll v4.
Python 3.9+, standard library only. Run --help for usage.
"""
import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, quote, urlsplit, urlunsplit, parse_qsl
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE = 'https://strawpoll.com/api/v4'
TITLE = 'UHH-PD Christmas Party 2026 – Food Competition'
QUESTION = 'Which dish is your favourite?'
HEADERS = ('Zeitstempel', 'Name', 'Do you plan to attend?',
           'I will bring the following dish. Come up with a cool name.',
           'My dish will be', 'My dish will be a')
SETTINGS = dict(responseDuplicateCheck='session',
                responseDuplicateCheckInterval=None,
                editResponsePermissions='own_responses',
                resultsVisibility='public', responsesVisibility='private',
                oneClickVote=False, blockVPNUsers=False,
                description='Vote for your favourite dish. You may change your vote later.')
FIELD = dict(isMultipleChoice=False, required=True, allowWriteInChoice=False,
             randomizeChoices=False)


def api(method, path, body=None):
    key = os.environ.get('STRAWPOLL_API_KEY')
    if not key:
        raise ValueError('Set STRAWPOLL_API_KEY first.')
    request = Request(BASE + path, method=method,
                      headers={'X-API-Key': key, 'Content-Type': 'application/json',
                               'Accept': 'application/json'},
                      data=json.dumps(body).encode() if body is not None else None)
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f'{method} {path}: HTTP {exc.code}: '
                           + exc.read().decode(errors='replace')) from exc
    except URLError as exc:
        raise RuntimeError(f'{method} {path}: {exc.reason}') from exc


def read_dishes(path):
    dishes = []
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        missing = set(HEADERS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'Missing CSV columns: {sorted(missing)}')
        for number, row in enumerate(reader, 2):
            timestamp, author, attends, name, diet, course = (
                (row.get(h) or '').strip() for h in HEADERS)
            if attends.casefold() != 'yes' or name in ('', '-'):
                continue
            if not timestamp:
                raise ValueError(f'Row {number}: missing timestamp')
            dishes.append(dict(dish_id=number, timestamp=timestamp, author=author,
                               dish=name, diet=diet, course=course,
                               label=f'{number:03d} – {name}'))
    return dishes


def atomic_json(path, data):
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def plan(options, dishes, previous):
    """Never delete or rename options; fail on ambiguous reuse of a row ID."""
    by_number = {}
    for opt in options:
        match = re.fullmatch(r'(\d+) – (.+)', opt['label'], re.DOTALL)
        if not match:
            continue  # preserve manually added options as well
        number = int(match[1])
        if number in by_number:
            raise ValueError(f'Duplicate dish ID {number} in existing poll.')
        by_number[number] = opt
    current = {str(d['dish_id']): d for d in dishes}
    for number, old in previous.items():
        # Older runs may have recorded the no-dish placeholder as an option.
        if old['label'] == f'{int(number):03d} – -':
            continue
        if number not in current:
            raise ValueError(f'Previously registered dish {number} missing from CSV. '
                             'Use a complete, append-only export; no changes made.')
        if any(current[number][k] != old[k] for k in ('timestamp', 'author', 'label')):
            raise ValueError(f'Previously registered dish {number} changed or moved. '
                             'No changes made; restore the original row order and label.')
        opt = by_number.get(int(number))
        if not opt or opt['id'] != old['option_id'] or opt['label'] != old['label']:
            raise ValueError(f'Existing option {number} was removed or modified remotely. No changes made.')
    new = []
    for dish in dishes:
        opt = by_number.get(dish['dish_id'])
        if opt is None:
            new.append(dish)
        elif opt['label'] != dish['label']:
            raise ValueError(f'Row {dish["dish_id"]}: label differs from existing poll. No changes made.')
    return new


def verify_form(form):
    fields = [f for s in form['sections'] for f in s.get('fields', [])]
    if len(fields) != 1 or fields[0]['type'] != 'multiple_choice':
        raise ValueError('Expected exactly one multiple-choice field.')
    if not fields[0].get('id'):
        raise ValueError('Missing question ID; cannot generate prefilled links.')
    for key in ('responseDuplicateCheck', 'editResponsePermissions', 'resultsVisibility', 'oneClickVote'):
        if form['properties'].get(key) != SETTINGS[key]:
            raise ValueError(f'Unexpected form setting: {key}. Check settings in StrawPoll.')
    for key in ('isMultipleChoice', 'allowWriteInChoice'):
        if fields[0]['properties'].get(key) != FIELD[key]:
            raise ValueError(f'Unexpected question setting: {key}.')


def prefill_url(vote_url, key, label):
    parts = urlsplit(vote_url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    params.append((key, label))
    return urlunsplit(parts._replace(query=urlencode(params, quote_via=quote)))


def sync(args):
    dishes = read_dishes(args.csv)
    if not dishes:
        raise ValueError('No attending participants with dishes found.')
    state = json.loads(args.state.read_text(encoding='utf-8')) if args.state.exists() else {}
    slug = state.get('poll_id') or args.poll_id
    if args.poll_id and state.get('poll_id') and args.poll_id != state['poll_id']:
        raise ValueError('--poll-id conflicts with existing state.')
    if state.get('pending_create') and not slug:
        raise ValueError('Previous create may have succeeded. Find the poll in your dashboard '
                         'and rerun with --poll-id SLUG. If no poll exists, remove the pending state file.')
    if not slug:
        if len(dishes) < 2:
            raise ValueError('At least two dishes are needed to create a poll.')
        if args.dry_run:
            print(f'Would create poll with {len(dishes)} dishes.')
            return
        # A failed/ambiguous POST must not automatically create a second poll.
        atomic_json(args.state, {'pending_create': True})
        form = api('POST', '/forms', {
            'title': TITLE, 'status': 'published', 'properties': SETTINGS,
            'sections': [{'type': 'multiple_choice', 'title': QUESTION,
                          'fields': [{'type': 'multiple_choice', 'label': QUESTION,
                                      'reference': 'dish', 'properties': FIELD,
                                      'choices': [{'label': d['label']} for d in dishes]}]}]})
        slug = form['slug']
        state = {'poll_id': slug, 'dishes': {}}
        atomic_json(args.state, state)
        print(f'Created poll {slug}.')
    else:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', slug):
            raise ValueError('Invalid poll ID.')
        form = api('GET', f'/forms/{slug}')
    verify_form(form)
    poll = api('GET', f'/polls/{slug}')
    if poll['type'] != 'multiple_choice' or form['title'] != TITLE:
        raise ValueError('Poll type or title does not match this competition.')
    before = poll['options']
    new = plan(before, dishes, state.get('dishes', {}))
    print(f'{len(dishes)} CSV dishes; {len(before)} existing options; {len(new)} additions.')
    for dish in new:
        print('  +', dish['label'])
    if args.dry_run:
        return
    if new:
        # Do not send vote counts. IDs retain existing responses on the server.
        payload = {'options': [{'id': o['id'], 'label': o['label']} for o in before]
                              + [d['label'] for d in new]}
        api('PATCH', f'/polls/{slug}', payload)
        poll = api('GET', f'/polls/{slug}')
        after = {o['id']: o['label'] for o in poll['options']}
        if any(after.get(o['id']) != o['label'] for o in before):
            raise RuntimeError('Readback failed: an existing option ID or label changed!')
        form = api('GET', f'/forms/{slug}')
        verify_form(form)
    field = [f for section in form['sections'] for f in section.get('fields', [])][0]
    field_id = field['id']
    options = {o['label']: o for o in poll['options']}
    vote_url = poll['urls']['voteUrl']
    records = []
    mapping = {}
    for d in dishes:
        opt = options[d['label']]
        mapping[str(d['dish_id'])] = {k: d[k] for k in ('timestamp', 'author', 'label')}
        mapping[str(d['dish_id'])]['option_id'] = opt['id']
        records.append({**d, 'option_id': opt['id'],
                        'vote_url': prefill_url(vote_url, field_id, d['label'])})
    atomic_json(args.state, {'poll_id': slug, 'dishes': mapping})
    with args.output.open('w', encoding='utf-8', newline='') as f:
        columns = ['dish_id', 'dish', 'author', 'diet', 'course', 'label', 'option_id', 'vote_url']
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(records)
    print('Vote:   ', vote_url)
    print('Results:', poll['urls']['resultsUrl'])
    print('Editor: ', poll['urls']['editUrl'])
    print('State:  ', args.state)
    print('QR CSV: ', args.output)
    print('Prefill question ID:', field_id)
    print('Test link:', records[0]['vote_url'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path, help='Complete Google Forms CSV export')
    parser.add_argument('--state', type=Path, default=Path('food_poll_state.json'))
    parser.add_argument('--output', type=Path, default=Path('food_poll_links.csv'))
    parser.add_argument('--poll-id', help='Recover or attach an existing poll by its public slug')
    parser.add_argument('--dry-run', action='store_true', help='Show changes without writing')
    args = parser.parse_args()
    if len({p.resolve() for p in (args.csv, args.state, args.output)}) != 3:
        parser.error('Input, state and output must be distinct files.')
    try:
        sync(args)
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        sys.exit(f'Error: {exc}')


if __name__ == '__main__':
    main()
