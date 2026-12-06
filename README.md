# GitHub Projects

Your project's Git work, right beside the chat. See what changed, read every diff, follow the branch's commits and keep an eye on pull requests, checks and reviews, all without leaving Agent Zero v3.

![Working changes and a diff in a floating GitHub window](screenshots/diff.webp)

## What you get

The **GitHub** button below the composer opens a panel in the canvas. It follows the current chat's project, and the menu beside the repository name switches to any other project with a GitHub remote.

**Changes** lists every file you or the agent touched, with line counts. Pick one to read its diff with line numbers and the changed words marked. The other files stay collapsed around it, ready to open in place, and the arrows step through them in order. **Ask for a review** and **Draft a commit message** put a ready request in the chat box.

**Commits** shows the branch's history since a base you choose, the files it changed overall, and each commit's own files. Opening a file shows the rest of that commit collapsed around it.

<img src="screenshots/commits.webp" width="647" alt="Commits since main, with the files changed on the branch">

**Pull requests** lists open pull requests for the selected remote, each with its checks and review state. This branch's request comes first and stays pinned above the tabs, followed by the ones waiting on your review. Once the branch is on GitHub, the panel offers to open one.

<img src="screenshots/pull-requests.webp" width="647" alt="Pull requests with checks and review state">

**Worktrees** lists every worktree of the repository with its uncommitted changes. Open the project that uses one, or copy its path. The branch chip beside the model preset brings the same list to the composer, and jumps to a chat already attached to another worktree.

<img src="screenshots/worktrees.webp" width="647" alt="Worktrees with their branches and changes">

A project without Git can clone its repository from the panel or from **Edit project → Git Repository**. Docked in a narrow canvas, a diff replaces the file list. In a wider canvas or a floating window, they sit side by side.

## Signing in

Everything local works offline with no account. Pull requests need GitHub access, and plugin settings (**Settings → External → GitHub Projects**) walk through both ways to give it, showing what this server has without revealing any values.

- **Sign in with a one-time code.** Choose **Sign in** in the panel, enter the code on GitHub, and the panel uses your own account. Each person signs in from their own browser. This needs the client ID of a GitHub App or OAuth App with **Enable Device Flow** ticked, saved as `GITHUB_PROJECTS_CLIENT_ID` in A0 Secrets.
- **Share a token.** Save a fine-grained personal access token as `GITHUB_PROJECTS_TOKEN`, with Pull requests and Commit statuses read access. Everyone using this Agent Zero shares it. GitHub does not let these tokens read Actions check runs, so checks then show commit statuses only.

<img src="screenshots/sign-in.webp" width="647" alt="Signing in with a one-time code">

A sign-in belongs to the browser session that made it. **Disconnect** ends it, and so do a server restart and the optional **Sign people out after** limit in settings.

<details>
<summary>One-click sign-in instead of a code</summary>

Give your GitHub App a client secret and the callback URL below, then set these values in A0 Secrets or the server environment. Use your real HTTPS address on a hosted instance, and restart after changing the environment.

```text
A0_PROJECTS_PUBLIC_URL=http://localhost:32081
GITHUB_PROJECTS_CLIENT_ID=<app client ID>
GITHUB_PROJECTS_CLIENT_SECRET=<app client secret>
```

With this example, the callback is `http://localhost:32081/usr/plugins/github_projects/webui/callback.html`. When GitHub expires a token, Agent Zero renews it with the grant's refresh token.

</details>

## Publishing a branch

Set `GITHUB_PROJECTS_ALLOW_PUSH=true` in the server environment and the bottom of the panel can push the current branch. **Preview push** shows the account, remote, branch and commit. **Push this commit** then sends only that committed tip to the branch of the same name. A different commit, branch, account or destination needs a fresh preview.

The token or app needs Contents write access, and the remote needs a single HTTPS push URL on github.com. GitHub can still refuse the push for diverged history or branch protection.

## Good to know

- Tokens stay on the server. The browser never sees them, and a sign-in code only works for the browser session that asked for it.
- Diffs come from your local Git, without external diff tools or text conversion filters. Very large diffs stop at 512 KB.
- Hosted features call GitHub directly and follow its access rules and API limits.
- Tests use disposable repositories, synthetic accounts and a local HTTPS Git server. Run `python -m pytest usr/plugins/github_projects/tests` from the Agent Zero root, with Git and OpenSSL installed.

Brand artwork comes from [GitHub Primer Octicons](https://github.com/primer/octicons/blob/main/icons/mark-github-24.svg). The upstream notice is in ARTWORK-LICENSE.
