import { store } from "/usr/plugins/github_projects/webui/store.js";

export default async function registerGitHubSurface(surfaces) {
  surfaces.registerSurface({
    id: "github",
    title: "GitHub",
    image: "/usr/plugins/github_projects/webui/brand.svg",
    order: 40,
    modalPath: "/usr/plugins/github_projects/webui/repository.html",
    async open(payload = {}) {
      if (payload.project) await store.load(payload.project);
    },
  });
}
