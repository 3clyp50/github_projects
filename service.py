"""One A0 browser session owns its authorization and single-use previews."""
from threading import RLock
import secrets
import time

from flask import session
from helpers import plugins, projects
from usr.plugins.github_projects import provider, repository

_lock = RLock()
_records = {}


def _key():
    return session["csrf_token"]


def _put(kind, key, value, ttl):
    with _lock:
        now = time.monotonic()
        for identity in list(_records):
            if _records[identity][0] <= now:
                del _records[identity]
        _records[(_key(), kind, key)] = (now + ttl, value)


def _get(kind, key, consume=False):
    if not isinstance(key, str):
        return None
    with _lock:
        identity = (_key(), kind, key)
        item = _records.pop(identity, None) if consume else _records.get(identity)
        if item and item[0] > time.monotonic():
            return item[1]
        _records.pop(identity, None)
        return None


def _lifetime():
    """Sign-in lasts until Disconnect unless the operator opts into a limit."""
    try:
        hours = float((plugins.get_plugin_config(provider.PLUGIN) or {}).get("session_hours") or 0)
    except (TypeError, ValueError):
        hours = 0
    return hours * 3600 if hours > 0 else float("inf")


def _expiring(grant):
    expires_in = grant.pop("expires_in")
    return dict(grant, expires=time.monotonic() + expires_in if expires_in else float("inf"))


def _session_token(base, prefix):
    """The linked account's token, renewed with its refresh token when the provider expires it."""
    with _lock:
        grant = _get("account", base)
        if grant and grant["expires"] - 60 <= time.monotonic():
            try:
                if not grant["refresh"]:
                    raise ValueError("No refresh token.")
                fresh = _expiring(provider.renew(base, prefix, grant["refresh"]))
                grant.update(fresh, refresh=fresh["refresh"] or grant["refresh"])
            except ValueError:
                _get("account", base, consume=True)
                return None
        return grant and grant["token"]


def clear():
    with _lock:
        _records.clear()


def visibility():
    cfg = plugins.get_plugin_config(provider.PLUGIN) or {}
    return {key: bool(cfg.get(key, default)) for key, default in
            [("selector", True), ("action_bar", True), ("project_action", True), ("sidebar", False)]}


def handle(data):
    if plugins.get_toggle_state(provider.PLUGIN) != "enabled":
        raise ValueError("This plugin is disabled.")
    action = data.get("action", "summary")
    if action == "visibility":
        return visibility()
    hosts = provider.configured()
    if action == "finish":
        pending = _get("oauth", data.get("state", ""), consume=True)
        if not pending or pending[0] not in hosts or hosts[pending[0]] != pending[1]:
            raise ValueError("This link has expired. Start again in the original browser.")
        base, prefix, verifier = pending
        grant = _expiring(provider.exchange(base, prefix, data.get("code", ""), verifier))
        identity = provider.account(base, grant["token"])
        _put("account", base, grant, _lifetime())
        return identity

    if action == "access":
        try:
            callback = provider.redirect_uri()
        except ValueError:
            callback = ""
        return {"callback": callback, "instances": [
            dict(instance=base, prefix=prefix or "", sign_in=provider.oauth_ready(prefix),
                 device=provider.device_ready(prefix), push=provider.allow_push(prefix), token=provider.source(prefix, "TOKEN"),
                 client_id=provider.source(prefix, "CLIENT_ID"),
                 client_secret=provider.source(prefix, "CLIENT_SECRET"))
            for base, prefix in hosts.items()]}

    match = lambda raw: provider.match_remote(raw, hosts)
    if action == "repositories":
        found = []
        for item in projects.get_active_projects_list():
            try:
                local = repository.snapshot(repository.project_root(item["name"]), match)
            except ValueError:
                continue
            remote = next((r for r in local["remotes"] if r["name"] == local["primary_remote"]), None) or next(iter(local["remotes"]), None)
            if remote:
                found.append(dict(name=item["name"], title=item["title"] or item["name"], color=item["color"],
                                  branch=local["branch"], slug=remote["slug"]))
        return found

    name = data.get("project")
    root = repository.project_root(name)
    local = repository.snapshot(root, match, detail=action == "details")
    if action in ("summary", "details"):
        local["instances"] = list(hosts)
        if action == "details":
            for remote in local["remotes"]:
                prefix = hosts[remote["instance"]]
                remote["can_link"] = provider.oauth_ready(prefix)
                remote["can_code"] = provider.device_ready(prefix)
                remote["session"] = _get("account", remote["instance"]) is not None
                remote["token"] = bool(provider.setting(prefix, "TOKEN"))

        return local
    if action == "compare":
        base = data.get("base") or ""
        return {"changes": repository.comparison(root, base) if base else [], "commits": repository.history(root, base) if local["head"] else []}
    if action == "commit":
        return {"changes": repository.commit_files(root, data.get("sha"))}
    if action == "diff":
        return repository.patches(root, data.get("scope"), data.get("paths"), data.get("base") or "", data.get("sha") or "")
    remote = next((r for r in local["remotes"] if r["name"] == data.get("remote")), None)
    if not remote:
        raise ValueError("Choose a remote matching a configured provider instance.")
    base, slug = remote["instance"], remote["slug"]
    prefix = hosts[base]
    if action == "authorize":
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        url = provider.begin(base, prefix, state, verifier)
        _put("oauth", state, (base, prefix, verifier), 600)
        return {"url": url}
    if action == "device":
        if not provider.device_ready(prefix):
            raise ValueError("Add the app's client ID to sign in with a code.")
        flow = provider.device_code(base, prefix)
        ticket = secrets.token_urlsafe(24)
        _put("device", ticket, (base, flow.pop("device")), flow["expires_in"])
        return dict(flow, ticket=ticket)
    if action == "poll":
        ticket = data.get("ticket", "")
        pending = _get("device", ticket)
        if not pending or pending[0] != base:
            raise ValueError("This code has expired. Get a new code.")
        try:
            result = provider.device_poll(base, prefix, pending[1])
        except ValueError:
            _get("device", ticket, consume=True)
            raise
        if result.get("pending"):
            return result
        _get("device", ticket, consume=True)
        grant = _expiring(result)
        identity = provider.account(base, grant["token"])
        _put("account", base, grant, _lifetime())
        return identity
    if action == "disconnect":
        _get("account", base, consume=True)
        return {}
    token = _session_token(base, prefix)
    source = "OAuth" if token else "A0 token"
    token = token or provider.setting(prefix, "TOKEN")
    if not token:
        if action == "review":
            return {"account": None, "pulls": [], "allow_push": False}
        raise ValueError("Connect an account first.")
    identity = provider.account(base, token)
    if action == "review":
        return {"account": identity["login"], "source": source, "pulls": provider.pulls(base, slug, token),
                "allow_push": provider.allow_push(prefix) and remote["publishable"]}
    if action not in ("preview", "push") or not provider.allow_push(prefix) or not remote["publishable"]:
        raise ValueError("Publishing requires an enabled HTTPS push destination.")
    if not local["branch"] or not local["head"]:
        raise ValueError("Publishing requires a named branch with a commit.")
    target = dict(project=name, remote=remote["name"], url=remote["url"] + ".git",
                  branch=local["branch"], head=local["head"], account=identity["login"], account_id=identity["id"])
    if action == "preview":
        ticket = secrets.token_urlsafe(24)
        _put("preview", ticket, target, 86400)
        return dict(target, ticket=ticket)
    if _get("preview", data.get("ticket", ""), consume=True) != target:
        raise ValueError("The branch, commit, account or destination changed. Preview again.")
    repository.publish(root, target["url"], target["branch"], target["head"],
                       provider.authorization(identity["login"], token))
    return target
