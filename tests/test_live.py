import csv
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from thermal_pi.live import LatestFrames
from thermal_pi.link_test import LinkLog


class LiveTest(unittest.TestCase):
    def test_slow_consumer_skips_backlog_and_connection_renews(self):
        class Source(BaseHTTPRequestHandler):
            opened = 0
            produced = 0

            def log_message(self, *args):
                pass

            def do_GET(self):
                type(self).opened += 1
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(500):
                        type(self).produced += 1
                        data = str(type(self).produced).encode()
                        self.wfile.write(b'--frame\r\nContent-Length: '+str(len(data)).encode()+b'\r\n\r\n'+data+b'\r\n')
                        self.wfile.flush()
                        time.sleep(.005)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Source)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        receiver = LatestFrames(server.server_port, lambda _: None, renew_seconds=.2)
        receiver.thread.start()
        try:
            first = receiver.take(0, timeout=1)
            self.assertIsNotNone(first)
            time.sleep(.6)
            latest = receiver.take(first[0], timeout=1)
            self.assertGreater(latest[0]-first[0], 50)
            self.assertLessEqual(Source.produced-int(latest[1]), 3)
            self.assertGreaterEqual(Source.opened, 3)
        finally:
            receiver.close()
            server.shutdown()
            server.server_close()
        self.assertFalse(receiver.thread.is_alive())

    def test_network_bytes_include_frames_not_shown(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.csv'
            log = LinkLog(path, 25, 85, mode='normal')
            log.record('received', payload_bytes=100)
            log.record('received', payload_bytes=200)
            log.record('frame', sequence=2, payload_bytes=200)
            log.close()
            with path.open() as stream:
                end = list(csv.DictReader(stream))[-1]
            self.assertEqual(end['frames_total'], '1')
            self.assertEqual(end['network_payload_bytes_total'], '300')
            self.assertEqual(end['payload_bytes_total'], '200')
