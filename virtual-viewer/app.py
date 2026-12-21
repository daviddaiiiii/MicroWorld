"""Loopback-only HTTP service. Run python app.py --help for local commands."""
import argparse
import hashlib
import json
import os
import shutil
import signal
import threading
import uuid
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_from_directory, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

from store import Store, now
from memory import AgentMemory
from analysis_status import cases, result_file
from server_connection import ServerConnection

BASE = Path(__file__).resolve().parent
from settings import SETTINGS as LOCAL_SETTINGS, SERVER_MODE, local_viewer_port
DEFAULT_DATA = Path(os.environ.get('MICROWORLD_VIRTUAL_DATA', LOCAL_SETTINGS.get('data_dir', str(BASE / 'data'))))
SUPPORTED_SLIDE_SUFFIXES = {'.tif', '.tiff', '.svs', '.ndpi', '.scn', '.vms', '.vmu', '.bif', '.png', '.jpg', '.jpeg'}
MAX_SERVER_LISTING = 500


def create_app(root=DEFAULT_DATA, *, agent_port=None, server_connection=None,
               server_mode=None, server_settings=None):
    app = Flask(__name__, static_folder=str(BASE / 'static'))
    deployment_mode = SERVER_MODE if server_mode is None else server_mode
    deployment_settings = LOCAL_SETTINGS if server_settings is None else server_settings
    app.config['VIRTUAL_SERVER_MODE'] = deployment_mode
    app.config['VIRTUAL_SERVER_SETTINGS'] = deployment_settings
    restricted_port = str(agent_port if agent_port is not None else deployment_settings.get('agent_port', 8771))
    app.config['MAX_CONTENT_LENGTH'] = 20 * 1024**3
    store = Store(root)
    workspace_id = hashlib.sha256(os.fsencode(store.root)).hexdigest()
    app.store = store
    memory = AgentMemory(store)
    preview_slots = threading.BoundedSemaphore(2)
    app.memory = memory
    jobs = {}

    def server_storage_roots():
        if not app.config['VIRTUAL_SERVER_MODE']:
            raise FileNotFoundError('Server-side file browsing is available only in server mode')
        settings = app.config['VIRTUAL_SERVER_SETTINGS']
        configured = settings.get('storage_path') or settings.get('server_workspace')
        if not configured:
            raise ValueError('Server storage is not configured')
        configured_roots = [configured, *settings.get('additional_storage_roots', [])]
        roots = []
        for value in configured_roots:
            try:
                path = Path(value).expanduser().resolve(strict=True)
            except FileNotFoundError:
                raise ValueError('A configured server storage root is unavailable') from None
            if not path.is_dir():
                raise ValueError('A configured server storage root is not a directory')
            if path not in roots:
                roots.append(path)
        return roots[0], tuple(roots)

    def is_in_storage_roots(path, roots):
        return any(path.is_relative_to(root) for root in roots)

    def resolve_server_path(relative, *, location='', require_file=None):
        if not isinstance(relative, str) or len(relative) > 4096:
            raise ValueError('Choose a path inside server storage')
        root_path, allowed_roots = server_storage_roots()
        if location:
            folders = app.config['VIRTUAL_SERVER_SETTINGS'].get('picker_folders', {})
            if not isinstance(location, str) or location not in folders:
                raise ValueError('Unknown shared folder')
            root_path = Path(folders[location]).resolve(strict=True)
            allowed_roots = (root_path,)
        candidate = Path(relative)
        if candidate.is_absolute() or any(part == '..' for part in candidate.parts):
            raise ValueError('Path must stay inside server storage')
        try:
            resolved = (root_path / candidate).resolve(strict=True)
        except FileNotFoundError:
            raise FileNotFoundError('Server item not found') from None
        if not is_in_storage_roots(resolved, allowed_roots):
            raise ValueError('Path must stay inside server storage')
        if require_file is True and not resolved.is_file():
            raise ValueError('Selected server item is not a file')
        if require_file is False and not resolved.is_dir():
            raise ValueError('Selected server item is not a directory')
        return allowed_roots, resolved

    def start_index_job(source, name, provenance):
        jid = uuid.uuid4().hex
        jobs[jid] = {'status': 'indexing', 'name': name}

        def index_upload():
            try:
                meta = store.ingest(source, name=name, provenance=provenance, adopt=True)
                jobs[jid] = {'status': 'ready', 'slide_id': meta['id']}
            except Exception as exc:
                message = str(exc).replace(str(source), name)
                jobs[jid] = {'status': 'failed', 'error': message}

        threading.Thread(target=index_upload, daemon=True).start()
        return jid

    @app.before_request
    def local_only():
        # The second listener is the restricted agent gateway. Original-image,
        # human UI, annotations and source-path endpoints are not mounted there.
        if str(request.environ.get('SERVER_PORT')) == restricted_port:
            if not (request.path.startswith(('/api/agent/', '/server/api/agent/')) or
                    request.path in {'/api/health', '/server/api/health'}):
                return jsonify(error='Agent access is limited to captured memory'), 403
        host = urlsplit('http://' + request.host).hostname
        if host not in {'localhost', '127.0.0.1', '::1'}:
            return jsonify(error='Local access only'), 403
        origin = request.headers.get('Origin')
        if origin and origin != request.host_url.rstrip('/'):
            return jsonify(error='Cross-origin access is disabled'), 403
        # A user can follow a link to the public viewer shell from another site.
        # The document contains no slide pixels or records. All API and image
        # requests remain subject to the same-origin checks.
        viewer_navigation = (request.method == 'GET' and request.path == '/' and
                             request.headers.get('Sec-Fetch-Mode') == 'navigate' and
                             request.headers.get('Sec-Fetch-Dest') == 'document')
        if request.headers.get('Sec-Fetch-Site') == 'cross-site' and not viewer_navigation:
            return jsonify(error='Cross-site access is disabled'), 403
        if request.method == 'POST' and request.headers.get('X-OpenMHS-Client') != 'virtual-viewer':
            return jsonify(error='Missing local client header'), 403

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            return jsonify(error=exc.description), exc.code
        code = 403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, FileNotFoundError) else 400 if isinstance(exc, (ValueError, KeyError, TypeError)) else 500
        app.logger.info('Request failed: %s', type(exc).__name__)
        return jsonify(error=str(exc) if code != 500 else 'Could not complete the request; check the local service log.'), code

    @app.get('/')
    def index():
        return send_from_directory(BASE / 'static', 'index.html')

    @app.get('/vendor/<path:name>')
    def vendor(name):
        return send_from_directory(BASE / 'node_modules/openseadragon/build/openseadragon', name)

    @app.get('/theme/microworld.css')
    def theme():
        return send_from_directory(BASE.parent / 'Resources', 'microworld.css')

    @app.get('/theme/icon.png')
    def icon():
        return send_from_directory(BASE.parent / 'Resources', 'MicroWorld-web.png')

    @app.route('/api/server-connection', methods=['GET', 'POST'])
    def connection_status():
        if server_connection is None:
            return jsonify(connected=False, state='disconnected', message='GPU server connection is unavailable in this viewer.'), 503
        if request.method == 'GET':
            return jsonify(server_connection.status())
        data = request.get_json(silent=True)
        action = data.get('action') if isinstance(data, dict) else None
        if action == 'connect':
            return jsonify(server_connection.connect())
        if action == 'disconnect':
            return jsonify(server_connection.disconnect())
        raise ValueError('Choose connect or disconnect')

    @app.route('/server/api/<path:route>', methods=['GET', 'POST'])
    def server_proxy(route):
        if server_connection is None:
            return jsonify(error='GPU server connection is unavailable.'), 503
        parts = route.split('/')
        if any(part in {'', '.', '..'} for part in parts):
            raise ValueError('Invalid server API path')
        agent_request = parts[0] == 'agent' or str(request.environ.get('SERVER_PORT')) == restricted_port
        if request.method == 'POST':
            permitted = (parts[0] == 'agent' or route == 'server-import' or
                         (parts[0] == 'slides' and len(parts) == 3 and parts[2] in {'activate', 'region'}) or
                         (parts[0] == 'slides' and len(parts) == 4 and parts[2] in {'viewport', 'selection'} and parts[3] == 'user'))
            if not permitted or not request.is_json:
                raise PermissionError('This server operation is not available through MicroWorld.')
            request.max_content_length = 1024 ** 2
            body = request.get_data()
        else:
            permitted = (route in {'health', 'server-files'} or
                         parts[0] in {'agent', 'slides', 'prompts', 'jobs'})
            if not permitted:
                raise PermissionError('This server endpoint is not available through MicroWorld.')
            body = None
        try:
            code, headers, payload = server_connection.forward(route, request.method,
                                                               request.query_string.decode('ascii'), body,
                                                               agent=agent_request)
        except ConnectionError as exc:
            return jsonify(error=str(exc)), 503
        return Response(payload, status=code, headers=headers)

    @app.get('/api/slides')
    def slides():
        return jsonify(slides=store.catalog(), **store.state())

    def agent_metadata(meta):
        return {key: meta[key] for key in ('id','sha256','name','width','height','mpp','source_kind')}

    def agent_prompt(record):
        return {key: record[key] for key in ('id','slide_id','actor','bounds_level0','selection_cleared','created_at') if key in record}

    @app.get('/api/agent/slides')
    def agent_slides():
        return jsonify(slides=[agent_metadata(m) for m in store.catalog()], **store.state())

    @app.get('/api/agent/slides/<sid>')
    def agent_meta(sid):
        return jsonify(agent_metadata(store.meta(sid)))

    @app.get('/api/agent/prompts/latest')
    def agent_latest():
        return jsonify(agent_prompt(store.latest()))

    @app.get('/api/agent/prompts/<pid>')
    def agent_saved_prompt(pid):
        return jsonify(agent_prompt(store.prompt(pid)))

    @app.get('/api/agent/slides/<sid>/history')
    def agent_history(sid):
        return jsonify(prompts=[agent_prompt(p) for p in store.history(sid)])

    @app.get('/api/agent/slides/<sid>/analysis')
    def agent_analysis(sid):
        from store import read_json
        session=memory.session(sid);data=cases(store,sid)
        data['cases']=[{k:v for k,v in record.items() if not k.endswith('_url')}
                       for record in data['cases']
                       if read_json(store.root/'runs'/record['run_id']/'source_record.json',{}).get('memory_session_id')==session['id']]
        return jsonify(data)

    @app.route('/api/agent/slides/<sid>/memory', methods=['GET','POST'])
    def agent_memory(sid):
        if request.method == 'POST':
            data=request.get_json()
            return jsonify(memory.configure(sid, data.get('objective'), data.get('mpp'), data.get('provenance')))
        return jsonify(memory.status(sid))

    @app.post('/api/agent/slides/<sid>/memory/clear')
    def agent_memory_clear(sid):
        return jsonify(memory.clear(sid))

    @app.post('/api/agent/slides/<sid>/move')
    def agent_move(sid):
        data=request.get_json()
        return jsonify(memory.move(sid, data.get('center'), data.get('seed')))

    @app.post('/api/agent/slides/<sid>/capture')
    def agent_capture(sid):
        return jsonify(memory.capture(sid))

    @app.get('/api/agent/slides/<sid>/captures/<cid>.png')
    def agent_capture_image(sid,cid):
        return send_file(memory.capture_file(sid,cid),mimetype='image/png')

    @app.get('/api/agent/slides/<sid>/mosaic.jpg')
    def agent_mosaic(sid):
        from store import jpeg
        if not preview_slots.acquire(blocking=False):
            return jsonify(error='Preview renderer is busy'), 503, {'Retry-After': '3'}
        try:
            image=memory.mosaic(sid,fit=request.args.get('fit','slide'))
        finally:
            preview_slots.release()
        return Response(jpeg(image),mimetype='image/jpeg',
                        headers={'X-Memory-View':json.dumps(image.info['memory_view'])})

    @app.post('/api/agent/slides/<sid>/region')
    def agent_region(sid):
        from store import jpeg
        data=request.get_json();bounds=store.bounds(sid,data['bounds'])
        if data.get('mpp') is not None:im,receipt=memory.compose(sid,bounds,data['mpp'])
        else:im,receipt=memory.preview(sid,bounds,data.get('max_size',1600))
        return Response(jpeg(im),mimetype='image/jpeg',headers={'X-Region-Metadata':json.dumps({k:v for k,v in receipt.items() if k!='captures'})})

    @app.post('/api/agent/slides/<sid>/scan')
    def agent_scan(sid):
        data=request.get_json()
        return jsonify(memory.plan(sid,**data))

    @app.post('/api/agent/slides/<sid>/scan/<action>')
    def agent_scan_action(sid,action):
        return jsonify(memory.control(sid,action))

    @app.post('/api/agent/slides/<sid>/selection')
    def agent_memory_prompt(sid):
        from store import jpeg, digest
        data=request.get_json()
        if set(data)-{'bounds'}:
            raise PermissionError('Agent selections are acquisition geometry only; pathology results require verified model inference')
        session=memory.session(sid);bounds=store.bounds(sid,data['bounds'])
        image,receipt=memory.preview(sid,bounds)
        pid=uuid.uuid4().hex;folder=store.root/'prompts'/pid;folder.mkdir()
        (folder/'roi.jpg').write_bytes(jpeg(image))
        (folder/'overview.jpg').write_bytes(jpeg(memory.mosaic(sid)))
        record=dict(id=pid,slide_id=sid,actor='agent',source_kind='virtual_slide',
                    bounds_level0=bounds,selection_cleared=False,created_at=now(),
                    image_sha256=digest(folder/'roi.jpg'),memory_session_id=session['id'],
                    artifact_role='acquisition_input',pathology_result_allowed=False,note='Acquisition region; not a pathology result')
        from store import write_json
        write_json(folder/'prompt.json',record)
        return jsonify(agent_prompt(record))

    @app.get('/api/slides/<sid>')
    def metadata(sid):
        return jsonify(store.meta(sid))

    @app.post('/api/slides/<sid>/activate')
    def activate(sid):
        state = store.activate(sid)
        if app.config['VIRTUAL_SERVER_MODE']: store.warm_overview(sid)
        return jsonify(state)

    @app.get('/api/slides/<sid>/overview.jpg')
    def overview(sid):
        store.meta(sid)
        return send_from_directory(store.slide_dir(sid), 'overview.jpg')

    @app.get('/api/slides/<sid>/slide.dzi')
    def dzi(sid):
        return Response(store.dzi(sid), mimetype='application/xml')

    @app.get('/api/slides/<sid>/slide_files/<int:level>/<int:col>_<int:row>.jpeg')
    def tile(sid, level, col, row):
        return Response(store.tile(sid, level, col, row), mimetype='image/jpeg',
                        headers={'Cache-Control': 'private, max-age=86400'})

    @app.post('/api/slides/<sid>/region')
    def region(sid):
        data = request.get_json()
        image, info = store.region(sid, data['bounds'], data.get('max_size', 1600))
        return Response(image, mimetype='image/jpeg', headers={'X-Region-Metadata': json.dumps(info)})

    @app.route('/api/slides/<sid>/viewport/<actor>', methods=['GET', 'POST'])
    def viewport(sid, actor):
        return jsonify(store.viewport(sid, actor, request.get_json()['bounds'] if request.method == 'POST' else None))

    @app.post('/api/slides/<sid>/selection/<actor>')
    def selection(sid, actor):
        data = request.get_json()
        return jsonify(store.freeze(sid, data.get('bounds'), actor, data.get('note', '')))

    @app.get('/api/prompts/latest')
    def latest():
        return jsonify(store.latest())

    @app.get('/api/prompts/<pid>')
    def prompt(pid):
        return jsonify(store.prompt(pid))

    @app.get('/api/prompts/<pid>/<image>.jpg')
    def prompt_image(pid, image):
        store.prompt(pid)
        if image not in {'roi', 'overview'}:
            raise ValueError('Unknown prompt image')
        return send_from_directory(store.root / 'prompts' / pid, image + '.jpg')

    @app.get('/api/slides/<sid>/history')
    def history(sid):
        return jsonify(prompts=store.history(sid))

    @app.get('/api/slides/<sid>/annotations')
    def annotations(sid):
        return jsonify(store.annotations(sid))

    @app.get('/api/server-files')
    def server_files():
        location = request.args.get('location', '')
        allowed_roots, folder = resolve_server_path(request.args.get('path', ''), location=location, require_file=False)
        current = request.args.get('path', '')
        current_path = Path(current)
        query = request.args.get('q', '').strip().casefold()[:200]
        directories, files = [], []
        if not current and not location:
            for label in app.config['VIRTUAL_SERVER_SETTINGS'].get('picker_folders', {}):
                if query in label.casefold():
                    directories.append({'name': label, 'path': '', 'location': label})
        truncated = False
        with os.scandir(folder) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name.casefold())
        for entry in ordered:
            if entry.name.startswith('.'):
                continue
            if query and query not in entry.name.casefold():
                continue
            try:
                resolved = (folder / entry.name).resolve(strict=True)
                if not is_in_storage_roots(resolved, allowed_roots):
                    continue
                relative = (current_path / entry.name).as_posix()
                if resolved.is_dir():
                    directories.append({'name': entry.name, 'path': relative})
                elif resolved.is_file() and Path(entry.name).suffix.lower() in SUPPORTED_SLIDE_SUFFIXES:
                    if len(files) >= MAX_SERVER_LISTING:
                        truncated = True
                        continue
                    stat = resolved.stat()
                    files.append({'name': entry.name, 'path': relative, 'size': stat.st_size})
            except (OSError, RuntimeError):
                continue
        return jsonify(root_label='Server storage', path=current,
                       directories=directories, files=files, truncated=truncated)

    @app.post('/api/server-import')
    def server_import():
        data = request.get_json(silent=True) or {}
        location = data.get('location', '')
        _, source = resolve_server_path(data.get('path'), location=location, require_file=True)
        name = source.name
        if source.suffix.lower() not in SUPPORTED_SLIDE_SUFFIXES:
            raise ValueError('Unsupported slide format. Choose a single-file WSI, JPEG, or PNG.')
        for field, limit in (('source_url', 2048), ('citation', 4000), ('license', 4000)):
            if field in data and (not isinstance(data[field], str) or len(data[field]) > limit):
                raise ValueError('Invalid source metadata: ' + field)
        relative = Path(data.get('path')).as_posix()
        provenance = dict(source_url=data.get('source_url', ''),
                          citation=data.get('citation', ''), license=data.get('license', 'unknown'),
                          purpose='development_reference', import_method='server_file_picker',
                          server_relative_path=relative, received_at=now())
        if location:
            provenance['server_location'] = location
        jid = start_index_job(source, name, provenance)
        return jsonify(job_id=jid), 202

    @app.post('/api/upload')
    def upload():
        if 'file' not in request.files:
            raise ValueError('Choose a slide file')
        file = request.files['file']
        name = Path(file.filename or 'slide').name
        if Path(name).suffix.lower() not in SUPPORTED_SLIDE_SUFFIXES:
            raise ValueError('Unsupported extension or multi-file format; import a single-file WSI, JPEG, or PNG.')
        if shutil.disk_usage(store.root).free < (request.content_length or 0) * 2 + 1024**3:
            raise ValueError('Insufficient free disk space for this upload')
        jid = uuid.uuid4().hex
        folder = store.root / 'incoming' / jid
        folder.mkdir()
        path = folder / name
        file.save(path)
        provenance = dict(source_url=request.form.get('source_url', ''),
                          citation=request.form.get('citation', ''), license=request.form.get('license', 'unknown'),
                          purpose='development_reference', received_at=now())
        jobs[jid] = {'status': 'indexing', 'name': name}

        def index_upload():
            try:
                meta = store.ingest(path, name=name, provenance=provenance, adopt=True)
                jobs[jid] = {'status': 'ready', 'slide_id': meta['id']}
            except Exception as exc:
                message = str(exc).replace(str(path), name)
                jobs[jid] = {'status': 'failed', 'error': message}
        threading.Thread(target=index_upload, daemon=True).start()
        return jsonify(job_id=jid), 202

    @app.get('/api/slides/<sid>/analysis')
    def analysis(sid):
        return jsonify(cases(store,sid))

    @app.get('/api/slides/<sid>/analysis/<rid>/<kind>')
    def analysis_result(sid,rid,kind):
        return send_file(result_file(store,sid,rid,kind),
                         mimetype='text/plain' if kind=='report' else None,
                         max_age=0,conditional=False)

    @app.get('/api/jobs/<jid>')
    def job(jid):
        if jid not in jobs:
            raise FileNotFoundError('Job not found (service may have restarted); check the slide library')
        return jsonify(jobs[jid])

    @app.get('/api/health')
    def health():
        return jsonify(application='microworld_virtual_viewer', status='ready', source_kind='virtual_slide', hardware_control=False,
                       workspace_id=workspace_id,
                       server_connection_available=server_connection is not None,
                       pathology_reporting='requires_verified_run', deployment_mode='server' if app.config['VIRTUAL_SERVER_MODE'] else 'local',
                       storage_location='server' if app.config['VIRTUAL_SERVER_MODE'] else 'local',
                       cache_bytes=store.cache_bytes, cache_limit=store.cache_limit)
    return app


def serve_local(root, port, open_browser=False):
    if not 1 <= port <= 65531:
        raise ValueError('Viewer port must leave room for its agent and GPU server forwards')
    agent_port = port + 1
    connection = ServerConnection(port + 2, port + 3, port + 4)
    app = create_app(root, agent_port=agent_port, server_connection=connection)

    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    original_handler = signal.signal(signal.SIGTERM, interrupt)
    try:
        with make_server('127.0.0.1', port, app, threaded=True) as browser:
            with make_server('127.0.0.1', agent_port, app, threaded=True) as agent:
                agent_thread = threading.Thread(target=agent.serve_forever, daemon=True)
                agent_thread.start()
                url = f'http://127.0.0.1:{port}/'
                print(f'MicroWorld Virtual Viewer: {url}', flush=True)
                print(f'Restricted agent API: http://127.0.0.1:{agent_port}/', flush=True)
                try:
                    if open_browser:
                        webbrowser.open(url)
                    browser.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    agent.shutdown()
                    agent_thread.join()
    finally:
        connection.close()
        signal.signal(signal.SIGTERM, original_handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DEFAULT_DATA)
    sub = parser.add_subparsers(dest='command', required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--port', type=int, default=local_viewer_port())
    serve.add_argument('--open-browser', action='store_true')
    imp = sub.add_parser('import')
    imp.add_argument('path', type=Path)
    imp.add_argument('--adopt', action='store_true', help='Retain this existing dedicated local file without copying it')
    imp.add_argument('--provenance', type=Path)
    imp.add_argument('--annotations', type=Path)
    args = parser.parse_args()
    if args.command == 'serve':
        serve_local(args.data_dir, args.port, args.open_browser)
    else:
        store = Store(args.data_dir)
        meta = store.ingest(args.path, adopt=args.adopt,
                            provenance=json.loads(args.provenance.read_text()) if args.provenance else {})
        if args.annotations:
            store.import_asap(meta['id'], args.annotations)
        store.activate(meta['id'])
        print(json.dumps({'slide_id': meta['id'], 'width': meta['width'], 'height': meta['height'], 'mpp': meta['mpp']}))


if __name__ == '__main__':
    main()
