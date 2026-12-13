const bindSourceReview = (reviewWorkspace, {
  body, readBrowserValue, writeBrowserValue, csrfToken, assistantJson,
}) => {
    body.classList.add("review-enhanced");
    const preference = `exculpata:review-layout:${reviewWorkspace.dataset.reviewMatter}`;
    const queueToggle = reviewWorkspace.querySelector("[data-review-queue-toggle]");
    const paneWidth = reviewWorkspace.querySelector("[data-review-pane-width]");
    const notePanel = reviewWorkspace.querySelector("[data-source-note-panel]");
    const noteForm = notePanel?.querySelector("form");
    const noteBody = noteForm?.querySelector("textarea");
    const noteTime = noteForm?.querySelector("[data-note-media-time]");
    let noteSubmission = null;
    let savedNote = false;
    let noteRetryMetadata = null;
    let noteRestoreProblem = "";
    const restoreNoteAttempt = () => {
      const metadata = window.history.state?.exculpataSourceNote || window.history.state?.recordbenchSourceNote;
      if (!metadata || !noteForm) return;
      // Only retry identity and source coordinates enter browser history. The
      // prose is never stored here; the server checks it against any saved key.
      const sameSource = typeof metadata === "object" && metadata.action === noteForm.action
        && ["source_version_id", "source_basis", "unit"].every((name) =>
          (metadata[name] || "") === (noteForm.querySelector(`[name="${name}"]`)?.value || ""))
        && /^[A-Za-z0-9_-]{16,80}$/.test(metadata.request_key || "")
        && (!noteTime || /^\d+$/.test(metadata.start_ms || ""));
      if (!sameSource) {
        noteRestoreProblem = "The earlier note’s source context could not be restored safely. Inspect saved case notes, then explicitly start another note.";
      } else {
        noteRetryMetadata = metadata;
        noteForm.querySelector('[name="request_key"]').value = metadata.request_key;
        if (noteTime) noteTime.value = metadata.start_ms;
      }
      noteForm.querySelector("[data-source-note-new]").hidden = false;
      noteForm.querySelector("[data-source-note-status]").textContent = noteRestoreProblem
        || "Earlier save attempt restored. Saving retries that same note and position. If its text was not restored, open saved case notes or explicitly write another note.";
    };
    restoreNoteAttempt();
    window.addEventListener("pageshow", () => window.setTimeout(() => {
      // Chromium restores form values after pageshow. Making a new textarea
      // readonly earlier can prevent that native restoration altogether.
      restoreNoteAttempt();
      if (noteRetryMetadata || noteRestoreProblem) {
        noteBody.readOnly = true;
        noteForm.querySelector('button[type="submit"]').disabled = savedNote || !noteBody.value.trim() || Boolean(noteRestoreProblem);
        if (!noteBody.value.trim()) noteForm.querySelector("[data-source-note-status]").textContent = "An earlier save attempt exists, but this browser did not restore its text. Open saved case notes to inspect it, or explicitly write another note.";
      }
    }, 0));
    const persistNoteAttempt = () => {
      const metadata = { action: noteForm.action };
      ["request_key", "source_version_id", "source_basis", "unit", "start_ms"].forEach((name) => { metadata[name] = noteSubmission.get(name) || ""; });
      const noteState = { ...(window.history.state || {}), exculpataSourceNote: metadata };
      delete noteState.recordbenchSourceNote;
      window.history.replaceState(noteState, "");
      noteRetryMetadata = metadata;
    };
    let layout = {};
    try {
      const savedLayout = JSON.parse(readBrowserValue(localStorage, preference) || "{}");
      if (savedLayout && typeof savedLayout === "object" && !Array.isArray(savedLayout)) layout = savedLayout;
    } catch (_error) { /* Optional preference. */ }
    const saveLayout = () => { try { writeBrowserValue(localStorage, preference, JSON.stringify(layout)); } catch (_error) { /* No persistence required. */ } };
    const showQueue = (open) => {
      body.classList.toggle("review-queue-open", open);
      queueToggle?.setAttribute("aria-expanded", String(open));
      layout.queue = open;
    };
    showQueue(layout.queue === true);
    queueToggle?.addEventListener("click", () => { showQueue(!layout.queue); saveLayout(); });
    const setWidth = (value) => {
      const width = Math.max(300, Math.min(520, Number(value) || 380));
      body.style.setProperty("--assistant-width", `${width}px`);
      if (paneWidth) paneWidth.value = String(width);
      layout.width = width;
    };
    setWidth(layout.width);
    paneWidth?.addEventListener("input", () => { setWidth(paneWidth.value); saveLayout(); });
    // The PDF opens at whole-page fit; a reviewer may prefer page width instead.
    const pdfViewer = reviewWorkspace.querySelector("[data-pdf-viewer]");
    const fitToggle = reviewWorkspace.querySelector("[data-pdf-fit-toggle]");
    const setFit = (value) => {
      const fit = value === "width" ? "width" : "page";
      fitToggle?.querySelectorAll("[data-pdf-fit]").forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.pdfFit === fit));
      });
      if (pdfViewer?.dataset.pdfBase) {
        const base = pdfViewer.dataset.pdfBase;
        const source = `${base}${base.includes("#") ? "&" : "#"}view=${fit === "width" ? "FitH" : "Fit"}&navpanes=0`;
        if (pdfViewer.getAttribute("src") !== source) pdfViewer.setAttribute("src", source);
      }
      layout.pdfFit = fit;
    };
    if (pdfViewer && fitToggle) {
      fitToggle.hidden = false;
      setFit(layout.pdfFit);
      fitToggle.addEventListener("click", (event) => {
        const button = event.target.closest("[data-pdf-fit]");
        if (!button) return;
        setFit(button.dataset.pdfFit);
        saveLayout();
      });
    }
    const snapshotPlayback = () => {
      if (noteRetryMetadata || noteRestoreProblem) return;
      const player = document.querySelector("[data-media-player]");
      if (noteTime && player && Number.isFinite(player.currentTime)) noteTime.value = String(Math.floor(player.currentTime * 1000));
    };
    if (noteTime) noteTime.readOnly = true;
    document.querySelector("[data-media-player]")?.addEventListener("timeupdate", () => {
      if (!noteSubmission && !notePanel?.hidden) snapshotPlayback();
    });
    const showNote = (open, focus = true) => {
      if (!notePanel) return;
      notePanel.hidden = !open;
      reviewWorkspace.querySelector("[data-review-note-open]")?.setAttribute("aria-expanded", String(open));
      body.classList.toggle("review-notes-open", open);
      layout.notes = open;
      saveLayout();
      if (open && !noteSubmission) snapshotPlayback();
      if (focus) (open ? noteBody : reviewWorkspace.querySelector("[data-review-note-open]"))?.focus({ preventScroll: true });
    };
    showNote(Boolean(noteBody?.value) || layout.notes === true, false);
    window.addEventListener("beforeunload", (event) => {
      if (noteBody?.value.trim() && !savedNote) { event.preventDefault(); event.returnValue = ""; }
    });
    reviewWorkspace.querySelector("[data-review-note-open]")?.addEventListener("click", (event) => { event.preventDefault(); showNote(true); });
    notePanel?.querySelector("[data-review-note-close]")?.addEventListener("click", () => showNote(false));
    notePanel?.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); showNote(false); } });
    noteForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (noteForm.getAttribute("aria-busy") === "true" || savedNote) return;
      const button = noteForm.querySelector('button[type="submit"]');
      const feedback = noteForm.querySelector("[data-source-note-status]");
      if (!noteBody.value.trim()) {
        feedback.textContent = "No note text is available to retry. Open saved case notes or explicitly write another note.";
        return;
      }
      // Freeze body, version, section and timestamp across lost-response retries.
      // An explicit new note is the only action that starts a fresh save identity.
      restoreNoteAttempt();
      if (!noteSubmission) { snapshotPlayback(); noteSubmission = new FormData(noteForm); }
      noteBody.readOnly = true;
      if (noteTime) noteTime.readOnly = true;
      noteForm.setAttribute("aria-busy", "true");
      button.disabled = true;
      feedback.textContent = "Saving your source-linked note…";
      try {
        if (noteRestoreProblem) throw new Error(noteRestoreProblem);
        // Persist the immutable retry identity before a request can commit.
        // If this fails, no write is sent under an identity Back could lose.
        persistNoteAttempt();
        const response = await fetch(noteForm.action, { method: "POST", body: noteSubmission, headers: { Accept: "application/json", "X-CSRF-Token": csrfToken } });
        const result = await assistantJson(response);
        if (!result.item_id) throw new Error("The save could not be confirmed.");
        if (!noteForm.isConnected) return;
        savedNote = true;
        feedback.textContent = result.message || "Human note saved as Needs review.";
      } catch (error) { feedback.textContent = `${error.message} Your original note and position are kept. Retry the same save, or explicitly start another note.`; }
      finally {
        noteForm.removeAttribute("aria-busy");
        button.disabled = savedNote;
        noteForm.querySelector("[data-source-note-new]").hidden = false;
      }
    });
    noteForm?.querySelector("[data-source-note-new]")?.addEventListener("click", () => {
      if (noteForm.getAttribute("aria-busy") === "true") return;
      try {
        const state = { ...(window.history.state || {}) };
        delete state.recordbenchSourceNote;
        delete state.exculpataSourceNote;
        window.history.replaceState(state, "");
      } catch (_error) {
        noteForm.querySelector("[data-source-note-status]").textContent = "The earlier retry identity could not be cleared. Inspect saved case notes before starting another note.";
        return;
      }
      noteSubmission = null; savedNote = false;
      noteRetryMetadata = null; noteRestoreProblem = "";
      const bytes = new Uint8Array(16); window.crypto.getRandomValues(bytes);
      noteForm.querySelector('[name="request_key"]').value = Array.from(bytes, value => value.toString(16).padStart(2, "0")).join("");
      noteBody.readOnly = false; noteBody.value = "";
      if (noteTime) noteTime.readOnly = true;
      snapshotPlayback();
      noteForm.querySelector('button[type="submit"]').disabled = false;
      noteForm.querySelector("[data-source-note-new]").hidden = true;
      noteForm.querySelector("[data-source-note-status]").textContent = "";
      noteBody.focus({ preventScroll: true });
    });
    return showNote;
};

// List-only shortcuts never intercept typing, media controls, or reader keys.
document.querySelectorAll('[data-source-browser] nav').forEach((nav) => {
  nav.addEventListener('keydown', (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const links = Array.from(nav.querySelectorAll('li a'));
    const index = links.indexOf(event.target);
    if (index < 0) return;
    let target;
    if (event.key === 'ArrowDown') target = Math.min(index + 1, links.length - 1);
    else if (event.key === 'ArrowUp') target = Math.max(index - 1, 0);
    else if (event.key === 'Home') target = 0;
    else if (event.key === 'End') target = links.length - 1;
    else return;
    event.preventDefault();
    links[target].focus();
  });
});
