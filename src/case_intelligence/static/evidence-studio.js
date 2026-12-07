(() => {
  "use strict";

  const drawer = document.querySelector("[data-evidence-studio-drawer]");
  const scrim = document.querySelector("[data-evidence-studio-scrim]");
  const palette = document.querySelector("[data-command-palette]");
  const paletteInput = palette ? palette.querySelector("[data-palette-input]") : null;
  const paletteList = palette ? palette.querySelector("[data-palette-list]") : null;
  const paletteTriggers = document.querySelectorAll("[data-command-palette-trigger]");

  let activeFetch = null;
  let lastTrigger = null;
  let underlyingUrl = null;
  let urlReplaced = false;

  function initSupportMedia(container) {
    if (!container) return;
    container.querySelectorAll("[data-support-media]").forEach((section) => {
      const player = section.querySelector("[data-support-media-player]");
      const playButton = section.querySelector("[data-support-play]");
      if (!player) return;
      const startMs = Number.parseInt(section.dataset.startMs || "0", 10);
      const startSeconds = Number.isFinite(startMs) && startMs > 0 ? startMs / 1000 : 0;
      const seekAndPlay = (shouldPlay) => {
        const apply = () => {
          if (drawer && !drawer.classList.contains("is-open")) return;
          try {
            if (startSeconds > 0 && (!Number.isFinite(player.duration) || startSeconds < player.duration)) {
              player.currentTime = startSeconds;
            }
          } catch (_err) {
            // Browser rejected seek before metadata was ready; user controls remain usable.
          }
          if (shouldPlay && typeof player.play === "function") {
            const result = player.play();
            if (result && typeof result.catch === "function") {
              result.catch(() => {});
            }
          }
        };
        if (player.readyState >= 1) {
          apply();
        } else {
          player.addEventListener("loadedmetadata", apply, { once: true });
        }
      };
      if (playButton) {
        playButton.addEventListener("click", () => seekAndPlay(true));
      }
      if (section.dataset.autoplay === "true") {
        seekAndPlay(true);
      } else if (startSeconds > 0) {
        seekAndPlay(false);
      }
    });
  }

  function stopDrawerMedia() {
    if (!drawer) return;
    drawer.querySelectorAll("audio, video").forEach((media) => {
      try {
        if (typeof media.pause === "function") media.pause();
      } catch (_err) {
        // Ignore pause errors on detached/unloaded elements.
      }
    });
  }

  function closeEvidenceDrawer() {
    if (!drawer) return;
    if (activeFetch) {
      activeFetch.abort();
      activeFetch = null;
    }
    stopDrawerMedia();
    drawer.classList.remove("is-open");
    drawer.setAttribute("aria-hidden", "true");
    drawer.setAttribute("inert", "");
    drawer.innerHTML = "";
    if (scrim) {
      scrim.classList.remove("is-open");
      scrim.setAttribute("aria-hidden", "true");
    }
    if (
      urlReplaced &&
      underlyingUrl !== null &&
      window.history &&
      typeof window.history.replaceState === "function"
    ) {
      window.history.replaceState(null, "", underlyingUrl);
    }
    underlyingUrl = null;
    urlReplaced = false;
    if (lastTrigger && typeof lastTrigger.focus === "function" && document.contains(lastTrigger)) {
      lastTrigger.focus();
    }
    lastTrigger = null;
  }

  function initVisualPanes(container) {
    if (!container || typeof container.querySelectorAll !== "function") return;
    Array.from(container.querySelectorAll("[data-visual-pane]") || []).forEach((pane) => {
      if (pane.dataset.visualReady === "true") return;
      pane.dataset.visualReady = "true";
      const paper = pane.closest(".source-paper, .compare-pane, .source-browser-viewer") || container;
      const frame = pane.querySelector("[data-visual-frame]");
      const pdfBox = pane.querySelector("[data-visual-pdf]");
      const textBox = paper ? paper.querySelector("[data-visual-text], .support-excerpt") : null;
      const img = pane.querySelector("[data-visual-page-img]");
      const fallback = pane.querySelector("[data-visual-fallback]");
      const modeButtons = Array.from(pane.querySelectorAll("[data-visual-mode]") || []);
      let zoomPct = 100;

      const setZoom = (nextPct) => {
        zoomPct = Math.max(60, Math.min(220, nextPct));
        if (img) {
          img.style.width = zoomPct === 100 ? "" : "__PCT__%".replace("__PCT__", String(zoomPct));
          img.style.maxWidth = zoomPct > 100 ? "none" : "";
        }
      };

      const setMode = (mode) => {
        modeButtons.forEach((btn) => {
          const active = btn.dataset.visualMode === mode;
          btn.classList.toggle("is-active", active);
          btn.setAttribute("aria-pressed", active ? "true" : "false");
        });
        if (frame) frame.hidden = mode !== "image";
        if (pdfBox) pdfBox.hidden = mode !== "pdf";
        if (textBox && mode === "text") {
          textBox.hidden = false;
        }
      };

      modeButtons.forEach((btn) => {
        btn.addEventListener("click", () => {
          setMode(btn.dataset.visualMode || "image");
        });
      });

      Array.from(pane.querySelectorAll("[data-visual-zoom]") || []).forEach((btn) => {
        btn.addEventListener("click", () => {
          const action = btn.dataset.visualZoom;
          if (action === "in") setZoom(zoomPct - (-20));
          else if (action === "out") setZoom(zoomPct - 20);
          else setZoom(100);
        });
      });

      if (img) {
        img.addEventListener("error", () => {
          if (fallback) fallback.hidden = false;
          setMode("text");
        });
      }
    });
  }

  function parseSupportLink(anchor) {
    if (!anchor || !anchor.href) return null;
    let url;
    try {
      url = new URL(anchor.href, window.location.origin);
    } catch (_err) {
      return null;
    }
    if (url.origin !== window.location.origin) return null;
    const supportToken = url.searchParams.get("support");
    if (!supportToken || !/^[0-9a-f]{16,64}$/i.test(supportToken)) return null;
    const match = url.pathname.match(/^\/matters\/([^/]+)\/?$/);
    if (!match) return null;
    // Preserve full-page navigation for cross-page return links and entity/chronology forms.
    if (anchor.classList.contains("open-support-link")) return null;
    if (url.searchParams.has("entity_return_to")) return null;
    const slug = match[1];
    const activeSlug = document.body?.dataset?.activeMatterSlug || "";
    const samePathname = url.pathname === window.location.pathname;
    const inAssistantDock = Boolean(anchor.closest("[data-assistant-dock], [data-evidence-drawer-link]"));
    if (!samePathname && (!inAssistantDock || !activeSlug || decodeURIComponent(slug) !== activeSlug)) {
      return null;
    }
    const mattersRoot = new URL("/matters/", window.location.origin);
    const matterDir = new URL(encodeURIComponent(slug).replace(/$/, "/"), mattersRoot);
    const supportDir = new URL("support/", matterDir);
    const partial = new URL(encodeURIComponent(supportToken), supportDir);
    const conversation = url.searchParams.get("conversation");
    const play = url.searchParams.get("play");
    const entityReturnTo = url.searchParams.get("entity_return_to");
    if (conversation) partial.searchParams.set("conversation", conversation);
    if (play) partial.searchParams.set("play", play);
    if (entityReturnTo) partial.searchParams.set("entity_return_to", entityReturnTo);
    return {
      partialUrl: partial.href,
      originalUrl: url.href,
      samePathname,
    };
  }

  async function openSupportPartial(target, triggerEl) {
    if (!drawer) {
      window.location.assign(target.originalUrl);
      return;
    }
    if (activeFetch) activeFetch.abort();
    const controller = new AbortController();
    activeFetch = controller;
    lastTrigger = triggerEl || document.activeElement;
    if (underlyingUrl === null) {
      underlyingUrl = window.location.href;
    }

    drawer.removeAttribute("inert");
    drawer.setAttribute("aria-hidden", "false");
    drawer.classList.add("is-open");
    if (scrim) {
      scrim.classList.add("is-open");
      scrim.setAttribute("aria-hidden", "false");
    }
    drawer.innerHTML = '<div class="evidence-studio-status" role="status"><strong>Loading cited source…</strong><span>Fetching verified passage from the matter store.</span></div>';

    try {
      const response = await fetch(target.partialUrl, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "evidence-studio" },
        signal: controller.signal,
      });
      if (!response.ok) {
        window.location.assign(target.originalUrl);
        return;
      }
      const html = await response.text();
      if (controller.signal.aborted) return;
      drawer.innerHTML = html;
      initSupportMedia(drawer);
      initVisualPanes(drawer);
      if (
        target.samePathname &&
        window.history &&
        typeof window.history.replaceState === "function"
      ) {
        window.history.replaceState(null, "", target.originalUrl);
        urlReplaced = true;
      }
      const closeBtn = drawer.querySelector("[data-evidence-close]");
      if (closeBtn) {
        closeBtn.addEventListener("click", (evt) => {
          evt.preventDefault();
          closeEvidenceDrawer();
        });
      }
      const heading = drawer.querySelector("#support-heading");
      if (heading) {
        heading.setAttribute("tabindex", "-1");
        heading.focus();
      }
    } catch (err) {
      if (err && err.name === "AbortError") return;
      window.location.assign(target.originalUrl);
    } finally {
      if (activeFetch === controller) activeFetch = null;
    }
  }

  initVisualPanes(document);

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const anchor = event.target instanceof Element ? event.target.closest('a[href*="support="]') : null;
    if (!anchor) return;
    const target = parseSupportLink(anchor);
    if (!target) return;
    event.preventDefault();
    openSupportPartial(target, anchor);
  });

  if (scrim) {
    scrim.addEventListener("click", closeEvidenceDrawer);
  }

  // Command Palette (<dialog>)
  let paletteItems = [];
  let paletteIndex = 0;

  function collectPaletteCommands(query) {
    const trimmed = (query || "").trim();
    const q = trimmed.toLowerCase();
    const commands = [];
    const activeSlug = document.body.dataset.activeMatterSlug || "";

    document.querySelectorAll(".matter-section-tabs a").forEach((link) => {
      const label = (link.textContent || "").trim();
      const desc = link.dataset.sectionDescription || "Matter section";
      if (label && link.href) {
        commands.push({ label, meta: desc, href: link.href });
      }
    });

    if (activeSlug) {
      const encodedSlug = encodeURIComponent(activeSlug);
      commands.push({
        label: "Compare two sources",
        meta: "Side-by-side Evidence Studio",
        href: "/matters/__SLUG__/compare".replace("__SLUG__", () => encodedSlug),
      });
      commands.push({
        label: "Discovery triage & missing records",
        meta: "Zero-LLM gap & OCR scan",
        href: "/matters/__SLUG__/triage".replace("__SLUG__", () => encodedSlug),
      });
    }

    document.querySelectorAll("[data-matter-item]").forEach((link) => {
      const titleEl = link.querySelector("strong");
      const label = (titleEl ? titleEl.textContent : link.textContent || "").trim();
      if (label && link.href) {
        commands.push({ label, meta: "Switch matter", href: link.href });
      }
    });

    commands.push({ label: "New matter", meta: "Create matter", href: "/matters/new" });
    commands.push({ label: "Manage matters", meta: "Matters directory", href: "/matters/manage" });

    const filtered = q
      ? commands.filter(
          (cmd) =>
            cmd.label.toLowerCase().includes(q) || cmd.meta.toLowerCase().includes(q),
        )
      : commands;

    if (q && activeSlug) {
      const mattersRoot = new URL("/matters/", window.location.origin);
      const matterDir = new URL(encodeURIComponent(activeSlug).replace(/$/, "/"), mattersRoot);
      const searchUrl = new URL("exact-search", matterDir);
      searchUrl.searchParams.set("search", "1");
      searchUrl.searchParams.set("advanced", "0");
      searchUrl.searchParams.set("words", trimmed);
      filtered.unshift({
        label: trimmed,
        meta: "Exact search this matter",
        href: searchUrl.href,
      });
    }
    return filtered.slice(0, 14);
  }

  function renderPalette(query) {
    if (!paletteList) return;
    paletteItems = collectPaletteCommands(query);
    paletteIndex = 0;
    paletteList.innerHTML = "";
    paletteItems.forEach((cmd, idx) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.classList.add("studio-palette-item");
      a.classList.toggle("is-selected", idx === 0);
      a.href = cmd.href;
      a.dataset.paletteIdx = String(idx);
      const labelSpan = document.createElement("span");
      labelSpan.textContent = cmd.label;
      const metaEl = document.createElement("small");
      metaEl.textContent = cmd.meta;
      a.append(labelSpan, metaEl);
      li.appendChild(a);
      paletteList.appendChild(li);
    });
  }

  function movePaletteSelection(direction) {
    if (!paletteList || !paletteItems.length) return;
    if (direction > 0) {
      paletteIndex = paletteIndex >= paletteItems.length - 1 ? 0 : paletteIndex - -1;
    } else {
      paletteIndex = paletteIndex <= 0 ? paletteItems.length - 1 : paletteIndex - 1;
    }
    paletteList.querySelectorAll(".studio-palette-item").forEach((el, idx) => {
      el.classList.toggle("is-selected", idx === paletteIndex);
      if (idx === paletteIndex) el.scrollIntoView({ block: "nearest" });
    });
  }

  function openPalette() {
    if (!palette || typeof palette.showModal !== "function") return;
    if (palette.open) return;
    renderPalette("");
    palette.showModal();
    if (paletteInput) {
      paletteInput.value = "";
      paletteInput.focus();
    }
  }

  paletteTriggers.forEach((btn) => btn.addEventListener("click", openPalette));

  if (palette && paletteInput) {
    paletteInput.addEventListener("input", () => renderPalette(paletteInput.value));
    paletteInput.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        movePaletteSelection(1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        movePaletteSelection(-1);
      } else if (event.key === "Enter" && paletteItems[paletteIndex]) {
        event.preventDefault();
        const dest = paletteItems[paletteIndex].href;
        palette.close();
        window.location.assign(dest);
      }
    });
    palette.addEventListener("click", (event) => {
      if (event.target === palette) palette.close();
    });
  }

  // Keyboard Triage (j/k/o/Enter) + Global Shortcuts (Cmd/Ctrl+K, Escape)
  const TRIAGE_SELECTOR = "[data-triage-item], .find-document, .source-table-row, .production-document-item, .source-row";
  const INTERACTIVE_SELECTOR = 'a, button, summary, [role="button"], [role="link"], [role="menuitem"], [role="tab"]';
  let triageIndex = -1;

  function isEditableTarget(target) {
    return Boolean(target instanceof Element && target.closest("input, textarea, select, [contenteditable]"));
  }

  function isInteractiveTarget(target) {
    return Boolean(target instanceof Element && target.closest(INTERACTIVE_SELECTOR));
  }

  function hasProductionReviewController() {
    return Boolean(document.querySelector("[data-discovery-review]"));
  }

  function setTriageIndex(nextIndex) {
    const items = Array.from(document.querySelectorAll(TRIAGE_SELECTOR)).filter((el) => el.offsetParent !== null);
    if (!items.length) return;
    items.forEach((el) => el.classList.remove("is-triage-active"));
    triageIndex = Math.max(0, Math.min(nextIndex, items.length - 1));
    const current = items[triageIndex];
    current.classList.add("is-triage-active");
    current.scrollIntoView({ block: "nearest" });
  }

  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (palette && palette.open) {
        palette.close();
      } else {
        openPalette();
      }
      return;
    }

    if (event.key === "Escape" && drawer && drawer.classList.contains("is-open")) {
      event.preventDefault();
      closeEvidenceDrawer();
      return;
    }

    if (event.metaKey || event.ctrlKey || event.altKey || isEditableTarget(event.target) || (palette && palette.open)) {
      return;
    }

    if (event.defaultPrevented || hasProductionReviewController()) {
      return;
    }

    if (event.key === "j") {
      setTriageIndex(triageIndex - -1);
    } else if (event.key === "k") {
      setTriageIndex(triageIndex <= 0 ? 0 : triageIndex - 1);
    } else if (event.key === "o" || event.key === "Enter") {
      if (event.key === "Enter" && isInteractiveTarget(event.target)) {
        return;
      }
      const active = document.querySelector(".is-triage-active");
      if (!active) return;
      const primaryLink = active.querySelector('a[href*="support="], a[href]');
      if (!primaryLink) return;
      event.preventDefault();
      const supportTarget = parseSupportLink(primaryLink);
      if (supportTarget) {
        openSupportPartial(supportTarget, primaryLink);
      } else {
        primaryLink.click();
      }
    }
  });
})();
