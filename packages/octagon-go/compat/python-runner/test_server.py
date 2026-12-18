import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

class BridgeTest(unittest.TestCase):
    def test_real_process(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as directory:
            root = Path(directory)
            scorer = root / 'scorer.py'
            scorer.write_text("def score(*, task, **kwargs):\n print('scorer debug')\n return [{'dimension':'answer','value':task['value'],'detail':'ok'}]\n")
            (root/'task.json').write_text('{"value":100}')
            (root/'manifest.json').write_text(json.dumps(dict(version=1,attempt_id='a1',
                attempt_dir=str(root),scorer_path=str(scorer),task_path=str(root/'task.json'))))
            endpoint = str(root/'rpc.sock')
            proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name('server.py')),
                '--socket', endpoint], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(3)
                    for _ in range(100):
                        try:
                            client.connect(endpoint)
                            break
                        except FileNotFoundError:
                            time.sleep(.01)
                    with client.makefile('rb') as reader:
                        for i, method in enumerate(['initialize','score','unknown']):
                            client.sendall(json.dumps(dict(jsonrpc='2.0',id=i,method=method,
                                params=dict(manifest_path=str(root/'manifest.json')))).encode()+b'\n')
                            response = json.loads(reader.readline())
                            self.assertEqual(response['id'],i)
                            if method=='score':
                                self.assertEqual(response['result']['scores'][0]['value'],100)
                            if method=='unknown':
                                self.assertEqual(response['error']['code'],-32601)
                proc.wait(timeout=3)
                self.assertEqual(proc.returncode,0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=3)

if __name__=='__main__':
    unittest.main()
