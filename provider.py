"""Configured service origins and minimal OAuth/HTTP transport."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import re
from urllib.parse import urlencode, urlsplit

import requests
from helpers.secrets import SecretsManager

PROVIDER = "github"
PLUGIN = "github_projects"
LABEL = "GitHub"
# Agent Zero's OAuth App. Client IDs are public, and the code sign-in needs no secret.
APP_CLIENT_ID = ""
CALLBACK_PATH = "/usr/plugins/" + PLUGIN + "/webui/callback.html"


def configured():
    return {"https://github.com": "GITHUB_PROJECTS"}


def match_remote(value, hosts):
    try:
        return _match_remote(value, hosts)
    except ValueError:
        return None


def _match_remote(value, hosts):
    if re.match(r"^git@[\w.-]+:", value):
        host, path = value[4:].split(":", 1)
        value = "ssh://git@" + host + "/" + path
    parsed = urlsplit(value)
    if (parsed.scheme not in ("https", "ssh") or not parsed.hostname or parsed.password is not None
        or (parsed.username is not None and (parsed.scheme != "ssh" or parsed.username != "git"))
        or parsed.query or parsed.fragment):
        return None
    for base in hosts:
        site = urlsplit(base)
        if parsed.hostname != site.hostname:
            continue
        if parsed.scheme == "https" and (parsed.port or 443) != (site.port or 443):
            continue
        prefix = site.path.rstrip("/") + "/"
        if parsed.path.startswith(prefix):
            path = parsed.path[len(prefix):]
        else:
            continue
        slug = path.removesuffix(".git")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug, re.ASCII) or any(p in (".", "..") for p in slug.split("/")):
            continue
        return dict(instance=base, slug=slug, url=base + "/" + slug)
    return None


def setting(prefix, key):
    if not prefix:
        return ""
    name = prefix + "_" + key
    return os.getenv(name) or SecretsManager.get_instance().load_secrets().get(name, "")


def source(prefix, key):
    """Where a credential is configured, without revealing it."""
    if prefix and os.getenv(prefix + "_" + key):
        return "environment"
    return "A0 Secrets" if setting(prefix, key) else ""


def redirect_uri():
    base = os.getenv("A0_PROJECTS_PUBLIC_URL", "").rstrip("/")
    parsed = urlsplit(base)
    if not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment or not (
            parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("Configure A0_PROJECTS_PUBLIC_URL for OAuth.")
    return base + CALLBACK_PATH


def oauth_ready(prefix):
    return bool(os.getenv("A0_PROJECTS_PUBLIC_URL") and setting(prefix, "CLIENT_ID") and
                setting(prefix, "CLIENT_SECRET"))


def begin(base, prefix, state, verifier):
    client = setting(prefix, "CLIENT_ID")
    if not client or not setting(prefix, "CLIENT_SECRET"):
        raise ValueError("Configure this instance's OAuth application first.")
    args = dict(client_id=client, redirect_uri=redirect_uri(), state=state,
                code_challenge_method="S256", code_challenge=base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
    return base + "/login/oauth/authorize?" + urlencode(args)


def allow_push(prefix):
    return bool(prefix) and os.getenv(prefix + "_ALLOW_PUSH", "").lower() == "true"


def request(url, *, token=None, form=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with requests.Session() as client:
            client.trust_env = False
            response = client.request("POST" if form else "GET", url, headers=headers, data=form,
                                      allow_redirects=False, timeout=(5, 15),
                                      verify=os.getenv("REQUESTS_CA_BUNDLE") or True)
        if not 200 <= response.status_code < 300:
            raise ValueError(f"{LABEL} returned HTTP {response.status_code}. Check account and repository access.")
        return response.json()
    except requests.RequestException:
        raise ValueError(f"Could not contact {LABEL}. Check the instance URL and network.") from None


def client_id(prefix):
    """This server's own app, else the one Agent Zero publishes."""
    return setting(prefix, "CLIENT_ID") or APP_CLIENT_ID


def device_ready(prefix):
    return bool(client_id(prefix))


def device_code(base, prefix):
    try:
        result = request(base + "/login/device/code", form=dict(client_id=client_id(prefix), scope="repo"))
    except ValueError:
        result = {}
    if not result.get("device_code") or not result.get("user_code"):
        raise ValueError(f"{LABEL} did not issue a sign-in code. Check the app's client ID and enable Device Flow.")
    return dict(device=result["device_code"], code=result["user_code"], url=base + "/login/device",
                expires_in=int(result.get("expires_in") or 900), interval=int(result.get("interval") or 5))


def device_poll(base, prefix, device):
    """A grant once the code is approved, or the wait before asking again."""
    result = request(base + "/login/oauth/access_token", form=dict(
        client_id=client_id(prefix), device_code=device,
        grant_type="urn:ietf:params:oauth:grant-type:device_code"))
    error = result.get("error")
    if error in ("authorization_pending", "slow_down"):
        return dict(pending=True, interval=int(result.get("interval") or 0))
    if not result.get("access_token"):
        raise ValueError({"expired_token": "The code expired. Get a new code.",
                          "access_denied": "Sign-in was cancelled on " + LABEL + ".",
                          "device_flow_disabled": "Enable Device Flow in the " + LABEL + " app settings."
                          }.get(error, "Sign-in did not complete. Get a new code."))
    return dict(token=result["access_token"], refresh=result.get("refresh_token") or "",
                expires_in=int(result.get("expires_in") or 0))


def exchange(base, prefix, code, verifier):
    return grant(base, prefix, dict(code=code, code_verifier=verifier, redirect_uri=redirect_uri(),
                                    grant_type="authorization_code"))


def renew(base, prefix, refresh_token):
    return grant(base, prefix, dict(refresh_token=refresh_token, grant_type="refresh_token"))


def grant(base, prefix, form):
    form["client_id"] = setting(prefix, "CLIENT_ID")
    secret = setting(prefix, "CLIENT_SECRET")
    if secret:
        form["client_secret"] = secret
    result = request(base + "/login/oauth/access_token", form=form)
    if not result.get("access_token"):
        raise ValueError("Authorization expired or was declined. Connect again.")
    return dict(token=result["access_token"], refresh=result.get("refresh_token") or "",
                expires_in=int(result.get("expires_in") or 0))


def api(base):
    return "https://api.github.com"


def account(base, token):
    identity = request(api(base) + "/user", token=token)
    return dict(login=identity["login"], id=str(identity["id"]))


def _optional(url, token):
    """A read the credential may lack permission for. None keeps the rest of the list."""
    try:
        return request(url, token=token)
    except ValueError:
        return None


PAGE = "per_page=" if PROVIDER == "github" else "limit="
PASSED = {"success", "neutral", "skipped"}
PENDING = {"pending", "queued", "in_progress", "waiting", "requested", None}


def checks(base, slug, token, sha):
    """Latest commit statuses and check runs of a commit, counted as passed, failed and pending."""
    commit = api(base) + "/repos/" + slug + "/commits/" + sha
    status = _optional(commit + "/status", token)
    runs = _optional(commit + "/check-runs?" + PAGE + "100", token) if PROVIDER == "github" else None
    if status is None and runs is None:
        return None
    states = [s.get("state") or s.get("status") for s in (status or {}).get("statuses") or []]
    states += [r.get("conclusion") if r.get("status") == "completed" else "pending"
               for r in (runs or {}).get("check_runs") or []]
    counts = dict(passed=0, failed=0, pending=0)
    for state in states:
        counts["passed" if state in PASSED else "pending" if state in PENDING else "failed"] += 1
    return counts


def review(base, slug, token, number, requested):
    """Each reviewer's latest verdict folded into changes, approved, requested or empty."""
    rows = _optional(api(base) + "/repos/" + slug + "/pulls/" + str(number) + "/reviews?" + PAGE + "100", token)
    if not isinstance(rows, list):
        return None
    latest = {}
    for row in rows:
        state = "DISMISSED" if row.get("dismissed") else row.get("state")
        if state in ("APPROVED", "CHANGES_REQUESTED", "REQUEST_CHANGES", "DISMISSED"):
            latest[(row.get("user") or {}).get("login")] = state
    verdicts = set(latest.values())
    if verdicts & {"CHANGES_REQUESTED", "REQUEST_CHANGES"}:
        return "changes"
    return "approved" if "APPROVED" in verdicts else "requested" if requested else ""


def _pull(base, slug, token, row):
    url = base + "/" + slug + ("/pull/" if PROVIDER == "github" else "/pulls/") + str(row["number"])
    reviewers = [user.get("login", "") for user in row.get("requested_reviewers") or []]
    sha = row["head"].get("sha")
    return dict(number=row["number"], title=row["title"], head=row["head"].get("label") or row["head"]["ref"],
                base=row["base"]["ref"], url=url, author=(row.get("user") or {}).get("login", ""),
                draft=bool(row.get("draft")), updated=row.get("updated_at", ""), reviewers=reviewers,
                checks=checks(base, slug, token, sha) if sha else None, checks_url=url + "/checks" if PROVIDER == "github" else url,
                review=review(base, slug, token, row["number"], reviewers))


def pulls(base, slug, token):
    rows = request(api(base) + "/repos/" + slug + "/pulls?state=open&" + PAGE + "20", token=token)
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(lambda row: _pull(base, slug, token, row), rows[:20]))


def authorization(login, token):
    user = "x-access-token"
    return "Authorization: Basic " + base64.b64encode((user + ":" + token).encode()).decode()
