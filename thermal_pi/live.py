"""Drain the live stream independently of playback, keeping one pending JPEG."""
import threading
import time
from urllib.request import urlopen
from urllib.error import URLError
from http.client import HTTPException


class LatestFrames:
    def __init__(self, port, notify, renew_seconds=5, log=None):
        self.url = f'http://127.0.0.1:{port}/stream.mjpg'
        self.notify = notify
        self.renew_seconds = renew_seconds
        self.log = log
        self.stop = threading.Event()
        self.condition = threading.Condition()
        self.latest = None
        self.serial = 0
        self.thread = threading.Thread(target=self.read, daemon=True)

    def read(self):
        warned = False
        while not self.stop.is_set():
            opened = time.monotonic()
            try:
                with urlopen(self.url, timeout=2) as response:
                    while not self.stop.is_set():
                        line = response.readline(4096)
                        if not line:
                            raise OSError('Video connection closed')
                        if not line.strip().startswith(b'--frame'):
                            continue
                        length = None
                        while True:
                            line = response.readline(4096)
                            if not line:
                                raise OSError('Incomplete video header')
                            if not line.strip():
                                break
                            if line.lower().startswith(b'content-length:'):
                                length = int(line.split(b':', 1)[1])
                        if length is None or not 0 < length <= 10_000_000:
                            raise ValueError('Invalid video frame length')
                        packet = response.read(length)
                        if len(packet) != length:
                            raise OSError('Incomplete video frame')
                        now = time.monotonic()
                        if self.log:
                            self.log.record('received', payload_bytes=len(packet))
                        # Discard the old connection's last frame when renewing.
                        # This bounds time spent replaying queued TCP data even
                        # with older Pi software that has no capture timestamps.
                        if now-opened >= self.renew_seconds:
                            break
                        with self.condition:
                            self.serial += 1
                            self.latest = (self.serial, packet, now)
                            self.condition.notify_all()
                        warned = False
            except (OSError, URLError, HTTPException, ValueError) as exc:
                if self.log:
                    self.log.record('error', error=exc)
                with self.condition:
                    self.latest = None
                    self.condition.notify_all()
                if not warned:
                    self.notify(f'Video interrupted; reconnecting video automatically ({exc}).')
                    warned = True
                self.stop.wait(.2)

    def take(self, after, timeout=.2):
        with self.condition:
            self.condition.wait_for(
                lambda: self.stop.is_set() or (self.latest is not None and self.latest[0] > after),
                timeout=timeout)
            if self.latest is None or self.latest[0] <= after:
                return None
            return self.latest

    def close(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        self.thread.join(timeout=2.5)


def feed(player, port, fps, quality, notify, log=None, seconds=0, stop=None):
    started = time.monotonic()
    receiver = LatestFrames(port, notify, log=log)
    receiver.thread.start()
    sequence = -1
    try:
        while player.poll() is None:
            if (stop and stop.is_set()) or (seconds and time.monotonic()-started >= seconds):
                break
            frame = receiver.take(sequence)
            if frame is None:
                continue
            sequence, packet, received = frame
            if time.monotonic()-received > .5:
                continue
            writing = time.monotonic()
            player.stdin.write(packet)
            player.stdin.flush()
            if log:
                log.record('frame', sequence=sequence, payload_bytes=len(packet),
                           player_write_ms=(time.monotonic()-writing)*1000)
    except (BrokenPipeError, OSError):
        pass
    finally:
        receiver.close()
        if log:
            log.close()
        try:
            player.stdin.close()
        except OSError:
            pass
