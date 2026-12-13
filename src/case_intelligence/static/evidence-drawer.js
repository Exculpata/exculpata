(() => {
  const drawer = document.querySelector("[data-evidence-root]");
  if (!drawer) return;
  const root = new URL(drawer.dataset.evidenceRoot, location.href);
  const sources = new URL("sources/", root);
  const evidence = new URL("evidence/", root);
  const pins = new URL("notebook/from-support/", root);
  const panes = drawer.querySelector(".evidence-panes");
  const title = drawer.querySelector("[data-evidence-title]");
  const compare = drawer.querySelector("[data-compare]");
  const picker = document.createElement("select");
  picker.setAttribute("aria-label", "Choose a second passage");
  compare.before(picker);
  picker.hidden = true;
  let opener;
  const narrow = matchMedia("(max-width: 760px)");

  function target(link) {
    const url = new URL(link.href);
    if (url.origin !== location.origin || link.hasAttribute("download")) return;
    const result = link.closest(".find-document");
    if (result && !url.searchParams.has("unit")) link = result.querySelector("a.find-location") || link;
    const source = new URL(link.href);
    const token = source.pathname === root.pathname.slice(0, -1) ? source.searchParams.get("support") :
      (link.hasAttribute("data-evidence") || result) && source.pathname.startsWith(sources.pathname) &&
      source.pathname.slice(sources.pathname.length);
    if (!token || !/^(?:[a-f0-9]{32}|[a-f0-9]{40})$/.test(token)) return;
    const destination = new URL(token, evidence);
    const range = link.closest("[data-window-start]")?.dataset;
    const params = {
      unit: source.searchParams.get("unit"), play: source.searchParams.get("play"),
      digest: link.closest("[data-excerpt-digest]")?.dataset.excerptDigest || source.searchParams.get("digest"),
      start: range?.windowStart, end: range?.windowEnd,
    };
    for (const [key, value] of Object.entries(params)) {
      if (value) destination.searchParams.set(key, value);
    }
    return destination.href;
  }

  function stopComparison() {
    if (panes.children.length === 2) panes.lastElementChild.remove();
    compare.textContent = "Compare";
    compare.setAttribute("aria-pressed", "false");
    picker.hidden = true;
    picker.replaceChildren();
    title.textContent = "Source";
    document.body.classList.remove("evidence-comparing");
    drawer.classList.remove("is-comparing");
  }

  function close() {
    stopComparison();
    drawer.hidden = true;
    document.body.classList.remove("evidence-open");
    panes.replaceChildren();
    if (drawer.id) {
      drawer.removeAttribute("id");
      history.replaceState(null, "", drawer.querySelector("[data-close-evidence]").href);
    }
    (opener?.isConnected ? opener : document.getElementById("main-content"))?.focus({ preventScroll: true });
  }

  function activate(pane) {
    pane.focus({ preventScroll: true });
    const reader = pane.querySelector(".evidence-content");
    const marker = reader.querySelector(".evidence-page mark, .support-excerpt mark");
    const reveal = () => {
      if (marker) reader.scrollBy(0, marker.getBoundingClientRect().top - reader.getBoundingClientRect().top - reader.clientHeight / 3);
    };
    const image = pane.querySelector("img");
    if (image && !image.complete) image.addEventListener("load", reveal, { once: true });
    else reveal();
    const clip = pane.querySelector("[data-support-media]");
    if (!clip) return;
    const player = clip.querySelector("audio, video");
    const cue = play => {
      player.currentTime = Number(clip.dataset.startMs) / 1000;
      if (play) player.play().catch(() => {});
    };
    const start = () => cue(clip.dataset.autoplay === "true");
    if (player.readyState) start();
    else player.addEventListener("loadedmetadata", start, { once: true });
    player.addEventListener("error", () => { clip.querySelector("[role=status]").hidden = false; });
    player.addEventListener("play", () => {
      for (const other of panes.querySelectorAll("video, audio")) if (other !== player) other.pause();
    });
    clip.querySelector("[data-support-play]").addEventListener("click", () => cue(true));
  }

  async function open(link, path, inside = null) {
    const origin = link.closest(".evidence-pane")?.dataset.returnPath ||
      new URL(link.href).searchParams.get("entity_return_to");
    if (drawer.hidden) opener = link;
    const dual = compare.getAttribute("aria-pressed") === "true";
    const slot = document.createElement("article");
    slot.className = "evidence-pane";
    slot.setAttribute("role", "status");
    slot.textContent = "Opening source…";
    if (inside) inside.replaceWith(slot);
    else if (dual && panes.children.length === 1) panes.append(slot);
    else if (dual) panes.lastElementChild.replaceWith(slot);
    else panes.replaceChildren(slot);
    drawer.hidden = false;
    picker.hidden = true;
    compare.hidden = panes.children.length === 1;
    document.body.classList.add("evidence-open");
    if (panes.children.length === 2) {
      title.textContent = "Compare sources";
      compare.textContent = "Done";
      drawer.classList.add("is-comparing");
      document.body.classList.add("evidence-comparing");
    }
    drawer.focus({ preventScroll: true });
    try {
      const response = await fetch(path, { cache: "no-store", redirect: "error" });
      if (!response.ok) throw new Error();
      const template = document.createElement("template");
      template.innerHTML = await response.text();
      const pane = template.content.querySelector("article.evidence-pane");
      if (!pane) throw new Error();
      if (!slot.isConnected) return;
      pane.dataset.path = path;
      const full = pane.querySelector(".support-header-open");
      const destination = new URL(full.getAttribute("href"), location.href);
      const conversation = new URL(location.href).searchParams.get("conversation");
      const back = new URL(location.pathname, location.origin);
      if (/^conversation-[a-f0-9]{32}$/.test(conversation)) back.searchParams.set("conversation", conversation);
      pane.dataset.returnPath = origin || back.href.slice(location.origin.length);
      destination.searchParams.set("entity_return_to", pane.dataset.returnPath);
      full.href = destination.href;
      slot.replaceWith(pane);
      compare.hidden = false;
      activate(pane);
    } catch {
      slot.textContent = "This passage could not be verified. It may have changed or become unavailable. ";
      const fallback = document.createElement("a");
      const current = new URL(link.href);
      current.searchParams.delete("digest");
      fallback.href = current.href;
      fallback.dataset.fullPage = "";
      fallback.textContent = "Open current source";
      slot.append(fallback);
    }
  }

  compare.addEventListener("click", () => {
    if (compare.getAttribute("aria-pressed") === "true") return stopComparison();
    compare.setAttribute("aria-pressed", "true");
    compare.textContent = "Cancel";
    title.textContent = "Choose another passage";
    const options = new Map();
    const current = panes.firstElementChild;
    for (const link of document.querySelectorAll("main a[href], .evidence-pane nav a[href]")) {
      const path = target(link);
      if (!path || options.has(path) || path === current.dataset.path || path.includes(current.dataset.token)) continue;
      options.set(path, link);
    }
    picker.replaceChildren(new Option("Select source…", ""));
    for (const [path, link] of options) {
      const name = link.closest(".find-document")?.querySelector("h3")?.textContent;
      picker.add(new Option(name || link.getAttribute("aria-label") || link.textContent.trim(), path));
    }
    picker.hidden = !options.size;
    if (options.size) picker.focus();
    else title.textContent = "No other passages on this page";
    picker.onchange = () => {
      if (picker.value) open(options.get(picker.value), picker.value);
    };
  });

  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || link.hasAttribute("data-full-page")) return;
    if (link.matches("[data-close-evidence]")) {
      event.preventDefault();
      close();
      return;
    }
    const path = target(link);
    if (!path) return;
    event.preventDefault();
    open(link, path, link.closest(".evidence-pane"));
  });
  document.addEventListener("keydown", event => {
    if (drawer.hidden || event.defaultPrevented) return;
    if (event.key === "Escape") close();
    if (event.key !== "Tab" || !narrow.matches) return;
    const items = [...drawer.querySelectorAll("a,button,select,summary,video,audio")].filter(el => el.offsetWidth && !el.disabled);
    if (event.shiftKey && (items[0] === document.activeElement || document.activeElement.tabIndex < 0)) {
      event.preventDefault();
      items.at(-1)?.focus();
    } else if (!event.shiftKey && items.at(-1) === document.activeElement) {
      event.preventDefault();
      items[0]?.focus();
    }
  });
  if (panes.firstElementChild) {
    const link = document.createElement("a");
    link.href = location.href;
    const path = target(link);
    if (path) open(link, path);
  }

  document.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("form[data-pin]")) return;
    event.preventDefault();
    const url = new URL(form.action);
    if (url.origin !== location.origin || !url.pathname.startsWith(pins.pathname)) return;
    url.searchParams.set("pin", "1");
    const button = form.querySelector("button");
    form.querySelector("[role=alert]")?.remove();
    button.disabled = true;
    button.setAttribute("aria-live", "polite");
    button.textContent = "Pinning…";
    try {
      const response = await fetch(url, { method: "POST", body: new FormData(form), redirect: "error" });
      const result = await response.json();
      if (response.status === 409 && typeof result.detail === "string") {
        const alert = document.createElement("small");
        alert.setAttribute("role", "alert");
        alert.textContent = result.detail;
        form.append(alert);
      }
      if (!response.ok || !result.pinned) throw new Error();
      button.textContent = "Pinned to Case File";
    } catch {
      button.textContent = "Could not pin · Retry";
      button.disabled = false;
    }
  });
})();
