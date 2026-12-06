import unittest
from parser.update import extract_candidates, extract_pids, parse_m3u, safe_id

class ParserTests(unittest.TestCase):
    def test_extract_absolute_and_relative(self):
        html = '<script>var a="https://cdn.example/live.m3u8?x=1"; var b="/hls/test.m3u8";</script>'
        got = extract_candidates(html, 'https://site.example/page')
        self.assertIn('https://cdn.example/live.m3u8?x=1', got)
        self.assertIn('https://site.example/hls/test.m3u8', got)

    def test_pid(self):
        self.assertEqual(extract_pids('var guid="0123456789abcdef0123456789abcdef";'), ['0123456789abcdef0123456789abcdef'])

    def test_m3u(self):
        data = '#EXTM3U\n#EXTINF:-1,Channel A\n/a.m3u8\n'
        self.assertEqual(parse_m3u(data, 'https://host.example/list.m3u')[0]['url'], 'https://host.example/a.m3u8')

    def test_safe_id(self):
        self.assertEqual(safe_id('cctv-1'), 'cctv-1')

if __name__ == '__main__':
    unittest.main()
