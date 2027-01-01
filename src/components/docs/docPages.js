const README = "README.md";

/** README first, then every other page by path (so a module comes before its sub-modules). */
export function sortPages(files) {
  const key = (path) => path.replace(/\.md$/, "");
  return Object.keys(files).sort((a, b) => {
    if (a === README) return -1;
    if (b === README) return 1;
    return key(a) < key(b) ? -1 : 1;
  });
}

/** Title shown in the page list: the page's first heading, else its file name. */
export function pageTitle(path, markdown) {
  if (path === README) return "Overview";
  const heading = /^#\s+(.+)$/m.exec(markdown || "")?.[1];
  if (heading) return heading.replace(/`/g, "").trim();
  return path.replace(/^modules\//, "").replace(/\.md$/, "").replace(/__/g, "/");
}

/** Resolve a relative Markdown link against the page it appears on. Returns a path into `files`, or null. */
export function resolveLink(href, fromPath, files) {
  const target = decodeURIComponent(href.split("#")[0].split("?")[0]);
  if (!target) return null;
  const parts = target.startsWith("/") ? [] : fromPath.split("/").slice(0, -1);
  for (const part of target.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") parts.pop();
    else parts.push(part);
  }
  const resolved = parts.join("/");
  return resolved in files ? resolved : null;
}

/** All pages in one Markdown file, for download. */
export function bundlePages(files) {
  return sortPages(files).map((name) => `<!-- ${name} -->\n\n${files[name]}`).join("\n\n---\n\n");
}
