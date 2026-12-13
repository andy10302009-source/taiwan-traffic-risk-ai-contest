/** Subpath deploy helper (e.g. /III_Demo/Andy/traffic). Safe no-op at site root. */
(function () {
  if (!window.APP_BASE) {
    const m = (location.pathname || "").match(/^(\/III_Demo\/Andy\/traffic)(?=\/|$)/);
    if (m) window.APP_BASE = m[1];
  }
  const b = String(window.APP_BASE || "").replace(/\/$/, "");
  window.APP_BASE = b;

  // Ensure <base> exists even if HTML bootstrap was skipped
  if (b && !document.querySelector("base")) {
    const el = document.createElement("base");
    el.href = b + "/";
    document.head.insertBefore(el, document.head.firstChild);
  }

  window.appPath = function appPath() {
    let p = location.pathname || "/";
    if (b && (p === b || p.startsWith(b + "/"))) {
      p = p.slice(b.length) || "/";
    }
    p = p.split("?")[0] || "/";
    if (p.length > 1 && p.endsWith("/")) p = p.replace(/\/+$/, "") || "/";
    if (!p) p = "/";
    return p;
  };

  function needsPrefix(p) {
    return (
      p === "/" ||
      p.startsWith("/traffic") ||
      p.startsWith("/vision") ||
      p.startsWith("/api") ||
      p.startsWith("/static") ||
      p.startsWith("/media") ||
      p.startsWith("/media-yolo") ||
      p.startsWith("/docs") ||
      p.startsWith("/openapi")
    );
  }

  window.resolveAppHref = function resolveAppHref(page) {
    const raw = page == null || page === "" ? "/" : String(page);
    if (/^https?:\/\//i.test(raw) || raw.startsWith("//") || raw.startsWith("#")) return raw;
    let p = raw.startsWith("/") ? raw : "/" + raw;
    if (!b) return p;
    if (p === b || p.startsWith(b + "/")) return p;
    if (needsPrefix(p)) return p === "/" ? b + "/" : b + p;
    return p;
  };

  function rewriteAttr(el, attr) {
    if (!b || !el || !el.getAttribute) return;
    const v = el.getAttribute(attr);
    if (!v || !v.startsWith("/") || v.startsWith("//")) return;
    if (v === b || v.startsWith(b + "/")) return;
    if (needsPrefix(v)) el.setAttribute(attr, v === "/" ? b + "/" : b + v);
  }

  function rewriteDom(root) {
    if (!b) return;
    const scope = root || document;
    scope.querySelectorAll("a[href], link[href], script[src], img[src], source[src], video[src]").forEach((el) => {
      if (el.hasAttribute("href")) rewriteAttr(el, "href");
      if (el.hasAttribute("src")) rewriteAttr(el, "src");
    });
  }

  if (!window.__APP_BASE_FETCH_PATCHED__) {
    window.__APP_BASE_FETCH_PATCHED__ = true;
    const orig = window.fetch.bind(window);
    function rewrite(url) {
      if (typeof url !== "string") return url;
      if (!url.startsWith("/") || url.startsWith("//")) return url;
      if (!b) return url;
      if (url === b || url.startsWith(b + "/")) return url;
      if (needsPrefix(url)) return url === "/" ? b + "/" : b + url;
      return url;
    }
    window.fetch = function (input, init) {
      if (typeof input === "string") input = rewrite(input);
      else if (input && typeof input.url === "string") {
        const u = rewrite(input.url);
        if (u !== input.url) input = new Request(u, input);
      }
      return orig(input, init);
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => rewriteDom(document));
  } else {
    rewriteDom(document);
  }
})();
