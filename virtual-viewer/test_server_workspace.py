"""Verify a local MicroWorld workspace can browse an isolated server workspace."""
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from werkzeug.serving import make_server

from app import create_app
from server_connection import ServerConnection


class ServerFixture:
    def __init__(self, root):
        root = Path(root)
        storage = root / 'server-storage'
        shared = storage / 'shared-slides'
        shared.mkdir(parents=True)
        self.source = shared / 'synthetic-sample.png'
        Image.new('RGB', (600, 400), '#d6e2d2').save(self.source)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            agent_port = probe.getsockname()[1]
        self.remote = create_app(root / 'remote-data', agent_port=agent_port, server_mode=True,
                                 server_settings={'storage_path': str(storage),
                                                  'picker_folders': {'Shared slides': str(shared)}})
        self.browser = make_server('127.0.0.1', 0, self.remote, threaded=True)
        self.agent = make_server('127.0.0.1', agent_port, self.remote, threaded=True)
        self.threads = [threading.Thread(target=server.serve_forever, daemon=True)
                        for server in (self.browser, self.agent)]
        for thread in self.threads:
            thread.start()
        self.connection = ServerConnection(self.browser.server_port, self.agent.server_port)
        self.connection._set_status('connected', 'Connected to the synthetic GPU server.')
        self.local = create_app(root / 'local-data', agent_port=18768,
                                server_connection=self.connection, server_mode=False)

    def close(self):
        self.connection.close()
        for server, thread in zip((self.browser, self.agent), self.threads):
            server.shutdown()
            thread.join()
            server.server_close()
        for app in (self.remote, self.local):
            for slide, _ in app.store.handles.values():
                slide.close()


class ServerWorkspaceTests(unittest.TestCase):
    def test_connection_retries_then_disconnects(self):
        connection = ServerConnection(18769, 18770)
        self.addCleanup(connection.close)
        attempts = []
        connected = threading.Event()

        def preflight():
            attempts.append(1)
            if len(attempts) == 1:
                raise ConnectionError('Synthetic SSH timeout.')

        def tunnel():
            connection._set_status('connected', 'Connected to the synthetic server.')
            connected.set()
            connection._stop.wait(5)

        with patch.object(connection, '_preflight', side_effect=preflight), patch.object(connection, '_tunnel', side_effect=tunnel):
            connection.connect()
            connection.connect()
            self.assertTrue(connected.wait(5))
            self.assertEqual(len(attempts), 2)
            self.assertTrue(connection.status()['connected'])
            connection.disconnect()
            connection.close()
            self.assertFalse(connection.status()['connected'])

    def test_server_browse_import_and_agent_boundary(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fixture = ServerFixture(temp.name)
        self.addCleanup(fixture.close)
        client = fixture.local.test_client()
        headers = {'X-OpenMHS-Client': 'virtual-viewer'}
        state = client.get('/api/server-connection').json
        self.assertTrue(state['connected'])
        self.assertEqual(client.get('/api/health').json['storage_location'], 'local')
        self.assertEqual(client.get('/server/api/health').json['storage_location'], 'server')
        folders = client.get('/server/api/server-files').json['directories']
        shared = next(folder for folder in folders if folder.get('location') == 'Shared slides')
        files = client.get('/server/api/server-files', query_string={'location': shared['location']}).json['files']
        self.assertEqual([file['name'] for file in files], [fixture.source.name])
        response = client.post('/server/api/server-import', json={'location': shared['location'], 'path': files[0]['path']}, headers=headers)
        self.assertEqual(response.status_code, 202)
        for _ in range(100):
            job = client.get('/server/api/jobs/'+response.json['job_id']).json
            if job['status'] != 'indexing':
                break
            time.sleep(.02)
        self.assertEqual(job['status'], 'ready')
        sid = job['slide_id']
        self.assertEqual(Path(fixture.remote.store.meta(sid)['source_file']), fixture.source.resolve())
        self.assertEqual(client.get('/api/slides').json['slides'], [])
        self.assertEqual(client.get('/server/api/slides').json['slides'][0]['id'], sid)
        descriptor = client.get(f'/server/api/slides/{sid}/slide.dzi')
        self.assertEqual(descriptor.status_code, 200)
        self.assertIn(b'Width="600"', descriptor.data)
        tile = client.get(f'/server/api/slides/{sid}/slide_files/10/0_0.jpeg')
        self.assertEqual(tile.status_code, 200)
        self.assertTrue(tile.data.startswith(b'\xff\xd8'))
        agent = {'SERVER_PORT': '18768'}
        self.assertEqual(client.get('/server/api/server-files', environ_overrides=agent).status_code, 403)
        self.assertEqual(client.get(f'/server/api/slides/{sid}/overview.jpg', environ_overrides=agent).status_code, 403)
        metadata = client.get('/server/api/agent/slides', environ_overrides=agent).json
        self.assertEqual(metadata['slides'][0]['id'], sid)
        self.assertNotIn('source_file', metadata['slides'][0])
        self.assertEqual(client.get('/server/api/slides', headers={'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
        self.assertEqual(client.post('/server/api/upload', json={}, headers=headers).status_code, 403)
        self.assertIn(client.get('/server/api/../health').status_code, {400, 404})
        self.assertEqual(client.post('/api/server-connection', json={'action': 'disconnect'}, headers=headers).status_code, 200)
        self.assertEqual(client.get('/server/api/slides').status_code, 503)
        self.assertEqual(client.get('/api/slides').status_code, 200)


if __name__ == '__main__':
    unittest.main()
