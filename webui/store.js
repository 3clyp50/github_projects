import { createStore } from "/js/AlpineStore.js";
import { callJsonApi } from "/js/api.js";
import { toastFrontendError, toastFrontendSuccess } from "/components/notifications/notification-store.js";
import { store as pluginSettings } from "/components/plugins/plugin-settings-store.js";

const plugin = "github_projects";
const surface = "github";
const endpoint = "/plugins/github_projects/forge";
const requests = new Map();
const checked = new Map();
// Patch replies by scope and file. Commits never change; other scopes keep until the next refresh.
const patches = new Map();
let preferences;
let lastPreferences = 0;
const error = e => toastFrontendError(e.message || "Repository unavailable", "GitHub Projects");
const states = { M: "Modified", A: "Added", D: "Deleted", T: "Type changed", U: "Untracked", "!": "Conflict" };
const units = [["year", 31536e6], ["month", 2592e6], ["week", 6048e5], ["day", 864e5], ["hour", 36e5], ["minute", 6e4]];
const relative = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

async function call(action, project, more = {}) {
  const result = await callJsonApi(endpoint, { action, project, ...more });
  if (!result?.ok) throw new Error(result?.error || "Repository unavailable");
  return result.data;
}

// Unified diff to rows with old/new line numbers; paired edits get word-level marks.
function parse(patch) {
  const rows = [];
  let a = 0, b = 0, body = false;
  for (const line of patch.split("\n")) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)/.exec(line);
    if (hunk) {
      [a, b] = [+hunk[1], +hunk[2]];
      // A file's opening hunk needs no separator band unless it carries scope text.
      if (body || a > 1 || b > 1 || hunk[3]) rows.push({ kind: "hunk", parts: [hunk[3], "", ""] });
      body = true;
      continue;
    }
    if (!body) continue;
    const text = line.slice(1);
    if (line[0] === "+") rows.push({ kind: "add", b: b++, parts: [text, "", ""] });
    else if (line[0] === "-") rows.push({ kind: "del", a: a++, parts: [text, "", ""] });
    else if (line[0] === " ") rows.push({ kind: "ctx", a: a++, b: b++, parts: [text, "", ""] });
    else if (line[0] === "\\") rows.push({ kind: "note", parts: [line.slice(2), "", ""] });
  }
  for (let i = 0; i < rows.length;) {
    if (rows[i].kind !== "del") { i++; continue; }
    let j = i; while (rows[j]?.kind === "del") j++;
    let k = j; while (rows[k]?.kind === "add") k++;
    for (let x = 0; x < Math.min(j - i, k - j); x++) mark(rows[i + x], rows[j + x]);
    i = Math.max(k, i + 1);
  }
  return Object.freeze(rows);
}

function mark(del, add) {
  const [a, b] = [del.parts[0], add.parts[0]];
  let p = 0, s = 0;
  while (p < a.length && p < b.length && a[p] === b[p]) p++;
  while (s < a.length - p && s < b.length - p && a.at(-1 - s) === b.at(-1 - s)) s++;
  if (p + s < 3) return;
  del.parts = [a.slice(0, p), a.slice(p, a.length - s), a.slice(a.length - s)];
  add.parts = [b.slice(0, p), b.slice(p, b.length - s), b.slice(b.length - s)];
}

const escape = text => text.replace(/[&<>]/g, c => c === "&" ? "&amp;" : c === "<" ? "&lt;" : "&gt;");

// One string per file: a bound element per line made long diffs slow to open.
function markup(rows, limit) {
  let out = "";
  for (const { kind, a, b, parts: [before, changed, after] } of rows.slice(0, limit)) {
    const hunk = kind === "hunk";
    out += `<div class="forge-line ${kind}"><span class="gutter"><span>${hunk ? "⋯" : a ?? ""}</span><span>${hunk ? "" : b ?? ""}</span></span>` +
      `<span class="code">${escape(before)}${changed ? `<mark>${escape(changed)}</mark>` : ""}${escape(after)}</span></div>`;
  }
  return out;
}

export const store = createStore(plugin, {
  projects: {}, project: "", details: null, remote: "", review: null, preview: null,
  base: "", compared: null, comparing: false, busy: "", generation: 0, pushed: "",
  device: null, tab: "changes", commits: null, expanded: "", commitFiles: {}, diff: null, repositories: null, chatProject: "", loading: false,

  visibility: {},
  observe(name, part) {
    if (!name) return;
    queueMicrotask(async () => {
      try {
        if (Date.now() - lastPreferences >= 15000) {
          if (!preferences) preferences = call("visibility").then(data => {
            this.visibility = data;
            lastPreferences = Date.now();
          }).finally(() => { preferences = null; });
          await preferences;
        }
        if (this.visibility[part]) await this.summary(name);
      } catch { /* A missing plugin or project hides the affordance. */ }
    });
  },
  async summary(name, force = false) {
    if (!name || (!force && Date.now() - (checked.get(name) || 0) < 15000)) return;
    if (requests.has(name)) return requests.get(name);
    checked.set(name, Date.now());
    const req = call("summary", name).then(data => { this.projects[name] = data; })
      .finally(() => requests.delete(name));
    requests.set(name, req);
    return req;
  },
  visible(name, part) {
    const data = this.projects[name];
    if (!this.visibility[part] || !data) return false;
    if (part === "project_action") return true;
    if (part === "sidebar") return data.linked && data.remotes.some(r => r.name === data.primary_remote);
    return data.remotes.length > 0;
  },
  branch(name) {
    const data = this.projects[name];
    return data?.branch || (data?.head ? "Detached " + data.head.slice(0, 7) : "GitHub");
  },
  selectorLabel(name) {
    const data = this.projects[name];
    const secondary = data?.remotes[0];
    return secondary && !data.remotes.some(r => r.name === data.primary_remote)
      ? this.branch(name) + " · " + secondary.name : this.branch(name);
  },
  async inspect(name) {
    try {
      const data = await call("details", name);
      this.projects[name] = data;
      return data;
    } catch (e) { error(e); return null; }
  },
  async copy(text, message = "Path copied") {
    try { await navigator.clipboard.writeText(text); toastFrontendSuccess(message, "GitHub"); }
    catch (e) { error(e); }
  },
  settings() {
    pluginSettings.openConfig(plugin).catch(error);
  },
  setup: null,
  async checkAccess() {
    try { this.setup = await call("access"); }
    catch (e) { this.setup = { error: e.message, instances: [] }; }
  },
  async openSecrets() {
    const { store: settings } = await import("/components/settings/settings-store.js");
    await settings.open("external", "section-secrets");
    await this.checkAccess();
  },
  file({ state, path, added = null, removed = null }) {
    const [x, y = " "] = state;
    const code = state === "??" ? "U" : /U|AA|DD/.test(state) ? "!" : x.trim() || y.trim();
    const staged = state.length === 2 && !"U!".includes(code) && x !== " " ? (y === " " ? "Staged" : "Partly staged") : "";
    const cut = path.replace(/\/$/, "").lastIndexOf("/") + 1;
    return { path, code, staged, added, removed, label: [states[code] || "Changed", staged].filter(Boolean).join(" · "),
             dir: path.slice(0, cut), name: path.slice(cut) };
  },
  files(list) { return (list || []).map(c => this.file(c)); },
  totals(list) {
    return (list || []).reduce((sum, f) => ({ added: sum.added + (f.added || 0), removed: sum.removed + (f.removed || 0) }), { added: 0, removed: 0 });
  },
  refGroups() {
    if (!this.details?.refs) return [];
    const current = "refs/heads/" + this.details.branch;
    const refs = this.details.refs.filter(ref => ref !== current && !ref.endsWith("/HEAD"));
    return [["Local branches", "refs/heads/"], ["Remote branches", "refs/remotes/"]]
      .map(([label, prefix]) => ({ label, refs: refs.filter(r => r.startsWith(prefix)).map(r => [r, r.slice(prefix.length)]) }))
      .filter(group => group.refs.length);
  },
  when(iso) {
    const delta = Date.parse(iso) - Date.now();
    if (Number.isNaN(delta)) return "";
    const [unit, size] = units.find(([, size]) => Math.abs(delta) >= size) || units.at(-1);
    return relative.format(Math.round(delta / size), unit);
  },
  ownBranch(pr) {
    const branch = this.details.branch;
    return !!branch && (pr.head === branch || pr.head === this.selected().slug.split("/")[0] + ":" + branch);
  },
  currentPull() {
    return this.details?.branch && this.review?.pulls.find(pr => this.ownBranch(pr));
  },
  title() {
    return this.repositories?.find(r => r.name === this.project)?.title || this.project;
  },
  async ask(text) {
    const { store: input } = await import("/components/chat/input/input-store.js");
    input.message = text;
    input.focus();
  },
  mine(pr) {
    return !!this.review?.account && !!pr.reviewers?.includes(this.review.account);
  },
  pulls() {
    const rank = pr => this.ownBranch(pr) ? 0 : this.mine(pr) ? 1 : 2;
    return [...this.review?.pulls || []].sort((a, b) => rank(a) - rank(b));
  },
  checks(pr) {
    const c = pr.checks;
    const total = c ? c.passed + c.failed + c.pending : 0;
    if (!total) return null;
    const title = [c.failed && c.failed + " failing", c.pending && c.pending + " running", c.passed && c.passed + " passed"].filter(Boolean).join(", ");
    if (c.failed) return { tone: "fail", icon: "close", label: c.failed + " failing", title };
    if (c.pending) return { tone: "wait", icon: "pending", label: c.pending + " running", title };
    return { tone: "pass", icon: "check", label: c.passed + "/" + total, title };
  },
  verdict(pr) {
    if (pr.review === "changes") return { tone: "fail", label: "Changes requested" };
    if (pr.review === "approved") return { tone: "pass", label: "Approved" };
    if (pr.review === "requested") return this.mine(pr) ? { tone: "accent", label: "Needs your review" } : { tone: "", label: "Review requested" };
    return null;
  },
  newPull() {
    const { branch } = this.details;
    const remote = this.selected();
    const published = this.details.refs.includes("refs/remotes/" + this.remote + "/" + branch) || this.pushed === this.remote + ":" + branch;
    if (!branch || !remote || !this.review?.account || !published || this.review.pulls.some(pr => this.ownBranch(pr))) return "";
    return remote.url + "/compare/" + branch.split("/").map(encodeURIComponent).join("/") + "?expand=1";
  },
  async openFile(f) {
    const tree = this.details.trees.find(t => t.current);
    if (!tree || f.code === "D") return;
    const path = tree.path + "/" + f.path;
    try {
      const [{ select }, { store: editor }] = await Promise.all([import("/js/surfaces.js"), import("/plugins/_editor/webui/editor-store.js")]);
      await select("editor", { path, source: "file-browser" });
      if ((editor.session?.path || editor.session?.document?.path) !== path && !await editor.openPath(path, { source: "file-browser" }))
        throw new Error(editor.error || "This file could not be opened.");
    } catch (e) { error(e); }
  },
  async connect(url) {
    const result = await callJsonApi("projects", { action: "connect_git", name: this.project, git_url: url.trim() });
    if (!result?.ok) throw new Error(result?.error || "Could not clone the repository.");
    this.repositories = null;
    await this.load(this.project);
  },
  async editProject() {
    const { store: projects } = await import("/components/projects/projects-store.js");
    if (projects.selectedProject?.name !== this.project) projects.openEditModal(this.project);
  },
  access() {
    const remote = this.selected();
    if (!remote) return "";
    return this.review?.source || (remote.session ? "OAuth" : remote.token ? "A0 token" : "");
  },
  async open(name) {
    if (!name) return;
    const { select } = await import("/js/surfaces.js");
    await select(surface, { project: name });
  },
  follow(name) {
    if (!name || name === this.chatProject) return;
    this.chatProject = name;
    queueMicrotask(() => this.load(name));
  },
  async listRepositories() {
    try { this.repositories = await call("repositories"); }
    catch (e) { this.repositories = []; error(e); }
  },
  async load(name, keep = false) {
    if (!name) return;
    const generation = ++this.generation;
    if (!keep || name !== this.project) {
      this.details = this.review = this.preview = this.compared = this.commits = this.diff = this.device = null;
      this.base = this.remote = this.pushed = this.expanded = "";
      this.commitFiles = {};
      this.tab = "changes";
    }
    this.project = name;
    this.busy = "";
    this.loading = true;
    const data = await this.inspect(name);
    if (generation !== this.generation) return;
    this.loading = false;
    if (data) this.show(data, keep);
    if (!this.repositories) this.listRepositories();
  },
  refresh() {
    return this.load(this.project, true);
  },
  show(data, keep = false) {
    this.details = data;
    if (!keep || !data.remotes.some(r => r.name === this.remote))
      this.remote = (data.remotes.find(r => r.name === data.primary_remote) || data.remotes[0])?.name || "";
    if (!keep || !data.refs?.includes(this.base)) this.base = data.default_base || "";
    for (const key of patches.keys()) if (!key.startsWith('["commit"')) patches.delete(key);
    if (this.diff?.scope === "work") {
      const { path, open } = this.diff, list = this.files(data.changes), file = list.find(f => f.path === path);
      this.diff = null;
      if (file) { this.openDiff(file, list, "work"); list.forEach(f => open[f.path] && this.expand(f.path, true)); }
    }
    if (!data.repository) return;
    this.compare();
    if (this.access()) this.run("review");
  },
  selected() { return this.details?.remotes.find(r => r.name === this.remote); },
  resetRemote() {
    this.generation++;
    this.review = this.preview = this.device = null;
    this.busy = "";
    if (this.access()) this.run("review");
  },
  async compare() {
    const { project, base } = this;
    this.compared = this.commits = null;
    this.expanded = "";
    if (!this.details?.head) return;
    this.comparing = true;
    try {
      const data = await call("compare", project, { base });
      if (project === this.project && base === this.base) [this.compared, this.commits] = [base ? data.changes : null, data.commits];
    } catch (e) { error(e); }
    finally { if (base === this.base) this.comparing = false; }
  },
  async toggleCommit(sha) {
    this.expanded = this.expanded === sha ? "" : sha;
    if (!this.expanded || this.commitFiles[sha]) return;
    try { this.commitFiles[sha] = (await call("commit", this.project, { sha })).changes; }
    catch (e) { this.expanded = ""; error(e); }
  },
  // One diff view per file list: the chosen file opens, its siblings stay collapsed until asked for.
  openDiff(file, list, scope, sha = "") {
    const base = scope === "base" ? this.base : "";
    const key = JSON.stringify([this.project, scope, base, sha]);
    if (this.diff?.key !== key) this.diff = { key, scope, base, sha, list, path: "", open: {}, files: {}, jump: 0, from: 0, to: 0 };
    else this.diff.list = list;
    const at = list.findIndex(f => f.path === file.path);
    // Long lists render a window of files around the chosen one; the rest are a click away.
    if (at < this.diff.from || at >= this.diff.to) Object.assign(this.diff, { from: Math.max(0, at - 15), to: at + 16 });
    this.diff.path = file.path;
    this.diff.jump++;
    this.expand(file.path, true);
    this.warm([...list.slice(at), ...list.slice(0, at)], scope, sha);
  },
  // One request for every uncached file of a list, sent when the pointer or focus first reaches it.
  warm(list, scope, sha = "") {
    return this.patch(scope, sha, list.map(f => f.path));
  },
  patch(scope, sha, paths) {
    const project = this.project, base = scope === "base" ? this.base : "";
    const key = path => JSON.stringify([scope, project, base, sha, path]);
    const missing = paths.filter(path => !patches.has(key(path))).slice(0, 60);
    if (missing.length) {
      const reply = call("diff", project, { scope, base, sha, paths: missing });
      for (const path of missing) {
        const pending = reply.then(found => found[path] || (patches.delete(key(path)), null),
          e => { patches.delete(key(path)); throw e; });
        pending.catch(() => {});
        patches.set(key(path), pending);
      }
      while (patches.size > 500) patches.delete(patches.keys().next().value);
    }
    return patches.get(key(paths[0]));
  },
  async expand(path, open = !this.diff.open[path]) {
    const diff = this.diff;
    diff.open[path] = open;
    if (!open || diff.files[path]) return;
    diff.files[path] = { rows: null, limit: 1500, binary: false, truncated: false, error: "" };
    const entry = diff.files[path];
    try {
      // A file left out of a full batch reply is asked for again on its own.
      const data = await this.patch(diff.scope, diff.sha, [path]) || await this.patch(diff.scope, diff.sha, [path]);
      if (data.error) throw new Error(data.error);
      Object.assign(entry, { rows: parse(data.patch), binary: data.binary, truncated: data.truncated });
    } catch (e) { entry.error = e.message; }
  },
  lines(d) { return markup(d.rows, d.limit); },
  step(offset) {
    const { list, path, scope, sha } = this.diff;
    const next = list[list.findIndex(f => f.path === path) + offset];
    if (next) this.openDiff(next, list, scope, sha);
  },
  position() {
    const { list, path } = this.diff;
    return list.findIndex(f => f.path === path) + 1 + " of " + list.length;
  },
  diffTitle() {
    const { scope, sha, base } = this.diff;
    if (scope === "commit") return this.commits?.find(c => c.sha === sha)?.subject || sha.slice(0, 7);
    return scope === "base" ? "Changes since " + base.replace(/^refs\/(heads|remotes)\//, "") : "Working changes";
  },
  signIn() {
    return this.run(this.selected()?.can_link ? "authorize" : "device");
  },
  pollDevice(generation) {
    const flow = this.device;
    setTimeout(async () => {
      if (this.device !== flow || generation !== this.generation) return;
      try {
        const result = await call("poll", this.project, { remote: this.remote, ticket: flow.ticket });
        if (this.device !== flow || generation !== this.generation) return;
        if (result.pending) {
          if (result.interval) flow.interval = result.interval;
          return this.pollDevice(generation);
        }
        this.device = null;
        this.selected().session = true;
        toastFrontendSuccess("Signed in as " + result.login, "GitHub");
        this.run("review");
      } catch (e) { if (this.device === flow) flow.error = e.message; }
    }, flow.interval * 1000);
  },
  async run(action) {
    if (this.busy) return;
    const generation = this.generation;
    const remote = this.selected();
    let authWindow;
    if (action === "authorize") {
      authWindow = window.open("about:blank", "_blank");
      if (!authWindow) { error(new Error("Allow a sign-in tab and try again.")); return; }
      authWindow.opener = null;
    }
    this.busy = action;
    try {
      const result = await call(action, this.project, {
        remote: this.remote, ticket: this.preview?.ticket
      });
      if (generation !== this.generation) { authWindow?.close(); return; }
      if (action === "review") this.review = result;
      if (action === "authorize") {
        const channel = new BroadcastChannel("github_projects:" + new URL(result.url).searchParams.get("state"));
        const timer = setTimeout(() => channel.close(), 600000);
        channel.onmessage = () => {
          clearTimeout(timer);
          channel.close();
          remote.session = true;
          if (generation === this.generation) this.run("review");
        };
        authWindow.location.replace(result.url);
      }
      if (action === "disconnect") {
        remote.session = false;
        this.review = this.preview = null;
        queueMicrotask(() => this.access() && this.run("review"));
      }
      if (action === "preview") this.preview = result;
      if (action === "device") {
        this.device = { ...result, error: "" };
        this.pollDevice(generation);
      }
      if (action === "push") {
        this.pushed = this.remote + ":" + result.branch;
        toastFrontendSuccess("Pushed " + result.branch, "GitHub");
      }
    } catch (e) { authWindow?.close(); error(e); }
    finally {
      if (generation === this.generation) {
        this.busy = "";
        if (action === "push") this.preview = null;
      }
    }
  }
});
