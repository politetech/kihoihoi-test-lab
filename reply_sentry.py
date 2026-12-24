"""Report only neutral Detox observations, never the private log or message text."""
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.request
import uuid


def alerts(log):
    turns = {}
    # The lab build has no 3D avatar and adds a bubble only when its sentence has been spoken, so a
    # long one-sentence reply looks slow to the test. The app's own mark of when the reply text was
    # first on screen (shown_sec) decides instead, when the turn has one.
    shown = {turn: round(float(sec) * 1000) for turn, sec in re.findall(
        r'\[checkpoint\] n=(\d{1,2}) [^\n]*?\bshown_sec=(\d{1,6}(?:\.\d{1,3})?)(?![\d.])', log)}
    for turn, result, ms in re.findall(r'\[reply-ui\] turn=(\d{1,2}) (timeout|first_ms=(\d{1,9}))', log):
        if result == 'timeout':
            turns[turn] = None
        elif (elapsed := shown.get(turn, int(ms))) > 20000:
            turns.setdefault(turn, elapsed)
    # Older app commits have no timing markers. Only use explicit failure labels.
    for n in re.findall(r'\[ck-8(\d{1,2})2\] turn \d+ no-reply', log):
        turns[n] = None
    for n in re.findall(r'\[ck-(?:65|75) reply ([12])\] no reply bubble', log):
        turns[n] = None
    return turns


def report(log, attempt, dsn):
    for turn, elapsed in alerts(log).items():
        match = re.fullmatch(r'https://([a-zA-Z0-9]+)@([a-zA-Z0-9.-]+)/([0-9]+)/?', dsn)
        if not match:
            raise ValueError('Missing or unexpected Staging DSN')
        outcome = 'timeout' if elapsed is None else 'over_20s'
        tags = dict(e2e='true', e2e_run=os.environ['GITHUB_RUN_ID'], e2e_shard=os.environ['SHARD_NAME'],
                    run_attempt=os.environ['GITHUB_RUN_ATTEMPT'], attempt=attempt, turn=turn,
                    source='detox', failure_type='e2e_reply_wait', severity='high', outcome=outcome)
        event = dict(event_id=uuid.uuid4().hex, environment='staging', level='error', platform='other',
                     message='Detox chat UI reply wait: ' + outcome, tags=tags,
                     fingerprint=['detox-chat-reply', outcome],
                     extra=dict(threshold_ms=20000, observed_ms=elapsed))
        request = urllib.request.Request(f'https://{match[2]}/api/{match[3]}/store/',
            data=json.dumps(event).encode(), headers={'Content-Type': 'application/json',
            'X-Sentry-Auth': 'Sentry sentry_version=7, sentry_key=' + match[1]})
        for retry in range(3):
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    if json.load(response).get('id') != event['event_id']:
                        raise ValueError('Missing event acknowledgement')
                break
            except Exception:
                if retry == 2:
                    raise
                time.sleep(1 + retry)


if __name__ == '__main__':
    try:
        report(Path(sys.argv[1]).read_text(errors='replace'), sys.argv[2], Path(sys.argv[3]).read_text().strip())
    except Exception:
        sys.exit('Staging reply reporting failed')
