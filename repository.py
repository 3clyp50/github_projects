"""Read the selected A0 project's checkout. Native Git owns repository state."""
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from helpers import projects

DIFF = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
PROJECT = ("--", ".", ":(exclude,top).a0proj")
LIMIT = 512 * 1024


def git(path, *args, optional=False, env=None, timeout=15):
    environment = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SSL_CERT_FILE") if k in os.environ}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    environment.update(env or {})
    try:
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                              env=environment, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError("Git timed out. Refresh the repository before retrying.") from None
    if proc.returncode and not (optional and proc.returncode == 1):
        raise ValueError("Git could not complete the operation. Check repository access and branch rules.")
    return proc.stdout.decode("utf-8", "replace").rstrip("\n")


def project_root(name):
    name = projects.validate_project_name(name)
    root = Path(projects.get_project_folder(name))
    if root.is_symlink() or not (root / ".a0proj" / "project.json").is_file():
        raise ValueError("Project folder unavailable.")
    return root.resolve()


def _status(path):
    rows = git(path, "status", "--porcelain=v1", "--no-renames", "-z", "--ignore-submodules=dirty", *PROJECT)
    return [dict(state=row[:2], path=row[3:]) for row in rows.split("\0") if row]


def _numstat(output):
    counts = {}
    for row in filter(None, output.split("\0")):
        added, removed, path = row.split("\t", 2)
        counts[path] = dict(added=int(added), removed=int(removed)) if added != "-" else dict(added=None, removed=None)
    return counts


def _lines(path):
    """Line count of an untracked regular text file, None when binary, linked or large."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data[:8000] else data.count(b"\n") + (bool(data) and not data.endswith(b"\n"))


def _files(root, command, *revs):
    names = git(root, *command, *DIFF, "--name-status", "-z", *revs, "--").split("\0")
    counts = _numstat(git(root, *command, *DIFF, "--numstat", "-z", *revs, "--"))
    return [dict(state=state, path=path, **counts.get(path, dict(added=None, removed=None)))
            for state, path in zip(names[::2], names[1::2])]


def _tree(root, head):
    return head or git(root, "hash-object", "-t", "tree", os.devnull)


def _ref(root, base):
    if base not in git(root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").splitlines():
        raise ValueError("Choose a current local or remote-tracking branch.")
    return base


def _commit(root, sha):
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{7,64}", sha):
        raise ValueError("Choose a commit from the list.")
    full = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", sha + "^{commit}", optional=True)
    if not full:
        raise ValueError("Choose a commit from the list.")
    return full


def worktrees(root):
    trees = []
    for record in git(root, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = dict(item.partition(" ")[::2] for item in record.split("\0") if item)
        if "worktree" not in fields or "bare" in fields:
            continue
        path = Path(fields["worktree"])
        trees.append(dict(path=str(path), folder=path.name,
                          branch=fields.get("branch", "").removeprefix("refs/heads/"),
                          head=fields.get("HEAD", "")[:8], current=path == root,
                          project=path.name if path.parent == root.parent and
                          (path / ".a0proj" / "project.json").is_file() else None,
                          locked="locked" in fields, missing="prunable" in fields))
    return trees


def snapshot(root, match, *, detail=False):
    if not (root / ".git").exists():
        return dict(repository=False, remotes=[], branch="", head="", linked=False)
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("This project is not the checkout root.")
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD", optional=True)
    head = git(root, "rev-parse", "--verify", "--quiet", "HEAD", optional=True)
    remotes = []
    aliases = git(root, "remote").splitlines()
    for alias in aliases:
        # Reject option-like aliases before passing them to Git.
        if alias.startswith("-"):
            continue
        fetch = match(git(root, "remote", "get-url", "--", alias))
        if fetch:
            push_urls = git(root, "remote", "get-url", "--push", "--all", "--", alias).splitlines()
            fetch.update(name=alias, publishable=push_urls == [fetch["url"] + ".git"] or
                         push_urls == [fetch["url"]])
            remotes.append(fetch)
    data = dict(repository=True, remotes=remotes, branch=branch, head=head,
                linked=(root / ".git").is_file())
    tracking = git(root, "config", "--get", "branch." + branch + ".remote", optional=True) if branch else ""
    data["primary_remote"] = tracking if tracking in aliases else ("origin" if "origin" in aliases else next(iter(aliases), ""))
    if detail:
        data["trees"] = worktrees(root)
        data["refs"] = git(root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").splitlines()
        primary = data["primary_remote"]
        remote_head = git(root, "symbolic-ref", "--quiet", "refs/remotes/" + primary + "/HEAD", optional=True) if primary else ""
        own = {"refs/heads/" + branch, "refs/remotes/" + primary + "/" + branch}
        data["default_base"] = next((ref for ref in (remote_head, "refs/heads/main", "refs/heads/master",
                                                     "refs/remotes/" + primary + "/main", "refs/remotes/" + primary + "/master")
                                     if ref in data["refs"] and ref not in own), "")
        data["changes"] = _status(root)
        counts = _numstat(git(root, "diff", *DIFF, "--numstat", "-z", _tree(root, head), *PROJECT))
        for change in data["changes"]:
            if change["state"] == "??":
                lines = _lines(root / change["path"])
                change.update(added=lines, removed=0 if lines is not None else None)
            else:
                change.update(counts.get(change["path"], dict(added=None, removed=None)))
        for tree in data["trees"]:
            try:
                tree["dirty"] = len(data["changes"] if tree["current"] else _status(tree["path"]))
            except ValueError:
                tree["dirty"] = None
        tracking = git(root, "for-each-ref", "--format=%(upstream:short)\t%(upstream:track,nobracket)",
                       "refs/heads/" + branch) if branch else ""
        upstream, _, track = tracking.partition("\t")
        ahead, behind = (int(m.group(1)) if (m := re.search(key + r" (\d+)", track)) else 0 for key in ("ahead", "behind"))
        data["upstream"] = dict(name=upstream, ahead=ahead, behind=behind, gone=track == "gone") if upstream else None
    return data


def comparison(root, base):
    return _files(root, ("diff",), _ref(root, base) + "...HEAD")


def history(root, base=""):
    span = (_ref(root, base) + "..HEAD",) if base else ("HEAD",)
    out = git(root, "log", "--no-color", "-n", "100", "--format=%x1e%H%x1f%s%x1f%an%x1f%aI", "--shortstat", *span, "--")
    commits = []
    for record in out.split("\x1e")[1:]:
        line, _, stat = record.partition("\n")
        sha, subject, author, date = line.split("\x1f", 3)
        sums = {kind: int(n) for n, kind in re.findall(r"(\d+) (file|insertion|deletion)", stat)}
        commits.append(dict(sha=sha, subject=subject, author=author, date=date, files=sums.get("file", 0),
                            added=sums.get("insertion", 0), removed=sums.get("deletion", 0)))
    return commits


def commit_files(root, sha):
    return _files(root, ("show", "--format=", "--diff-merges=first-parent"), _commit(root, sha))


def patches(root, scope, paths, base="", sha=""):
    """Unified diffs for files of the working tree, the branch since its base, or one commit.
    Each file carries its own error, and files past a few diff limits are left for a later request."""
    if not isinstance(paths, list) or not 0 < len(paths) <= 100 or not all(isinstance(path, str) and path for path in paths):
        raise ValueError("Choose a file from the list.")
    if scope == "work":
        states = {c["path"]: c["state"] for c in _status(root)}
        command = "diff", *DIFF, _tree(root, git(root, "rev-parse", "--verify", "--quiet", "HEAD", optional=True))
    elif scope == "base":
        command = "diff", *DIFF, _ref(root, base) + "...HEAD"
    elif scope == "commit":
        command = "show", "--format=", "--diff-merges=first-parent", *DIFF, _commit(root, sha)
    else:
        raise ValueError("Choose working changes, a base branch or a commit.")

    def one(path):
        if scope == "work" and path not in states:
            raise ValueError("This file has no working changes. Refresh the list.")
        if scope == "work" and states[path] == "??":
            # Only the exact untracked path Git reported is read, and never through a link.
            if path.endswith("/") or (root / path).is_symlink() or not (root / path).is_file():
                raise ValueError("Untracked folders and links have no line diff.")
            if (root / path).stat().st_size > 4 * LIMIT:
                return dict(patch="", binary=False, truncated=True)
            out = git(root, "diff", "--no-index", *DIFF, "--", os.devnull, path, optional=True)
        else:
            out = git(root, *command, "--", ":(literal)" + path)
        if re.search(r"^(Binary files .* differ|GIT binary patch)$", out, re.M):
            return dict(patch="", binary=True, truncated=False)
        truncated = len(out) > LIMIT
        return dict(patch=out[:out.rfind("\n", 0, LIMIT)] if truncated else out, binary=False, truncated=truncated)

    found, size = {}, 0
    for path in paths:
        if size > 4 * LIMIT:
            break
        try:
            found[path] = one(path)
        except (ValueError, OSError) as exc:
            found[path] = dict(error=str(exc))
        size += len(found[path].get("patch", ""))
    return found


def publish(root, url, branch, oid, authorization):
    # The credential-bearing process uses a disposable repo with no source
    # hooks, remotes, rewrite rules, helpers or inherited Git configuration.
    objects = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    fmt = git(root, "rev-parse", "--show-object-format")
    env = dict(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    if ca := os.getenv("REQUESTS_CA_BUNDLE"):
        env["GIT_SSL_CAINFO"] = ca
    with TemporaryDirectory(prefix="a0-publish-") as tmp:
        env["HOME"] = tmp
        git(tmp, "init", "--bare", "--template=", "--object-format=" + fmt, env=env)
        env.update(GIT_OBJECT_DIRECTORY=str(objects), GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="http.extraHeader", GIT_CONFIG_VALUE_0=authorization)
        git(tmp, "-c", "http.followRedirects=false", "-c", "protocol.allow=never",
            "-c", "protocol.https.allow=always", "push", "--no-verify", "--porcelain",
            "--", url, oid + ":refs/heads/" + branch, env=env, timeout=90)
