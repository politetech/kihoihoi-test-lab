import json
import unittest
from unittest.mock import patch
from reply_sentry import alerts, report


class ReplyTest(unittest.TestCase):
    def test_boundary(self):
        self.assertEqual(alerts('[reply-ui] turn=1 first_ms=20000\n[reply-ui] turn=2 first_ms=20001'), {'2': 20001})

    def test_app_shown_time_wins_over_bubble_time(self):
        line = '[checkpoint] n=2 event=chat_turn_latency llm_sec=0.97 caption_sec=missing shown_sec=%s device_class=low'
        ui = '[reply-ui] turn=2 first_ms=21879\n'
        self.assertEqual(alerts(ui + line % '2.48'), {})
        self.assertEqual(alerts(ui + line % '21.5'), {'2': 21500})
        self.assertEqual(alerts(ui + line % 'missing'), {'2': 21879})
        self.assertEqual(alerts(ui + line.replace('n=2', 'n=1') % '2.48'), {'2': 21879})

    def test_shown_time_does_not_hide_a_timeout(self):
        self.assertEqual(alerts('[reply-ui] turn=1 timeout\n[checkpoint] n=1 event=x shown_sec=2.57'), {'1': None})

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
