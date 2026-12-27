"""The private store over HTTP with logins, from inside a checkout that carries GitHub's own workflow login.

On 27 December 2026 the first live run sent the workflow login to the private repository instead of the vault token.
Local-folder rehearsals could not show that, so this test uses a real Git server that checks who is asking."""
import base64, http.server, os, shutil, subprocess, threading
import pytest
from v2.lm2 import job, vault

basic = lambda t: "basic " + base64.b64encode(f"x-access-token:{t}".encode()).decode()


@pytest.fixture
def server(tmp_path, monkeypatch):
    root = tmp_path / "srv"; root.mkdir(); subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(root / "private.git")], check=True); subprocess.run(["git", "-C", str(root / "private.git"), "config", "http.receivepack", "true"], check=True); seen = []

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def handle_git(self):
            a = self.headers.get("Authorization"); seen.append(a)
            if a is None:
                self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="git"'); self.end_headers(); return
            if a.lower() != basic("VAULT").lower():  # like GitHub: a login without access is told the repository does not exist
                self.send_response(404); self.end_headers(); return
            path, _, q = self.path.partition("?"); body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers.get("Content-Encoding") == "gzip":
                import gzip
                body = gzip.decompress(body)
            env = {**os.environ, "GIT_PROJECT_ROOT": str(root), "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": path, "QUERY_STRING": q, "REQUEST_METHOD": self.command, "CONTENT_TYPE": self.headers.get("Content-Type", ""), "CONTENT_LENGTH": str(len(body)), "REMOTE_USER": "x", "REMOTE_ADDR": "127.0.0.1", "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}
            out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout; head, _, data = out.partition(b"\r\n\r\n"); h = [x.split(": ", 1) for x in head.decode().split("\r\n") if ": " in x]
            self.send_response(int(dict(h).get("Status", "200").split()[0])); [self.send_header(k, v) for k, v in h if k != "Status"]; self.end_headers(); self.wfile.write(data)
        do_GET = do_POST = handle_git

        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start(); base = f"http://127.0.0.1:{s.server_port}"
    monkeypatch.setenv("no_proxy", "127.0.0.1"); monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    ws = tmp_path / "workspace"; subprocess.run(["git", "init", "-q", str(ws)], check=True); subprocess.run(["git", "-C", str(ws), "config", f"http.{base}/.extraheader", "AUTHORIZATION: " + basic("WORKFLOW")], check=True); monkeypatch.chdir(ws)
    yield f"http://x-access-token:VAULT@127.0.0.1:{s.server_port}/private.git", seen
    s.shutdown()


def test_vault_token_is_used_for_every_step(server, tmp_path):
    url, seen = server; a = tmp_path / "a"; assert vault.initialize(url, a)["version"] == 1; (a / "features.jsonl").write_text('{"key":"1"}\n'); assert vault.save(a, "r1")["version"] == 2
    b = tmp_path / "b"; assert vault.restore(url, b)["version"] == 2 and (b / "features.jsonl").read_text() == '{"key":"1"}\n'
    with pytest.raises(vault.VaultAlreadyInitialized):
        vault.initialize(url, tmp_path / "c")
    assert {x for x in seen if x} == {basic("VAULT").replace("basic", "Basic")}


def test_wrong_token_is_a_named_failure_without_the_token(server, tmp_path):
    url, seen = server
    with pytest.raises(vault.VaultUnreachable) as e:
        vault.restore(url.replace(":VAULT@", ":WRONGTOKEN@"), tmp_path / "x")
    assert "WRONGTOKEN" not in str(e.value)


def test_relative_folders_still_work(server, tmp_path):
    url, _ = server; assert vault.initialize(url, "rel/store")["version"] == 1 and (tmp_path / "workspace/rel/store/manifest.json").exists(); shutil.rmtree("rel")
    assert vault.restore(url, "rel/store")["version"] == 1


@pytest.mark.parametrize("api,git,ok", [(404, None, True), (200, None, False), (403, 401, True), (429, 404, True), (403, 200, False), (403, 403, False), (500, 503, False)])
def test_privacy_check_survives_the_api_limit_but_never_guesses(monkeypatch, api, git, ok):
    monkeypatch.setattr(vault, "_anonymous_status", lambda u: api if "api.github.com" in u else git)
    if ok:
        vault.assert_private("a/b")
    else:
        with pytest.raises(vault.VaultNotPrivate):
            vault.assert_private("a/b")
