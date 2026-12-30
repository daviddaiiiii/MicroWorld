"""Own a private SSH connection to the registered OpenMHS viewer deployment."""
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

from settings import server_alias


REMOTE_BROWSER_PORT = 8767
REMOTE_AGENT_PORT = 8771
REMOTE_ANALYSIS_PORT = 8772
ANALYSIS_ROUTE = re.compile(r'(?:agent/)?slides/[a-f0-9]{64}/analysis(?:/[A-Za-z0-9_-]{1,100}/(?:overlay|report|result))?$')

PREFLIGHT = '''import json, urllib.request
from pathlib import Path
registered = Path.home() / '.config/openmhs/viewer.json'
if not registered.is_file():
    print(json.dumps({'registered': False}))
    raise SystemExit(0)
config = json.loads(registered.read_text())
result = {'registered': config.get('execution_mode') == 'server' and
          bool(config.get('server_workspace')) and
          bool(config.get('storage_path') or config.get('server_workspace'))}
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for name, port in [('browser', 8767), ('agent', 8771)]:
    try:
        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=5) as response:
            health = json.load(response)
        result[name] = (health.get('status') == 'ready' and
                        health.get('deployment_mode') == 'server' and
                        health.get('storage_location') == 'server' and
                        health.get('source_kind') == 'virtual_slide' and
                        health.get('hardware_control') is False)
    except Exception:
        result[name] = False
print(json.dumps(result))
'''


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def ssh_error(stderr):
    detail = stderr.lower()
    if 'timed out' in detail:
        return 'GPU server SSH connection timed out. Check the network and server availability.'
    if 'no route' in detail or 'connection refused' in detail:
        return 'GPU server SSH connection unavailable. Check the network and server availability.'
    if 'permission denied' in detail or 'authentication failed' in detail:
        return 'GPU server SSH authentication failed. Check the configured SSH account and key.'
    if 'host key verification failed' in detail:
        return 'GPU server SSH host verification failed. Check the trusted host key.'
    if 'could not resolve hostname' in detail:
        return 'The configured SSH host alias could not be resolved. Ask which server to use.'
    if 'address already in use' in detail or 'could not request local forwarding' in detail:
        return 'The private GPU server forwarding ports are already in use.'
    return 'GPU server SSH connection ended unexpectedly.'


class ServerConnection:
    def __init__(self, browser_port, agent_port, analysis_port=None):
        self.alias = server_alias()
        self.browser_port = browser_port
        self.agent_port = agent_port
        self.analysis_port = analysis_port
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._process = None
        self._state = 'disconnected'
        self._message = 'Connect to the GPU server to browse its slides.'

    def status(self):
        with self._lock:
            return {'state': self._state, 'message': self._message,
                    'connected': self._state == 'connected'}

    def _set_status(self, state, message):
        with self._lock:
            if not self._stop.is_set():
                self._state, self._message = state, message

    def connect(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.status()
            self._stop.clear()
            self._set_status('connecting', 'Checking the registered GPU server…')
            self._thread = threading.Thread(target=self._supervise, daemon=True)
            self._thread.start()
            return self.status()

    def disconnect(self):
        with self._lock:
            self._stop.set()
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
            self._state = 'disconnected'
            self._message = 'GPU server disconnected. Connect again to browse its slides.'
            return self.status()

    def close(self):
        self.disconnect()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _spawn(self, arguments, **kwargs):
        command = ['/usr/bin/ssh', '-T', '-x', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=45',
                   '-o', 'ConnectionAttempts=1', '-o', 'ServerAliveInterval=10',
                   '-o', 'ServerAliveCountMax=3', *arguments]
        with self._lock:
            if self._stop.is_set():
                raise ConnectionError('GPU server disconnected.')
            self._process = subprocess.Popen(command, **kwargs)
            return self._process

    def _finish_process(self, process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None and not stream.closed:
                stream.close()
        with self._lock:
            if self._process is process:
                self._process = None

    def _preflight(self):
        process = self._spawn([self.alias, 'python3', '-'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            try:
                stdout, stderr = process.communicate(PREFLIGHT, timeout=75)
            except subprocess.TimeoutExpired:
                raise ConnectionError('GPU server SSH connection timed out.') from None
            if process.returncode:
                raise ConnectionError(ssh_error(stderr))
            try:
                result = json.loads(stdout)
            except (ValueError, TypeError):
                raise ConnectionError('Could not read the registered OpenMHS viewer deployment.') from None
            if not isinstance(result, dict) or not result.get('registered'):
                raise ConnectionError('The GPU server has no registered OpenMHS viewer deployment.')
            if not result.get('browser') or not result.get('agent'):
                raise ConnectionError('The registered OpenMHS viewer service is not ready on the GPU server.')
        finally:
            self._finish_process(process)

    def _healthy(self, port):
        try:
            with HTTP.open(f'http://127.0.0.1:{port}/api/health', timeout=15) as response:
                health = json.load(response)
            return (isinstance(health, dict) and health.get('status') == 'ready' and health.get('deployment_mode') == 'server' and
                    health.get('storage_location') == 'server' and
                    health.get('source_kind') == 'virtual_slide' and health.get('hardware_control') is False)
        except (OSError, ValueError):
            return False

    def _tunnel(self):
        forwards = ['-L', f'127.0.0.1:{self.browser_port}:127.0.0.1:{REMOTE_BROWSER_PORT}',
                    '-L', f'127.0.0.1:{self.agent_port}:127.0.0.1:{REMOTE_AGENT_PORT}']
        if self.analysis_port is not None:
            forwards.extend(['-L', f'127.0.0.1:{self.analysis_port}:127.0.0.1:{REMOTE_ANALYSIS_PORT}'])
        process = self._spawn(['-N', '-o', 'ExitOnForwardFailure=yes', *forwards, self.alias],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 120
            failures = 0
            connected = False
            while not self._stop.is_set():
                if process.poll() is not None:
                    raise ConnectionError(ssh_error(process.stderr.read()))
                if self._healthy(self.browser_port) and self._healthy(self.agent_port):
                    connected = True
                    failures = 0
                    self._set_status('connected', 'Connected to the GPU server. Slides stay on the server.')
                elif connected:
                    failures += 1
                    if failures >= 4:
                        raise ConnectionError('GPU server viewer stopped responding.')
                elif time.monotonic() >= deadline:
                    raise ConnectionError('The GPU server forwarding connection did not become ready.')
                self._stop.wait(12 if connected else 1)
        finally:
            self._finish_process(process)

    def _supervise(self):
        delay = 2
        while not self._stop.is_set():
            try:
                self._preflight()
                self._set_status('connecting', 'Opening the private viewer and agent connection…')
                self._tunnel()
            except (OSError, ConnectionError) as exc:
                message = str(exc) if isinstance(exc, ConnectionError) else 'Could not start the private GPU server connection.'
                self._set_status('reconnecting', message + ' Retrying automatically.')
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, 30)

    def forward(self, route, method, query='', body=None, *, agent=False):
        if not self.status()['connected']:
            raise ConnectionError('GPU server is not connected.')
        port = self.agent_port if agent else self.browser_port
        if self.analysis_port is not None and ANALYSIS_ROUTE.fullmatch(route):
            if method != 'GET' or (agent and not route.startswith('agent/')):
                raise ConnectionError('Only the restricted pathology results endpoint is available to the agent.')
            port = self.analysis_port
        url = f'http://127.0.0.1:{port}/api/{quote(route, safe="/")}'
        if query:
            url += '?' + query
        headers = {'X-OpenMHS-Client': 'virtual-viewer'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            response = HTTP.open(request, timeout=65)
        except urllib.error.HTTPError as error:
            response = error
        except OSError:
            raise ConnectionError('GPU server viewer connection interrupted.') from None
        with response:
            if 300 <= response.status < 400:
                raise ConnectionError('GPU server viewer returned an unexpected redirect.')
            allowed = {'content-type', 'x-region-metadata', 'cache-control', 'etag'}
            try:
                payload = response.read()
            except OSError:
                raise ConnectionError('GPU server viewer connection interrupted.') from None
            return response.status, {k: v for k, v in response.headers.items() if k.lower() in allowed}, payload
