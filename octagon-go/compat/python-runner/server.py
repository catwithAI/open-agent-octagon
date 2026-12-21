"""Local Unix-socket scorer bridge. Launch per scoring job in a bounded worker.

Paths are supplied by the trusted worker, never forwarded directly from public
HTTP requests. Production cgroup isolation is the launcher's responsibility.
"""
import argparse
import contextlib
import importlib.util
import inspect
import json
import os
from pathlib import Path
import socket
import sys

MAX_FRAME = 1024 * 1024
MAX_INPUT = 32 * 1024 * 1024


def load_json(path):
    path = Path(path)
    with path.open('rb') as f:
        data = f.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise ValueError('input_limit_exceeded')
    return json.loads(data)


def evaluate(params):
    manifest = load_json(params['manifest_path'])
    if manifest.get('version') != 1:
        raise ValueError('unsupported_manifest_version')
    scorer = Path(manifest['scorer_path']).resolve(strict=True)
    attempt = Path(manifest['attempt_dir']).resolve(strict=True)
    task = load_json(manifest['task_path'])
    spec = importlib.util.spec_from_file_location('octagon_env_scorer', scorer)
    module = importlib.util.module_from_spec(spec)
    # Scorer print output must never corrupt the JSON-RPC transport.
    with contextlib.redirect_stdout(sys.stderr):
        spec.loader.exec_module(module)
        trace = []
        trace_path = attempt / 'trace.jsonl'
        if trace_path.exists():
            with trace_path.open('rb') as f:
                data = f.read(MAX_INPUT + 1)
            if len(data) > MAX_INPUT:
                raise ValueError('input_limit_exceeded')
            trace = [json.loads(line) for line in data.splitlines() if line.strip()]
        state_path = attempt / 'final_state.json'
        kwargs = dict(attempt_id=manifest['attempt_id'], task=task,
                      env_db=attempt / 'env.db', trace=trace,
                      final_state=load_json(state_path) if state_path.exists() else {})
        sig = inspect.signature(module.score)
        if not any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        scores = module.score(**kwargs)
    if not isinstance(scores, list):
        raise ValueError('invalid_scores')
    for score in scores:
        if not isinstance(score, dict) or not isinstance(score.get('dimension'), str):
            raise ValueError('invalid_score_dimension')
        if type(score.get('value')) not in (int, float):
            raise ValueError('invalid_score_value')
    return {'scores': scores}


def serve_connection(conn):
    with conn, conn.makefile('rb') as stream:
        while True:
            line = stream.readline(MAX_FRAME + 1)
            if not line:
                return
            if len(line) > MAX_FRAME or not line.endswith(b'\n'):
                return
            request = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict) or request.get('jsonrpc') != '2.0':
                    raise ValueError('invalid_request')
                method = request.get('method')
                if method == 'initialize':
                    result = {'protocol_version': 1, 'methods': ['score']}
                elif method == 'score':
                    result = evaluate(request['params'])
                else:
                    response = dict(jsonrpc='2.0', id=request.get('id'),
                                    error=dict(code=-32601, message='method_not_found'))
                    conn.sendall(json.dumps(response).encode() + b'\n')
                    continue
                response = dict(jsonrpc='2.0', id=request.get('id'), result=result)
                payload = json.dumps(response, allow_nan=False).encode()
                if len(payload) > MAX_FRAME:
                    raise ValueError('response_limit_exceeded')
            except Exception:
                # Exceptions can contain credentials or task contents; emit only
                # a stable infrastructure code, not the exception text.
                payload = json.dumps(dict(jsonrpc='2.0',
                    id=request.get('id') if isinstance(request, dict) else None,
                    error=dict(code=-32603, message='scorer_infrastructure_error'))).encode()
            conn.sendall(payload + b'\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--socket', required=True)
    args = parser.parse_args()
    sock = socket.socket(socket.AF_UNIX)
    try:
        # Do not unlink an existing socket owned by another worker.
        sock.bind(args.socket)
        os.chmod(args.socket, 0o600)
        sock.listen(1)
        conn, _ = sock.accept()
        serve_connection(conn)
    finally:
        sock.close()


if __name__ == '__main__':
    main()
