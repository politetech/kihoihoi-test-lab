import json
import unittest
from unittest.mock import patch
from reply_sentry import alerts, report


class ReplyTest(unittest.TestCase):
    def test_boundary(self):
        self.assertEqual(alerts('[reply-ui] turn=1 first_ms=20000\n[reply-ui] turn=2 first_ms=20001'), {'2': 20001})

    def test_timeout(self):
        self.assertEqual(alerts('[reply-ui] turn=1 timeout\n[ck-812] turn 1 no-reply after 120 s'), {'1': None})
        self.assertEqual(alerts('[ck-75 reply 2] no reply bubble within 120000 ms'), {'2': None})

    @patch.dict('os.environ', GITHUB_RUN_ID='1', GITHUB_RUN_ATTEMPT='1', SHARD_NAME='chat')
    @patch('urllib.request.urlopen')
    def test_payload(self, send):
        def ack(req, timeout):
            event = json.loads(req.data)
            self.assertNotIn('private', str(event))
            self.assertEqual(event['environment'], 'staging')
            self.assertEqual(event['tags']['severity'], 'high')
            from io import BytesIO
            return BytesIO(json.dumps({'id': event['event_id']}).encode())
        send.side_effect = ack
        report('private [reply-ui] turn=1 timeout', '2', 'https://fake@sentry.example.org/123')
        send.assert_called_once()
        with self.assertRaises(ValueError):
            report('[reply-ui] turn=1 timeout', '1', '')
