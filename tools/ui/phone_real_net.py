"""Shared by the real-engine rigs: the network-device proxy and the side port.

serve_net(port, bind) -> NETPORT: a byte proxy on 127.0.0.1 that forwards each
request to the engine on 127.0.0.1:port from SOURCE ADDRESS 127.0.0.2 (so the
engine sees a non-loopback client, a "network device") and rewrites the Host
header to `bind:port` (the engine's show-network address; its Host check needs
that) and Origin/Referer likewise.
serve_ctl(state_fn, do_fn) -> CTL port: GET /state (JSON), GET /do?cmd=x."""
import socket, threading, json, urllib.parse, http.server

def serve_net(PORT, BIND):
    holder = {}
    def pump_request(c):
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                x = c.recv(65536)
                if not x: c.close(); return
                buf += x
            head, _, rest = buf.partition(b"\r\n\r\n")
            cl = 0
            for ln in head.split(b"\r\n")[1:]:
                if ln.lower().startswith(b"content-length:"): cl = int(ln.split(b":")[1])
            while len(rest) < cl:
                x = c.recv(65536)
                if not x: break
                rest += x
            mine = ("127.0.0.1:%d" % holder["port"]).encode()
            theirs = ("%s:%d" % (BIND, PORT)).encode()
            lines = []
            for ln in head.split(b"\r\n"):
                if ln.lower().startswith(b"connection:"): continue
                if ln.lower().startswith(b"host:"): ln = b"Host: " + theirs
                lines.append(ln.replace(mine, theirs))
            lines.append(b"Connection: close")
            up = socket.socket(); up.bind(("127.0.0.2", 0)); up.connect(("127.0.0.1", PORT))
            up.sendall(b"\r\n".join(lines) + b"\r\n\r\n" + rest)
            while True:
                x = up.recv(65536)
                if not x: break
                c.sendall(x)
            up.close()
        except Exception as e:
            print("proxy error", e, flush=True)
        finally:
            try: c.shutdown(socket.SHUT_RDWR)
            except Exception: pass
            c.close()
    ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("127.0.0.1", 0)); ls.listen(64)
    holder["port"] = ls.getsockname()[1]
    def acc():
        while True:
            c, _ = ls.accept()
            threading.Thread(target=pump_request, args=(c,), daemon=True).start()
    threading.Thread(target=acc, daemon=True).start()
    return holder["port"]

def serve_ctl(state_fn, do_fn):
    class Ctl(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
            if u.path == "/do":
                c = q.get("cmd", [""])[0]
                body = json.dumps({"did": c, "r": do_fn(c)}, default=str).encode()
            else:
                body = json.dumps(state_fn(), default=str).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    cs = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ctl)
    threading.Thread(target=cs.serve_forever, daemon=True).start()
    return cs.server_address[1]
