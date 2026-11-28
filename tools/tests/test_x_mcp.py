import datetime as dt
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

spec = importlib.util.spec_from_file_location('x_mcp', Path(__file__).resolve().parents[1] / 'x_mcp.py')
x = importlib.util.module_from_spec(spec)
spec.loader.exec_module(x)


def post(pid, handle, text, reply_to=None, created='2026-01-01 00:00 UTC', **kw):
    p = {'id': pid, 'handle': handle, 'name': handle.title(), 'created': created, 'text': text, 'metrics': [],
         'reply_to': reply_to, 'quote': None, 'media': [], 'poll': None, 'note': None, 'article': None}
    p.update(kw)
    return p


class FakeAPI:
    """Answers X API search requests from canned author and reply results."""

    def __init__(self):
        self.urls = []

    def __call__(self, url, headers=None):
        self.urls.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)['query'][0]
        if '-from:' in query:
            data = {'data': [{'id': '400', 'author_id': 'u3', 'text': 'nice', 'created_at': '2026-01-03T01:00:00.000Z',
                              'referenced_tweets': [{'type': 'replied_to', 'id': '100'}]}],
                    'includes': {'users': [{'id': 'u3', 'username': 'carol', 'name': 'Carol'}]}, 'meta': {}}
        else:
            data = {'data': [
                {'id': '102', 'author_id': 'u1', 'text': '3/3 cut', 'note_tweet': {'text': '3/3 full text https://t.co/a',
                 'entities': {'urls': [{'url': 'https://t.co/a', 'expanded_url': 'https://arxiv.org/abs/0000.00001'}]}},
                 'created_at': '2026-01-02T03:00:00.000Z', 'public_metrics': {'like_count': 12000}},
                {'id': '101', 'author_id': 'u1', 'text': '2/3', 'created_at': '2026-01-02T02:00:00.000Z'},
                {'id': '100', 'author_id': 'u1', 'text': 'root', 'created_at': '2026-01-02T01:00:00.000Z'}],
                'includes': {'users': [{'id': 'u1', 'username': 'alice', 'name': 'Alice'}]}, 'meta': {'next_token': 'abc'}}
        return 200, data, {}, json.dumps(data)


class XTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in [('STATE_DIR', self.tmp.name), ('DAILY_POST_CAP', 1000)]:
            p = patch.object(x, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.posts = {'100': post('100', 'alice', 'New result, a thread 1/3'),
                      '200': post('200', 'bob', 'is this right?', ('alice', '100')),
                      '300': post('300', 'alice', 'yes', ('bob', '200'), note='added context')}
        p = patch.object(x, 'fetch_free', lambda pid: self.posts[pid])
        p.start()
        self.addCleanup(p.stop)

    def test_post_ids(self):
        self.assertEqual(x.post_id('https://x.com/a/status/123?s=20'), '123')
        self.assertEqual(x.post_id('https://twitter.com/a/statuses/45'), '45')
        self.assertEqual(x.post_id(' 678 '), '678')
        with self.assertRaises(x.ToolError):
            x.post_id('https://x.com/i/article/999')
        with self.assertRaises(x.ToolError):
            x.post_id('https://example.com/page')

    def test_read_shows_reply_chain_oldest_first(self):
        out = x.tool_x_read({'post': '300'})
        self.assertLess(out.index('status/100'), out.index('status/200'))
        self.assertLess(out.index('status/200'), out.index('Requested post'))
        self.assertIn('Community note: added context', out)
        limited = x.tool_x_read({'post': '300', 'parents': 1})
        self.assertNotIn('a thread 1/3', limited)
        self.assertIn('raise parents', limited)

    def test_read_points_threads_to_x_thread(self):
        self.assertIn('x_thread', x.tool_x_read({'post': '100'}))

    def test_article_links_respect_utf16_offsets(self):
        article = {'title': 'T', 'media_entities': [], 'content': {
            'entityMap': [{'key': '0', 'value': {'type': 'LINK', 'data': {'url': 'https://e.org'}}}],
            'blocks': [{'type': 'unstyled', 'text': '😀 paper here', 'entityRanges': [{'key': 0, 'offset': 3, 'length': 5}]},
                       {'type': 'header-one', 'text': 'Method', 'entityRanges': []}]}}
        title, body = x.render_article(article)
        self.assertEqual(title, 'T')
        self.assertIn('😀 paper (https://e.org) here', body)
        self.assertIn('# Method', body)

    def test_search_without_token_explains_setup(self):
        with patch.dict('os.environ', {'X_BEARER_TOKEN': ''}), \
                patch.object(x.subprocess, 'run', return_value=type('R', (), {'returncode': 44, 'stdout': ''})()):
            with self.assertRaises(x.ToolError) as e:
                x.tool_x_search({'query': 'q'})
        self.assertIn('security add-generic-password', str(e.exception))

    def test_search_formats_results_and_counts_cost(self):
        api = FakeAPI()
        with patch.object(x, 'http_json', api), patch.object(x, 'bearer', lambda: 'T'):
            out = x.tool_x_search({'query': 'from:alice', 'max_results': 3, 'start_time': '2026-01-01'})
        self.assertIn('3/3 full text https://arxiv.org/abs/0000.00001', out)
        self.assertNotIn('t.co', out)
        self.assertIn('https://x.com/alice/status/102', out)
        self.assertIn('next_token=abc', out)
        self.assertIn('3 posts', out)
        params = urllib.parse.parse_qs(urllib.parse.urlparse(api.urls[0]).query)
        self.assertEqual(params['max_results'], ['10'])
        self.assertEqual(params['start_time'], ['2026-01-01T00:00:00Z'])
        self.assertEqual(x.ledger()['posts'], 3)

    def test_thread_orders_author_posts_and_picks_archive(self):
        api = FakeAPI()
        recent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).strftime('%Y-%m-%d %H:%M UTC')
        self.posts['100']['created'] = recent
        with patch.object(x, 'http_json', api), patch.object(x, 'bearer', lambda: 'T'):
            out = x.tool_x_thread({'post': '300', 'replies': 1})
        self.assertLess(out.index('status/101'), out.index('status/102'))
        self.assertIn('@carol', out)
        self.assertIn('/search/recent', api.urls[0])
        self.posts['100']['created'] = '2020-01-01 00:00 UTC'
        api.urls.clear()
        with patch.object(x, 'http_json', api), patch.object(x, 'bearer', lambda: 'T'):
            x.tool_x_thread({'post': '100'})
        self.assertIn('/search/all', api.urls[0])

    def test_daily_cap_refuses_before_calling(self):
        api = FakeAPI()
        with patch.object(x, 'DAILY_POST_CAP', 5), patch.object(x, 'http_json', api), patch.object(x, 'bearer', lambda: 'T'):
            with self.assertRaises(x.ToolError):
                x.tool_x_search({'query': 'q'})
        self.assertEqual(api.urls, [])


if __name__ == '__main__':
    unittest.main()
