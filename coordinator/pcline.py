"""The main PC's own model, reached over connections the PC opened (pc/whole.py). A local port hands them out."""
import socket
import threading
import time


def pump(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass


class Lines:
    def __init__(self, port=0):
        self.free, self.cv = [], threading.Condition()
        self.srv = socket.create_server(("127.0.0.1", port))
        self.url = f"http://127.0.0.1:{self.srv.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def offer(self, conn):
        """A connection from the PC (after its 101 answer). Blocks until it was used or replaced."""
        done = threading.Event()
        with self.cv:
            self.free.append((conn, done, time.time()))
            while len(self.free) > 16:   # never collect them without end
                self.free.pop(0)[1].set()
            self.cv.notify()
        done.wait(3600)

    def _take(self, wait=8):
        """The newest line the PC still answers on, or None."""
        end = time.time() + wait
        while time.time() < end:
            with self.cv:
                if not self.free:
                    self.cv.wait(max(0.05, end - time.time()))
                if not self.free:
                    continue
                conn, done, at = self.free.pop()
            try:
                if time.time() - at < 90:
                    conn.settimeout(4)
                    conn.sendall(b"G")
                    if conn.recv(1) == b"K":
                        return conn, done
            except OSError:
                pass
            done.set()
        return None

    def _accept(self):
        while True:
            c, _ = self.srv.accept()
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        got = self._take()
        if not got:
            c.close()
            return
        conn, done = got
        try:
            for s in (c, conn):
                s.settimeout(None)
            if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                conn.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 3000))

            def ask():
                pump(c, conn)
                try:
                    conn.shutdown(socket.SHUT_RDWR)   # Wispr hung up: the PC stops writing
                except OSError:
                    pass
            t = threading.Thread(target=ask, daemon=True)
            t.start()
            pump(conn, c)
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            t.join(5)
        except OSError:
            pass
        finally:
            c.close()
            done.set()
