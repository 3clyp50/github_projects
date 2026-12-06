from pathlib import Path
import subprocess
from unittest.mock import patch

from flask import Flask, session
import pytest
from helpers import files
from usr.plugins.github_projects import provider as p, repository as repo, service

BASE = "https://github.com" if p.PROVIDER == "github" else "https://code.example.test/forge"
PREFIX = "GITHUB_PROJECTS" if p.PROVIDER == "github" else "GITEA_LAB"


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_base_dir", str(tmp_path))
    monkeypatch.setenv("A0_GITEA_PROJECTS_INSTANCES", '{"https://code.example.test/forge":"GITEA_LAB"}')
    path = tmp_path / "usr/projects/demo"
    (path / ".a0proj").mkdir(parents=True)
    (path / ".a0proj/project.json").write_text("{}")
    git(path, "init", "-q", "-b", "main")
    git(path, "-c", "user.name=Tester", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", "Start")
    git(path, "remote", "add", "origin", BASE + "/team/project.git")
    monkeypatch.setattr(service.plugins, "get_toggle_state", lambda name: "enabled")
    monkeypatch.setattr(service.plugins, "get_plugin_config", lambda *a, **k: {})
    monkeypatch.setattr(p, "setting", lambda prefix, key: {"TOKEN":"fixture", "CLIENT_ID":"test-id", "CLIENT_SECRET":"test-secret"}.get(key,""))
    monkeypatch.setenv("A0_PROJECTS_PUBLIC_URL","http://localhost:32081")
    monkeypatch.setenv(PREFIX + "_ALLOW_PUSH","true")
    if p.PROVIDER == "gitea":
        def version_only(url, **kwargs):
            assert url == p.api(BASE) + "/version" and not kwargs
            return {"version": "1.25.0"}
        monkeypatch.setattr(p, "request", version_only)
    return path


def test_native_checkout_and_comparison(checkout):
    other = checkout.parent / "review"
    git(checkout, "worktree", "add", "-q", "-b", "review", str(other))
    (checkout / "local.txt").write_text("keep")
    app = Flask(__name__)
    app.secret_key = "fixture"
    with app.test_request_context():
        session["csrf_token"] = "browser"
        data = service.handle({"action":"details", "project":"demo"})
    assert data["branch"] == "main" and data["remotes"][0]["publishable"]
    assert data["remotes"][0]["token"] and not data["remotes"][0]["session"]
    assert {t["branch"] for t in data["trees"]} == {"review","main"}
    assert data["changes"] == [{"state":"??","path":"local.txt","added":1,"removed":0}]
    git(checkout,"add","local.txt")
    git(checkout,"-c","user.name=Tester","-c","user.email=t@example.test","commit","-qm","Add note")
    assert repo.comparison(checkout,"refs/heads/review") == [{"state":"A","path":"local.txt","added":1,"removed":0}]
    with pytest.raises(ValueError): repo.comparison(checkout,"HEAD~50")
    assert data["default_base"] == ""
    assert repo.snapshot(other.resolve(), lambda s: None, detail=True)["default_base"] == "refs/heads/main"
    git(checkout,"checkout","-q","--detach")
    assert repo.snapshot(checkout,lambda s: None)["branch"] == ""


def test_diffs_counts_and_history(checkout):
    def run(**data):
        return service.handle(dict(project="demo", **data))
    (checkout / "notes.txt").write_text("one\ntwo\n")
    git(checkout, "add", "notes.txt")
    git(checkout, "-c", "user.name=Tester", "-c", "user.email=t@example.test", "commit", "-qm", "Add notes")
    git(checkout, "branch", "start", "HEAD~1")
    git(checkout, "branch", "-q", "-u", "start")
    (checkout / "notes.txt").write_text("one\nthree\n")
    (checkout / "new.txt").write_text("a\nb\nc")
    (checkout / "blob.bin").write_bytes(b"\0\1")
    (checkout.parent / "outside.txt").write_text("secret")
    app = Flask(__name__)
    app.secret_key = "fixture"
    with app.test_request_context():
        session["csrf_token"] = "browser"
        data = run(action="details")
    rows = {c["path"]: (c["added"], c["removed"]) for c in data["changes"]}
    assert rows == {"notes.txt": (1, 1), "new.txt": (3, 0), "blob.bin": (None, None)}
    assert data["upstream"] == dict(name="start", ahead=1, behind=0, gone=False) and data["trees"][0]["dirty"] == 3
    work = run(action="diff", scope="work", paths=["notes.txt", "new.txt", "blob.bin", "../outside.txt", "/etc/hostname", "notes.txt/../../outside.txt"])
    assert "-two\n+three" in work["notes.txt"]["patch"] and "+c\n\\ No newline" in work["new.txt"]["patch"]
    assert work["blob.bin"]["binary"]
    assert all(work[outside]["error"] for outside in ("../outside.txt", "/etc/hostname", "notes.txt/../../outside.txt"))
    compared = run(action="compare", base="refs/heads/start")
    assert compared["changes"] == [{"state":"A","path":"notes.txt","added":2,"removed":0}]
    [commit] = compared["commits"]
    assert (commit["subject"], commit["files"], commit["added"]) == ("Add notes", 1, 2)
    assert [c["subject"] for c in run(action="compare")["commits"]] == ["Add notes", "Start"]
    assert run(action="commit", sha=commit["sha"][:12])["changes"][0]["path"] == "notes.txt"
    assert "+two" in run(action="diff", scope="commit", sha=commit["sha"], paths=["notes.txt"])["notes.txt"]["patch"]
    assert "+two" in run(action="diff", scope="base", base="refs/heads/start", paths=["notes.txt"])["notes.txt"]["patch"]
    for wrong in (dict(scope="commit", sha="--output=x"), dict(scope="commit", sha="abcdef0123"),
                  dict(scope="base", base="HEAD~1"), dict(scope="tree"), dict(scope="work", paths=["x"] * 101)):
        with pytest.raises(ValueError):
            run(action="diff", **{"paths": ["notes.txt"], **wrong})


def test_access_reports_sources_without_values(checkout, monkeypatch):
    data = service.handle({"action": "access"})
    entry = data["instances"][0]
    assert data["callback"] == "http://localhost:32081" + p.CALLBACK_PATH
    assert (entry["instance"], entry["prefix"], entry["sign_in"], entry["push"]) == (BASE, PREFIX, True, True)
    assert entry["token"] == entry["client_id"] == entry["client_secret"] == "A0 Secrets"
    assert entry["device"] == (p.PROVIDER == "github")
    assert "fixture" not in str(data) and "test-secret" not in str(data)
    monkeypatch.setenv(PREFIX + "_TOKEN", "from-env")
    assert service.handle({"action": "access"})["instances"][0]["token"] == "environment"

def test_project_boundaries(checkout):
    with pytest.raises(ValueError): repo.project_root("../demo")
    other = checkout.parent / "empty"
    (other / ".a0proj").mkdir(parents=True)
    (other / ".a0proj/project.json").write_text("{}")
    assert not repo.snapshot(repo.project_root("empty"), lambda s: None)["repository"]
    assert [(r["name"], r["slug"]) for r in service.handle({"action": "repositories"})] == [("demo", "team/project")]
    git(checkout,"remote","set-url","--push","origin","https://elsewhere.test/team/repo.git")
    assert not service.handle({"project":"demo"})["remotes"][0]["publishable"]


def test_credential_destination(checkout):
    assert p.match_remote(BASE+"/owner/repo.git",p.configured())["slug"] == "owner/repo"
    for wrong in ("https://wrong.test/team/repo",BASE+"/../repo",BASE+"/owner/repo?password=value",
                  BASE.replace("https://","https://secret@")+"/owner/repo","file:///tmp/repo"):
        assert not p.match_remote(wrong,p.configured())
    app=Flask(__name__); app.secret_key="fixture"
    with app.test_request_context(), patch.object(p,"request",side_effect=AssertionError):
        with pytest.raises(ValueError):
            service.handle(dict(project="demo", action="review",remote="unknown"))


def test_single_use_browser_bound_oauth_and_push(checkout,monkeypatch):
    from urllib.parse import parse_qs,urlsplit
    app=Flask(__name__); app.secret_key="fixture"
    base=dict(project="demo",remote="origin")
    monkeypatch.setattr(p,"account",lambda b,t: {"login":"tester","id":"7"})
    with app.test_request_context():
        session["csrf_token"]="first-browser"
        url=service.handle(dict(base,action="authorize"))["url"]
        q=parse_qs(urlsplit(url).query)
        assert q["code_challenge_method"]==["S256"] and q["redirect_uri"]==[p.redirect_uri()]
        state=q["state"][0]
        with app.test_request_context():
            session["csrf_token"]="second-browser"
            with pytest.raises(ValueError): service.handle(dict(action="finish",state=state,code="x"))
        with patch.object(p,"exchange",return_value=dict(token="fresh-token",refresh="",expires_in=0)):
            assert service.handle(dict(action="finish",state=state,code="x"))["login"]=="tester"
            with pytest.raises(ValueError): service.handle(dict(action="finish",state=state,code="x"))
        with patch.object(p,"pulls",return_value=[]) as seen:
            assert service.handle(dict(base,action="review"))["source"]=="OAuth"
            seen.assert_called_once_with(BASE,"team/project","fresh-token")
        ticket=service.handle(dict(base,action="preview"))["ticket"]
        git(checkout,"branch","-m","renamed")
        with pytest.raises(ValueError): service.handle(dict(base,action="push",ticket=ticket))
        ticket=service.handle(dict(base,action="preview"))["ticket"]
        with patch.object(repo,"publish") as sent:
            service.handle(dict(base,action="push",ticket=ticket))
            assert sent.call_count==1 and sent.call_args.args[2]=="renamed"
            with pytest.raises(ValueError): service.handle(dict(base,action="push",ticket=ticket))
        service.handle(dict(base,action="disconnect"))
        with patch.object(p,"pulls",return_value=[]):
            assert service.handle(dict(base,action="review"))["source"]=="A0 token"


def test_one_time_code_sign_in(checkout, monkeypatch):
    app = Flask(__name__)
    app.secret_key = "fixture"
    base = dict(project="demo", remote="origin")
    replies = []
    def forge(url, *, token=None, form=None):
        if url == BASE + "/login/device/code":
            assert form == {"client_id": "test-id", "scope": "repo"}
            return {"device_code": "device-secret", "user_code": "ABCD-1234", "verification_uri": "https://elsewhere.test",
                    "expires_in": 900, "interval": 5}
        assert url == BASE + "/login/oauth/access_token" and form["device_code"] == "device-secret"
        return replies.pop(0)
    monkeypatch.setattr(p, "request", forge)
    monkeypatch.setattr(p, "account", lambda b, t: {"login": "tester", "id": "7"})
    with app.test_request_context():
        session["csrf_token"] = "first-browser"
        assert service.handle(dict(base, action="details"))["remotes"][0]["can_code"] == (p.PROVIDER == "github")
        if p.PROVIDER == "gitea":
            with pytest.raises(ValueError):
                service.handle(dict(base, action="device"))
            return
        monkeypatch.setattr(p, "APP_CLIENT_ID", "")
        with patch.object(p, "setting", return_value=""):
            assert not p.device_ready(PREFIX)
            monkeypatch.setattr(p, "APP_CLIENT_ID", "agent-zero-app")
            assert p.client_id(PREFIX) == "agent-zero-app"
        flow = service.handle(dict(base, action="device"))
        assert (flow["code"], flow["url"]) == ("ABCD-1234", BASE + "/login/device") and "device-secret" not in str(flow)
        poll = dict(base, action="poll", ticket=flow["ticket"])
        replies += [{"error": "authorization_pending"}, {"error": "slow_down", "interval": 10}, {"access_token": "code-token"}]
        assert service.handle(poll) == {"pending": True, "interval": 0}
        assert service.handle(poll)["interval"] == 10
        with app.test_request_context():
            session["csrf_token"] = "second-browser"
            with pytest.raises(ValueError):
                service.handle(poll)
        assert service.handle(poll)["login"] == "tester"
        with pytest.raises(ValueError):
            service.handle(poll)
        with patch.object(p, "pulls", return_value=[]) as seen:
            assert service.handle(dict(base, action="review"))["source"] == "OAuth"
            seen.assert_called_once_with(BASE, "team/project", "code-token")
        retry = dict(base, action="poll", ticket=service.handle(dict(base, action="device"))["ticket"])
        replies.append({"error": "expired_token"})
        for _ in range(2):
            with pytest.raises(ValueError, match="expired"):
                service.handle(retry)


def test_provider_exchange_and_read_permissions(checkout, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.delenv(PREFIX + "_ALLOW_PUSH")
    query = parse_qs(urlsplit(p.begin(BASE, PREFIX, "csrf", "verifier")).query)
    if p.PROVIDER == "gitea":
        assert query["scope"] == ["read:user read:repository"]
    else:
        assert "scope" not in query
    with patch.object(p, "request", return_value={"access_token": "fixture-grant", "expires_in": 90000}) as http:
        assert p.exchange(BASE, PREFIX, "auth-code", "verifier") == dict(token="fixture-grant", refresh="", expires_in=90000)
        url, = http.call_args.args
        assert url == BASE + "/login/oauth/access_token"
        form = http.call_args.kwargs["form"]
        assert form["code"] == "auth-code" and form["code_verifier"] == "verifier"
        assert form["redirect_uri"] == p.redirect_uri()
    with patch.object(p, "request", return_value={"error": "bad_code"}):
        with pytest.raises(ValueError):
            p.exchange(BASE, PREFIX, "expired", "verifier")
    repo = p.api(BASE) + "/repos/team/project"
    replies = {
        repo + "/pulls?state=open&" + p.PAGE + "20": [
            {"number": 17, "title": "Review", "head": {"ref": "topic", "sha": "abc123"}, "base": {"ref": "main"}},
            {"number": 18, "title": "Waiting", "head": {"ref": "wait", "sha": "def456"}, "base": {"ref": "main"},
             "requested_reviewers": [{"login": "tester"}]}],
        repo + "/commits/abc123/status": {"statuses": [{"state": "success"}, {"status": "pending"}]},
        repo + "/commits/abc123/check-runs?" + p.PAGE + "100": {"check_runs": [
            {"status": "completed", "conclusion": "failure"}, {"status": "in_progress", "conclusion": None}]},
        repo + "/pulls/17/reviews?" + p.PAGE + "100": [
            {"user": {"login": "ana"}, "state": "APPROVED"}, {"user": {"login": "bo"}, "state": "APPROVED"},
            {"user": {"login": "bo"}, "state": "REQUEST_CHANGES" if p.PROVIDER == "gitea" else "CHANGES_REQUESTED"}],
        repo + "/pulls/18/reviews?" + p.PAGE + "100": [
            {"user": {"login": "ana"}, "state": "CHANGES_REQUESTED"}, {"user": {"login": "ana"}, "state": "DISMISSED"}],
    }
    def forge(url, *, token=None, form=None):
        assert token == "fixture-grant" and not form
        if url not in replies:
            raise ValueError("HTTP 403")
        return replies[url]
    with patch.object(p, "request", side_effect=forge):
        first, second = p.pulls(BASE, "team/project", "fixture-grant")
    assert first["url"] == BASE + "/team/project/" + ("pull/" if p.PROVIDER == "github" else "pulls/") + "17"
    assert first["checks"] == (dict(passed=1, failed=1, pending=2) if p.PROVIDER == "github" else dict(passed=1, failed=0, pending=1))
    assert (first["review"], second["review"], second["reviewers"]) == ("changes", "requested", ["tester"])
    assert second["checks"] is None
    app = Flask(__name__)
    app.secret_key = "fixture"
    with app.test_request_context(), patch.object(p, "account", return_value={"id": "7", "login": "tester"}):
        session["csrf_token"] = "browser"
        with pytest.raises(ValueError, match="enabled HTTPS"):
            service.handle(dict(project="demo", remote="origin", action="preview"))


def test_sign_in_renews_tokens_and_expires_only_when_configured(checkout, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    service.clear()
    app = Flask(__name__)
    app.secret_key = "fixture"
    clock = [1000.0]
    seen = []
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(p, "account", lambda b, t: {"login": "tester", "id": "7"})
    monkeypatch.setattr(p, "pulls", lambda b, s, t: seen.append(t) or [])
    base = dict(project="demo", remote="origin")

    def link():
        state = parse_qs(urlsplit(service.handle(dict(base, action="authorize"))["url"]).query)["state"][0]
        with patch.object(p, "exchange", return_value=dict(token="first", refresh="r1", expires_in=28800)):
            service.handle(dict(action="finish", state=state, code="x"))

    with app.test_request_context():
        session["csrf_token"] = "browser"
        link()
        clock[0] += 9 * 3600
        with patch.object(p, "renew", return_value=dict(token="second", refresh="", expires_in=28800)) as renew:
            assert service.handle(dict(base, action="review"))["source"] == "OAuth"
            renew.assert_called_once_with(BASE, PREFIX, "r1")
        clock[0] += 9 * 3600
        with patch.object(p, "renew", side_effect=ValueError("revoked")) as renew:
            assert service.handle(dict(base, action="review"))["source"] == "A0 token"
            renew.assert_called_once_with(BASE, PREFIX, "r1")
        assert seen == ["second", "fixture"]
        monkeypatch.setattr(service.plugins, "get_plugin_config", lambda *a, **k: {"session_hours": 1})
        link()
        assert service.handle(dict(base, action="review"))["source"] == "OAuth"
        clock[0] += 3601
        assert service.handle(dict(base, action="review"))["source"] == "A0 token"
