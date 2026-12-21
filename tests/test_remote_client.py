import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from memory_center import remote_client


class RemoteClientTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        calls = self.calls
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.respond()
            def do_POST(self):
                self.respond()
            def respond(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                calls.append((self.command, self.path, self.headers.get('Authorization'), body))
                data = json.dumps({'ok': True, 'path': self.path}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, format, *args):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.env = patch.dict(os.environ, {'MEMORY_CENTER_REMOTE_URL': f'http://127.0.0.1:{self.server.server_port}/memory-center/api', 'MEMORY_CENTER_REMOTE_TOKEN': 'test-token'})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def test_dashboard_query_and_auth(self):
        result = remote_client.dashboard('search', 'q=two+words&limit=3')
        self.assertEqual(result['path'], '/memory-center/api/search?q=two+words&limit=3')
        self.assertEqual(self.calls[0][:3], ('GET', result['path'], 'Bearer test-token'))

    def test_tool_json_and_auth(self):
        result = remote_client.tool('memory_write', {'title': 'Hi', 'body': 'text'})
        self.assertTrue(result['ok'])
        self.assertEqual(self.calls[0][:3], ('POST', '/memory-center/api/tools/memory_write', 'Bearer test-token'))
        self.assertEqual(json.loads(self.calls[0][3]), {'title': 'Hi', 'body': 'text'})

    def test_registered_tool_preserves_local_mode_and_forwards_remote(self):
        from memory_center.tools import _register
        class Context:
            def register_tool(self, **kwargs):
                self.handler = kwargs['handler']
        ctx = Context()
        _register(ctx, 'memory_get', 'get', lambda memory_id='': {'local': memory_id}, {}, [])
        self.assertEqual(json.loads(ctx.handler({'memory_id': 'm1'}))['path'], '/memory-center/api/tools/memory_get')
        self.assertEqual(json.loads(self.calls[0][3]), {'memory_id': 'm1'})
        with patch.dict(os.environ, {'MEMORY_CENTER_REMOTE_URL': ''}):
            self.assertEqual(json.loads(ctx.handler({'memory_id': 'm2'})), {'local': 'm2'})

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {'MEMORY_CENTER_REMOTE_URL': ''}):
            self.assertFalse(remote_client.enabled())


if __name__ == '__main__':
    unittest.main()
