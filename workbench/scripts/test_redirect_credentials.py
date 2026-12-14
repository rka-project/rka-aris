"""A credential header must not follow a redirect to another host (literature._open)."""
import http.server
import sys
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rka_aris_bridge import literature as lit  # noqa: E402

seen = {}


class Target(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        seen["target"] = {k.lower() for k in self.headers.keys()}
        self.send_response(200); self.send_header("Content-Type", "application/pdf"); self.end_headers()
        self.wfile.write(b"%PDF-" + b"0" * 20000)

    def log_message(self, *a):
        pass


class Origin(Target):
    def do_GET(self):
        seen["origin"] = {k.lower() for k in self.headers.keys()}
        self.send_response(302); self.send_header("Location", f"http://localhost:{tport}/file.pdf"); self.end_headers()


t_srv = http.server.HTTPServer(("127.0.0.1", 0), Target); tport = t_srv.server_port
o_srv = http.server.HTTPServer(("127.0.0.1", 0), Origin)
for srv in (t_srv, o_srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()

dest = Path("/tmp/redirect_test.pdf")
ok = lit._download(f"http://127.0.0.1:{o_srv.server_port}/items/X/file", dest, {"Zotero-API-Key": "secret"})
assert ok, "download through the redirect should succeed"
assert "zotero-api-key" in seen["origin"], "the key goes to the original host"
assert "zotero-api-key" not in seen["target"], f"the key leaked to the redirect target: {seen['target']}"
print("REDIRECT CREDENTIAL TEST PASS")
