"""Publish real Git objects to a disposable password-protected HTTPS smart server."""
import os
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from usr.plugins.github_projects import provider, repository


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def test_https_publish_and_divergence(tmp_path, monkeypatch):
    cert, key = tmp_path / "ca.pem", tmp_path / "server.key"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(cert))
    bare = tmp_path / "review.git"
    git(tmp_path, "init", "--bare", "--quiet", str(bare))
    git(bare, "config", "http.receivepack", "true")
    auth = provider.authorization("reviewer", "fixture-only").removeprefix("Authorization: ")
    observed = []

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Authorization") != auth:
                self.send_error(403)
                return
            url = urlsplit(self.path)
            observed.append(url.path)
            size = int(self.headers.get("Content-Length", "0"))
            cgi = dict(os.environ, GIT_PROJECT_ROOT=str(tmp_path), GIT_HTTP_EXPORT_ALL="1",
                       REMOTE_USER="reviewer", PATH_INFO=url.path, QUERY_STRING=url.query,
                       REQUEST_METHOD=self.command, CONTENT_TYPE=self.headers.get("Content-Type", ""),
                       CONTENT_LENGTH=str(size))
            reply = subprocess.run(["git", "http-backend"], input=self.rfile.read(size),
                                   env=cgi, capture_output=True, check=True).stdout
            headers, body = reply.split(b"\r\n\r\n", 1)
            self.send_response(200)
            for line in headers.decode().splitlines():
                name, value = line.split(": ", 1)
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Backend) as server:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"https://localhost:{server.server_port}/review.git"
            source = tmp_path / "checkout"
            git(tmp_path, "init", "--quiet", "-b", "main", str(source))
            git(source, "config", "user.name", "Reviewer")
            git(source, "config", "user.email", "review@example.test")
            git(source, "commit", "-qm", "Start", "--allow-empty")
            first = git(source, "rev-parse", "HEAD")
            header = "Authorization: " + auth
            repository.publish(source, url, "main", first, header)
            assert git(bare, "rev-parse", "refs/heads/main") == first
            git(source, "commit", "-qm", "Published", "--allow-empty")
            latest = git(source, "rev-parse", "HEAD")
            repository.publish(source, url, "main", latest, header)
            assert git(bare, "rev-parse", "refs/heads/main") == latest
            git(source, "switch", "-qc", "alternate", first)
            git(source, "commit", "-qm", "Diverged", "--allow-empty")
            with pytest.raises(ValueError):
                repository.publish(source, url, "main", git(source, "rev-parse", "HEAD"), header)
            with pytest.raises(ValueError):
                repository.publish(source, url, "main", first, "Authorization: Basic invalid")
            assert git(bare, "rev-parse", "refs/heads/main") == latest
            assert "/review.git/git-receive-pack" in observed
        finally:
            server.shutdown()
            worker.join()
