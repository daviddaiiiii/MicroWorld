"""Private, read-only verification and publication service for server pathology results."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit

from analysis_status import cases, result_file
from settings import SETTINGS
from slide_records import SlideRecords, read_json

PORT = 8772
STATUS = re.compile(r'/api/(agent/)?slides/([a-f0-9]{64})/analysis')
ARTIFACT = re.compile(r'/api/slides/([a-f0-9]{64})/analysis/([A-Za-z0-9_-]{1,100})/(overlay|report|result)')


def status(records, sid, agent=False):
    data = cases(records, sid)
    if agent:
        pointer = read_json(records.root / 'memory' / sid / 'current.json', {})
        session_id = pointer.get('id')
        data['cases'] = [{key: value for key, value in record.items() if not key.endswith('_url')}
                         for record in data['cases'] if session_id and read_json(
                             records.root / 'runs' / record['run_id'] / 'source_record.json', {}).get('memory_session_id') == session_id]
    return data


def application(records, release):
    class Handler(BaseHTTPRequestHandler):
        def json(self, code, value):
            content = json.dumps(value, allow_nan=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            host = urlsplit('http://' + self.headers.get('Host', '')).hostname
            if host not in {'localhost', '127.0.0.1', '::1'} or self.headers.get('Origin'):
                self.json(403, {'error': 'Private local results service'})
                return
            path = urlsplit(self.path).path
            try:
                if path == '/api/health':
                    self.json(200, {'status': 'ready', 'application': 'microworld_pathology_results', 'release': release})
                    return
                match = STATUS.fullmatch(path)
                if match:
                    self.json(200, status(records, match[2], bool(match[1])))
                    return
                match = ARTIFACT.fullmatch(path)
                if match:
                    asset = result_file(records, *match.groups())
                    with asset.open('rb') as content:
                        self.send_response(200)
                        self.send_header('Content-Type', mimetypes.guess_type(asset.name)[0] or 'application/octet-stream')
                        self.send_header('Content-Length', str(asset.stat().st_size))
                        self.end_headers()
                        shutil.copyfileobj(content, self.wfile)
                    return
                self.json(403, {'error': 'Only verified pathology results are available'})
            except FileNotFoundError:
                self.json(404, {'error': 'Result or slide not found'})
            except (ValueError, KeyError, TypeError, OSError):
                self.json(400, {'error': 'Result provenance could not be verified'})

        def log_message(self, format, *args):
            # Do not log slide digests or other per-request metadata.
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--release', required=True)
    args = parser.parse_args()
    if SETTINGS.get('execution_mode') != 'server':
        raise ValueError('The private analysis service requires a registered server deployment')
    records = SlideRecords(SETTINGS['data_dir'])
    with ThreadingHTTPServer(('127.0.0.1', args.port), application(records, args.release)) as service:
        service.serve_forever()


if __name__ == '__main__':
    main()
