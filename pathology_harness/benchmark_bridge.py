#!/usr/bin/env python3
"""Trusted loopback adapter for input-only benchmark predictions.

The bridge accepts stateless chat-completions requests from
``benchmark_sessions.py``, maps the selected Paseo model ID to the provider's
upstream model ID, and forwards one fresh request to an OpenAI-compatible
endpoint. It refuses tools, conversation history, streaming and redirects, and
never persists prompts, responses or credentials.
"""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def need(condition, message):
    if not condition:
        raise ValueError(message)


def loopback(host):
    return host in {"127.0.0.1", "::1", "localhost"}


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    need(isinstance(config, dict), "Bridge config must be a JSON object")
    host = config.get("host", "127.0.0.1")
    port = config.get("port", 8765)
    need(isinstance(host, str) and loopback(host), "Bridge must bind to loopback")
    need(type(port) is int and 0 < port < 65536, "Bridge port must be 1-65535")
    upstream = config.get("upstream")
    need(isinstance(upstream, str) and upstream, "Bridge config needs an upstream URL")
    url = urlsplit(upstream)
    need(
        url.hostname
        and not url.username
        and not url.password
        and not url.query
        and (url.scheme == "https" or (url.scheme == "http" and loopback(url.hostname))),
        "Bridge upstream must use HTTPS or loopback HTTP",
    )
    models = config.get("models")
    need(
        isinstance(models, dict) and models
        and all(isinstance(key, str) and key and isinstance(value, str) and value
                for key, value in models.items()),
        "Bridge models must map at least one model ID to an upstream model ID",
    )
    settings = {**config, "host": host, "port": port, "upstream": upstream, "models": models}
    for prefix in ("token", "client_token"):
        token_file = config.get(prefix + "_file")
        token_env = config.get(prefix + "_env")
        if token_file is not None:
            need(isinstance(token_file, str) and token_file, prefix + "_file must be a path string")
            token_file = str(Path(token_file).expanduser())
        if token_env is not None:
            need(isinstance(token_env, str) and token_env,
                 prefix + "_env must be an environment variable name")
        settings[prefix + "_file"] = token_file
        settings[prefix + "_env"] = token_env
    need(settings.get("client_token_file") or settings.get("client_token_env"),
         "Bridge must require a coordinator client token file or environment variable")
    return settings


def load_secret(config, prefix="token"):
    if config.get(prefix + "_file"):
        token = Path(config[prefix + "_file"]).read_text(encoding="utf-8").strip()
        need(token, prefix + " file is empty")
        return token
    if config.get(prefix + "_env"):
        token = os.environ.get(config[prefix + "_env"], "").strip()
        need(token, prefix + " environment variable is empty")
        return token
    return ""


def load_token(config):
    return load_secret(config, "token")


def authorize_client(config, authorization):
    expected = load_secret(config, "client_token")
    supplied = authorization or ""
    need(
        supplied.startswith("Bearer ")
        and hmac.compare_digest(supplied[len("Bearer "):].encode("utf-8"), expected.encode("utf-8")),
        "Unauthorized prediction bridge client",
    )


def upstream_endpoint(config):
    url = config["upstream"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    return url


def resolve_model(config, requested):
    need(isinstance(requested, str) and requested, "Request needs a model ID")
    models = config["models"]
    need(requested in models, "Requested model is not configured for this prediction bridge")
    return models[requested]


ALLOWED_FIELDS = {
    "model", "messages", "store", "stream", "temperature", "top_p",
    "max_tokens", "max_completion_tokens", "response_format", "seed", "stop",
    "presence_penalty", "frequency_penalty",
}


def validate_chat_payload(payload):
    need(isinstance(payload, dict), "Request body must be a JSON object")
    need(not ({"tools", "functions", "tool_choice", "function_call"} & set(payload)),
         "Prediction bridge does not permit tools or tool choice")
    need(set(payload) <= ALLOWED_FIELDS,
         "Prediction bridge rejects unknown, stateful or conversation-history fields")
    need(payload.get("stream") in (None, False), "Prediction bridge does not permit streaming")
    need(payload.get("store") in (None, False), "Prediction bridge does not permit stored requests")
    messages = payload.get("messages")
    need(isinstance(messages, list) and messages, "Request needs chat messages")
    need(
        len(messages) <= 2
        and all(isinstance(message, dict) and message.get("role") in {"system", "user"}
                for message in messages)
        and sum(message.get("role") == "user" for message in messages) == 1
        and all(message.get("role") == "system" for message in messages[:-1]),
        "Prediction bridge accepts only one fresh system/user prompt and no history",
    )
    need(isinstance(payload.get("model"), str) and payload["model"], "Request needs a model ID")


def prepare_request(config, payload):
    validate_chat_payload(payload)
    body = {**payload, "model": resolve_model(config, payload["model"]), "store": False, "stream": False}
    headers = {"Content-Type": "application/json", "User-Agent": "MicroWorld-Prediction-Bridge/1"}
    token = load_token(config)
    if token:
        headers["Authorization"] = "Bearer " + token
    return upstream_endpoint(config), body, headers


def proxy(config, payload, opener=None):
    url, body, headers = prepare_request(config, payload)
    request = Request(
        url,
        json.dumps(body, allow_nan=False).encode("utf-8"),
        headers,
        method="POST",
    )
    error = None
    try:
        with (opener or build_opener(NoRedirect)).open(request, timeout=180) as response:
            result = json.load(response)
    except HTTPError as exc:
        error = f"Upstream prediction endpoint returned HTTP {exc.code}"
        raise ValueError(error) from None
    except OSError:
        raise ValueError("Upstream prediction endpoint is unavailable") from None
    need(isinstance(result, dict), "Upstream prediction response must be a JSON object")
    need(isinstance(result.get("id"), str) and result["id"], "Upstream response needs an id")
    need(isinstance(result.get("model"), str), "Upstream response needs a model")
    result = {**result, "model": payload["model"]}
    return result


def handler(config, opener=None):
    class BridgeHandler(BaseHTTPRequestHandler):
        server_version = "MicroWorldPredictionBridge/1"

        def log_message(self, fmt, *args):
            sys.stderr.write("prediction-bridge: " + (fmt % args) + "\n")

        def send_json(self, status, value):
            data = json.dumps(value, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in {"/health", "/v1/health"}:
                self.send_json(200, {"status": "ok", "application": "microworld_prediction_bridge"})
            else:
                self.send_json(404, {"error": "Not found"})

        def do_POST(self):
            if self.path not in {"/v1/chat/completions", "/chat/completions"}:
                self.send_json(404, {"error": "Not found"})
                return
            try:
                authorize_client(config, self.headers.get("Authorization"))
                length = int(self.headers.get("Content-Length", "0"))
                need(0 < length <= 100 * 1024 * 1024, "Invalid request size")
                payload = json.loads(self.rfile.read(length))
                result = proxy(config, payload, opener=opener)
            except (ValueError, json.JSONDecodeError) as exc:
                status = 401 if "Unauthorized" in str(exc) else 400
                self.send_json(status, {"error": str(exc)})
                return
            except Exception:
                self.send_json(500, {"error": "Prediction bridge failed"})
                return
            self.send_json(200, result)

    return BridgeHandler


def serve(config, *, port=None, opener=None):
    host = config["host"]
    server = ThreadingHTTPServer((host, config["port"] if port is None else port),
                                 handler(config, opener=opener))
    server.daemon_threads = True
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Private JSON bridge configuration")
    parser.add_argument("--port", type=int, help="Override the configured loopback port")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        server = serve(config, port=args.port)
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")
    host, port = server.server_address[:2]
    print(json.dumps({"status": "listening", "host": host, "port": port,
                      "endpoint": f"http://{host}:{port}/v1/chat/completions"}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
