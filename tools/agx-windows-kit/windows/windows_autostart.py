"""Keep the local AGX gateway available after Windows sign-in, without a console."""
import json
import logging
import msvcrt
import subprocess
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
CONFIG = HOME / '.config' / 'agx'
CONFIG.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=CONFIG / 'autostart.log', level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PYTHON = HOME / 'AppData/Local/Programs/Python/Python311/python.exe'
ARCHIVE = HOME / '.local/bin/agx.pyz'
PORT = 18080


def healthy():
    try:
        with OPENER.open(f'http://127.0.0.1:{PORT}/healthz', timeout=3) as response:
            data = json.load(response)
            return response.status == 200 and data.get('service') == 'agx-vertex-gateway'
    except Exception:
        return False


class Supervisor:
    """Own one fixed-port child; restart exits and persistent liveness failures."""

    def __init__(self):
        self.child = None
        self.failures = 0
        self.next_start = 0.0
        self.backoff = 10

    def tick(self):
        now = time.monotonic()
        if self.child is not None and self.child.poll() is not None:
            logging.warning('Gateway exited: pid=%s code=%s', self.child.pid, self.child.returncode)
            self.child = None
        if healthy():
            self.failures = 0
            self.backoff = 10
            return
        self.failures += 1
        if self.child is not None:
            if self.failures < 3:
                return
            logging.warning('Gateway failed three liveness probes; restarting owned pid=%s', self.child.pid)
            self.child.terminate()
            try:
                self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=5)
            self.child = None
        if now < self.next_start:
            return
        # Failed launch attempts must also wait before retrying.
        self.next_start = now + self.backoff
        self.backoff = min(60, self.backoff * 2)
        # Foreground child gives this singleton monitor an unambiguous process handle.
        # If another process occupies 18080, binding fails and we back off, never drift.
        with (CONFIG / 'gateway.log').open('ab') as log:
            self.child = subprocess.Popen(
                [str(PYTHON), '-X', 'utf8', str(ARCHIVE), 'gateway', 'start',
                 '--host', '127.0.0.1', '--port', str(PORT), '--timeout', '600',
                 '--feature-mode', 'auto'], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW)
        (CONFIG / 'gateway.pid').write_text(str(self.child.pid), encoding='utf-8')
        logging.info('Gateway child started: pid=%s port=%s', self.child.pid, PORT)
        self.failures = 0


if __name__ == '__main__':
    # One monitor only, including when launched from Startup and the manual launcher.
    monitor_lock = (CONFIG / 'autostart.lock').open('a+b')
    monitor_lock.seek(0, 2)
    if monitor_lock.tell() == 0:
        monitor_lock.write(b'0')
        monitor_lock.flush()
    monitor_lock.seek(0)
    try:
        msvcrt.locking(monitor_lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        raise SystemExit(0)
    logging.info('AGX Windows supervisor started')
    supervisor = Supervisor()
    while True:
        try:
            supervisor.tick()
        except Exception:
            logging.exception('Supervisor tick failed; will retry')
        time.sleep(10)
