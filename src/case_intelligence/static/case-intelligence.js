const refreshRequestKey = (field) => {
  if (!field || !window.crypto?.getRandomValues) return;
  const bytes = new Uint8Array(16);
  window.crypto.getRandomValues(bytes);
  field.value = `answer-request-${Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("")}`;
};

(() => {
  const body = document.body;
  const csrfToken = body.dataset.csrfToken || "";
  const readSessionValue = (key) => {
    if (!key) return "";
    try {
      return window.sessionStorage.getItem(key) || "";
    } catch (_error) {
      return "";
    }
  };

  const writeSessionValue = (key, value) => {
    if (!key) return false;
    try {
      window.sessionStorage.setItem(key, value);
      return true;
    } catch (_error) {
      return false;
    }
  };

  const removeSessionValue = (key) => {
    if (!key) return false;
    try {
      window.sessionStorage.removeItem(key);
      return true;
    } catch (_error) {
      return false;
    }
  };

  const mediaActivity = document.querySelector("[data-media-activity]");
  const mediaActivityTitle = mediaActivity?.querySelector("[data-media-activity-title]");
  const mediaActivityList = mediaActivity?.querySelector("[data-media-activity-list]");
  const mediaActivityNote = mediaActivity?.querySelector("[data-media-activity-note]");
  let mediaActivityTimer = 0;

  const renderMediaActivity = (payload) => {
    if (!mediaActivity || !mediaActivityList) return;
    const active = Number(payload.active_count || 0);
    const attention = Number(payload.attention_count || 0);
    if (mediaActivityTitle) {
      mediaActivityTitle.textContent = active
        ? `Media processing · ${active} active`
        : attention
          ? "Media needs attention"
          : "Transcript ready";
    }
    mediaActivityList.replaceChildren();
    (payload.items || []).forEach((item) => {
      const row = document.createElement("article");
      const marker = document.createElement("span");
      marker.className = ["queued", "running"].includes(item.state)
        ? "processing-pulse"
        : ["failed", "needs_review"].includes(item.state)
          ? "media-activity-marker attention"
          : "media-activity-marker ready";
      marker.setAttribute("aria-hidden", "true");
      const copy = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = item.source_name || "Recording";
      const stage = document.createElement("small");
      const percent = ["queued", "running"].includes(item.state)
        ? ` · ${Math.round(Math.max(0, Math.min(1, Number(item.progress || 0))) * 100)}%`
        : "";
      stage.textContent = `${item.stage || "Processing"}${percent}`;
      copy.append(name, stage);
      const link = document.createElement("a");
      link.href = item.review_url;
      link.textContent = item.state === "failed"
        ? "Review issue"
        : item.state === "needs_review"
          ? "Review recording"
          : ["succeeded", "degraded"].includes(item.state)
            ? "Open transcript"
            : "View status";
      row.append(marker, copy, link);
      mediaActivityList.append(row);
    });
    if (mediaActivityNote) {
      mediaActivityNote.textContent = active
        ? "This progress is saved. You may leave this conversation and return later."
        : attention
          ? "Open the recording to review its status and choose the next step."
          : "The transcript is now searchable and ready beside the recording.";
    }
  };

  const pollMediaActivity = async () => {
    window.clearTimeout(mediaActivityTimer);
    if (!mediaActivity?.dataset.statusUrl) return;
    try {
      const response = await fetch(mediaActivity.dataset.statusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Status unavailable");
      renderMediaActivity(payload);
      if (Number(payload.active_count || 0)) {
        mediaActivityTimer = window.setTimeout(pollMediaActivity, 2500);
      }
    } catch (_error) {
      if (mediaActivityNote) mediaActivityNote.textContent = "Status reconnecting; the saved media preparation will continue.";
      mediaActivityTimer = window.setTimeout(pollMediaActivity, 3500);
    }
  };
  if (mediaActivity) pollMediaActivity();

  const mediaReview = document.querySelector("[data-media-review]");
  const mediaPlayer = document.querySelector("[data-media-player]");
  const mediaTime = document.querySelector("[data-media-time]");
  const transcriptContainer = document.querySelector("[data-transcript-container]");
  let transcriptSegments = Array.from(document.querySelectorAll("[data-transcript-segment]"));
  const transcriptFollow = document.querySelector("[data-transcript-follow]");
  const noteMediaTimeInput = document.querySelector("[data-note-media-time]");
  const noteMediaTimeLabel = document.querySelector("[data-note-media-time-label]");
  const mediaJob = document.querySelector("[data-media-job]");
  const mediaStage = mediaJob?.querySelector("[data-media-stage]");
  const mediaMessage = mediaJob?.querySelector("[data-media-message]");
  const mediaPercent = mediaJob?.querySelector("[data-media-percent]");
  const mediaProgress = mediaJob?.querySelector("[data-media-progress]");
  const playbackStatus = document.querySelector("[data-playback-status]");
  const playbackTitle = playbackStatus?.querySelector("[data-playback-title]");
  const playbackMessage = playbackStatus?.querySelector("[data-playback-message]");
  const mediaStatusUrl = mediaReview?.dataset.mediaStatusUrl || mediaJob?.dataset.statusUrl || "";
  const mediaResumeUrl = mediaReview?.dataset.mediaResumeUrl || "";
  let observedMediaJobState = mediaReview?.dataset.mediaJobState || "unavailable";
  let observedPlaybackState = mediaReview?.dataset.playbackState || "unknown";
  let observedSummaryState = mediaReview?.dataset.summaryState || "not_created";
  let mediaPollTimer = 0;
  let activeTranscriptSegment = null;
  let mediaPageNavigation = false;
  let mediaResumeApplied = false;
  let mediaResumeLastSentAt = 0;
  let mediaResumeLastPosition = Number(mediaReview?.dataset.startMs || 0);

  let transcriptPage = Math.max(1, Number(mediaReview?.dataset.transcriptPage || 1));
  const transcriptPages = Math.max(1, Number(mediaReview?.dataset.transcriptPages || 1));
  const transcriptFiltered = mediaReview?.dataset.transcriptFiltered === "true";
  const mediaFollowResumeKey = mediaReview
    ? `case-intelligence:media-follow:${window.location.pathname}`
    : "";
  const mediaToolTabs = Array.from(document.querySelectorAll("[data-media-tool-tab]"));
  const mediaToolPanels = Array.from(document.querySelectorAll("[data-media-tool-panel]"));
  const mediaToolResumeKey = mediaReview
    ? `case-intelligence:media-tool:${window.location.pathname}`
    : "";
  const mediaToolFromHash = {
    "#media-playback": "playback",
    "#media-summary": "summary",
    "#media-export": "export",
    "#media-clips": "clips",
  };

  const activateMediaTool = (name, { focus = false, updateHash = false } = {}) => {
    const panel = mediaToolPanels.find((candidate) => candidate.dataset.mediaTool === name);
    const tab = mediaToolTabs.find((candidate) => candidate.dataset.mediaToolTab === name);
    if (!panel || !tab) return false;
    mediaToolPanels.forEach((candidate) => {
      candidate.hidden = candidate !== panel;
    });
    mediaToolTabs.forEach((candidate) => {
      const selected = candidate === tab;
      candidate.setAttribute("aria-selected", selected ? "true" : "false");
      candidate.tabIndex = selected ? 0 : -1;
    });
    writeSessionValue(mediaToolResumeKey, name);
    if (updateHash) {
      const url = new URL(window.location.href);
      url.hash = `media-${name}`;
      window.history.replaceState(window.history.state, "", url);
    }
    if (focus) tab.focus({ preventScroll: true });
    return true;
  };

  mediaToolTabs.forEach((tab, index) => {
    tab.addEventListener("click", () => {
      activateMediaTool(tab.dataset.mediaToolTab || "playback", { updateHash: true });
    });
    tab.addEventListener("keydown", (event) => {
      let nextIndex = index;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
        nextIndex = (index + 1) % mediaToolTabs.length;
      } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
        nextIndex = (index - 1 + mediaToolTabs.length) % mediaToolTabs.length;
      } else if (event.key === "Home") {
        nextIndex = 0;
      } else if (event.key === "End") {
        nextIndex = mediaToolTabs.length - 1;
      } else {
        return;
      }
      event.preventDefault();
      activateMediaTool(mediaToolTabs[nextIndex].dataset.mediaToolTab || "playback", {
        focus: true,
        updateHash: true,
      });
    });
  });

  if (mediaToolTabs.length) {
    const requestedTool = mediaToolFromHash[window.location.hash]
      || readSessionValue(mediaToolResumeKey)
      || "playback";
    if (!activateMediaTool(requestedTool)) activateMediaTool("playback");
    window.addEventListener("hashchange", () => {
      const hashedTool = mediaToolFromHash[window.location.hash];
      if (hashedTool) activateMediaTool(hashedTool);
    });
  }

  const formatMediaTime = (milliseconds) => {
    const value = Math.max(0, Math.round(Number(milliseconds) || 0));
    const hours = Math.floor(value / 3600000);
    const minutes = Math.floor((value % 3600000) / 60000);
    const seconds = Math.floor((value % 60000) / 1000);
    return hours
      ? `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`
      : `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  };

  const parseMediaTime = (raw) => {
    const clean = String(raw || "").trim();
    if (!clean) return null;
    if (/^\d+$/.test(clean)) return Number.parseInt(clean, 10) * 1000;
    const parts = clean.split(":");
    if (parts.length < 2 || parts.length > 3 || parts.some((p) => !/^\d{1,3}$/.test(p))) {
      return null;
    }
    const nums = parts.map((p) => Number.parseInt(p, 10));
    const secs = nums.length === 2
      ? nums[0] * 60 - (-nums[1])
      : nums[0] * 3600 - (-nums[1] * 60) - (-nums[2]);
    return secs * 1000;
  };

  const seekMedia = (milliseconds, play = true) => {
    if (!mediaPlayer) return;
    const seconds = Math.max(0, Number(milliseconds) / 1000);
    mediaPlayer.currentTime = seconds;
    if (play) mediaPlayer.play().catch(() => {});
  };

  const mediaRateButtons = Array.from(document.querySelectorAll("[data-media-rate]"));
  mediaRateButtons.forEach((button) => {
    button.addEventListener("click", () => {
      if (!mediaPlayer) return;
      const rate = Number.parseFloat(button.dataset.mediaRate || "1");
      if (Number.isFinite(rate) && rate > 0) {
        mediaPlayer.playbackRate = rate;
        mediaRateButtons.forEach((other) => {
          other.setAttribute("aria-pressed", other === button ? "true" : "false");
        });
      }
    });
  });
  document.querySelectorAll("[data-media-skip]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!mediaPlayer) return;
      const delta = Number.parseFloat(button.dataset.mediaSkip || "0");
      if (!Number.isFinite(delta)) return;
      const limit = Number.isFinite(mediaPlayer.duration) ? mediaPlayer.duration : Infinity;
      mediaPlayer.currentTime = Math.max(0, Math.min(limit, (mediaPlayer.currentTime || 0) - (-delta)));
    });
  });

  const saveMediaResume = (force = false) => {
    if (!mediaResumeUrl || !mediaPlayer || !Number.isFinite(mediaPlayer.currentTime)) return;
    const position = Math.max(0, Math.round(mediaPlayer.currentTime * 1000));
    const now = Date.now();
    if (
      !force
      && (now - mediaResumeLastSentAt < 15000 || Math.abs(position - mediaResumeLastPosition) < 5000)
    ) return;
    mediaResumeLastSentAt = now;
    mediaResumeLastPosition = position;
    fetch(mediaResumeUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
      body: JSON.stringify({ position_ms: position }),
      credentials: "same-origin",
      keepalive: true,
    }).catch(() => {});
  };

  const speakerReviewPanel = document.querySelector("[data-speaker-review]");
  const speakerReviewStatus = speakerReviewPanel?.querySelector("[data-speaker-review-status]");
  const speakerReviewOpeners = Array.from(document.querySelectorAll("[data-open-speaker-review]"));
  const speakerReviewCloser = speakerReviewPanel?.querySelector("[data-close-speaker-review]");
  const speakerMappingForms = Array.from(document.querySelectorAll("[data-speaker-mapping-form]"));
  const mediaSummaryCard = document.querySelector("[data-media-summary-card]");
  const summaryStateLabel = mediaSummaryCard?.querySelector("[data-summary-state-label]");
  const summaryRefreshNotice = mediaSummaryCard?.querySelector("[data-summary-refresh-notice]");
  let speakerReviewReturnFocus = null;
  let speakerReviewReturnPosition = null;

  const speakerForm = (cluster) => speakerMappingForms.find(
    (form) => form.dataset.speakerCluster === cluster,
  ) || speakerMappingForms[0] || null;

  const focusSpeakerInput = (cluster = "", reveal = false) => {
    const form = speakerForm(cluster);
    const input = form?.querySelector("[data-speaker-label-input]");
    window.requestAnimationFrame(() => {
      if (reveal) form?.scrollIntoView({ block: "nearest" });
      input?.focus({ preventScroll: true });
    });
  };

  const restoreSpeakerReviewContext = () => {
    const target = speakerReviewReturnFocus;
    const position = speakerReviewReturnPosition;
    speakerReviewReturnFocus = null;
    speakerReviewReturnPosition = null;
    window.requestAnimationFrame(() => {
      if (position) window.scrollTo(position.x, position.y);
      target?.focus({ preventScroll: true });
    });
  };

  const openSpeakerReview = (cluster = "", returnFocus = null) => {
    if (!speakerReviewPanel) return;
    if (!speakerReviewPanel.open && returnFocus) {
      speakerReviewReturnFocus = returnFocus;
      speakerReviewReturnPosition = { x: window.scrollX, y: window.scrollY };
    }
    speakerReviewPanel.open = true;
    speakerReviewPanel.dataset.focusSpeaker = cluster;
    speakerReviewOpeners.forEach((button) => button.setAttribute("aria-expanded", "true"));
    focusSpeakerInput(cluster, true);
  };

  speakerReviewOpeners.forEach((button) => {
    button.addEventListener("click", () => openSpeakerReview("", button));
  });
  document.querySelectorAll("[data-speaker-review-target]").forEach((button) => {
    button.addEventListener("click", () => openSpeakerReview(
      button.dataset.speakerReviewTarget || "",
      button,
    ));
  });
  speakerReviewCloser?.addEventListener("click", () => {
    speakerReviewPanel.open = false;
  });
  speakerReviewPanel?.addEventListener("toggle", () => {
    const expanded = speakerReviewPanel.open ? "true" : "false";
    speakerReviewOpeners.forEach((button) => button.setAttribute("aria-expanded", expanded));
    if (!speakerReviewPanel.open) restoreSpeakerReviewContext();
  });

  const setSpeakerReviewStatus = (message, state = "") => {
    if (!speakerReviewStatus) return;
    speakerReviewStatus.hidden = !message;
    speakerReviewStatus.textContent = message;
    speakerReviewStatus.dataset.state = state;
  };

  speakerMappingForms.forEach((form) => {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const cluster = form.dataset.speakerCluster || "";
      const input = form.querySelector("[data-speaker-label-input]");
      const saveButton = form.querySelector("[data-speaker-save]");
      const returnStart = form.querySelector("[data-speaker-return-start]");
      const returnSegment = form.querySelector("[data-speaker-return-segment]");
      if (returnStart && mediaPlayer && Number.isFinite(mediaPlayer.currentTime)) {
        returnStart.value = String(Math.max(0, Math.round(mediaPlayer.currentTime * 1000)));
      }
      if (returnSegment) {
        returnSegment.value = activeTranscriptSegment?.dataset.segmentId || returnSegment.value;
      }
      saveButton?.setAttribute("aria-busy", "true");
      if (saveButton) saveButton.disabled = true;
      setSpeakerReviewStatus("Saving this label across the transcript…", "saving");
      try {
        const response = await fetch(form.action, {
          method: "POST",
          headers: { Accept: "application/json" },
          body: new FormData(form),
          credentials: "same-origin",
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.message || payload.detail || "Speaker label could not be saved.");
        form.querySelector('[name="expected_revision"]').value = String(payload.revision);
        if (input) input.value = payload.display_name;
        document.querySelectorAll("[data-speaker-label]").forEach((label) => {
          if (label.dataset.speakerLabel !== cluster) return;
          label.textContent = payload.display_name;
          if (label.matches("button")) {
            label.setAttribute("aria-label", `Review speaker label ${payload.display_name}`);
          }
        });
        document.querySelectorAll("[data-speaker-state-for]").forEach((state) => {
          if (state.dataset.speakerStateFor !== cluster) return;
          state.classList.remove("speaker-unconfirmed", "speaker-confirmed");
          state.classList.add(payload.identity_state === "confirmed" ? "speaker-confirmed" : "speaker-unconfirmed");
          state.textContent = payload.identity_state === "confirmed" ? "Confirmed" : "Unconfirmed";
        });
        if (saveButton) saveButton.textContent = "Save correction";
        if (payload.overview_refreshing && mediaSummaryCard) {
          mediaSummaryCard.classList.add("media-summary-stale");
          if (summaryStateLabel) {
            summaryStateLabel.className = "summary-state summary-stale";
            summaryStateLabel.textContent = "Refreshing";
          }
          if (summaryRefreshNotice) summaryRefreshNotice.hidden = false;
        }
        setSpeakerReviewStatus(payload.message || "Speaker label saved across this transcript.", "saved");
        focusSpeakerInput(cluster);
      } catch (error) {
        setSpeakerReviewStatus(error.message || "Speaker label could not be saved.", "error");
        input?.focus({ preventScroll: true });
      } finally {
        saveButton?.removeAttribute("aria-busy");
        if (saveButton) saveButton.disabled = false;
      }
    });
  });

  if (speakerReviewPanel?.open || window.location.hash === "#speaker-review") {
    openSpeakerReview(speakerReviewPanel?.dataset.focusSpeaker || "");
  }

  document.querySelectorAll("[data-seek-ms]").forEach((button) => {
    button.addEventListener("click", () => seekMedia(button.dataset.seekMs));
  });

  const followTranscriptRow = (row) => {
    if (!row || !transcriptFollow?.checked) return;
    if (speakerReviewPanel?.open) return;
    if (document.activeElement?.closest?.(".transcript-editor")) return;
    const bounds = row.getBoundingClientRect();
    const topbar = Number.parseFloat(
      getComputedStyle(document.documentElement).getPropertyValue("--topbar-height"),
    ) || 0;
    const safeTop = topbar + 18;
    const safeBottom = window.innerHeight - 24;
    if (bounds.top >= safeTop && bounds.bottom <= safeBottom) return;
    row.scrollIntoView({
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      block: "center",
    });
  };

  let updateTranscriptPosition = () => {};

  const bindTranscriptContainerControls = (container) => {
    if (!container) return;
    container.querySelectorAll("[data-seek-ms]").forEach((button) => {
      button.addEventListener("click", () => seekMedia(button.dataset.seekMs));
    });
    container.querySelectorAll("[data-speaker-review-target]").forEach((button) => {
      button.addEventListener("click", () => openSpeakerReview(
        button.dataset.speakerReviewTarget || "",
        button,
      ));
    });
    container.querySelectorAll("[data-transcript-page-link]").forEach((link) => {
      link.addEventListener("click", (event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const pageNum = Number.parseInt(link.dataset.pageTarget || "0", 10);
        if (pageNum >= 1 && transcriptContainer?.dataset.transcriptPartialUrl) {
          event.preventDefault();
          const currentMs = mediaPlayer && Number.isFinite(mediaPlayer.currentTime)
            ? mediaPlayer.currentTime * 1000
            : 0;
          continueTranscriptOnPage(pageNum, currentMs, { force: true });
        }
      });
    });
  };

  const continueTranscriptOnPage = async (targetPage, milliseconds, { force = false } = {}) => {
    if (mediaPageNavigation || !mediaFollowResumeKey) return;
    if (!force && transcriptFiltered) return;
    if (targetPage < 1 || targetPage > transcriptPages) return;
    mediaPageNavigation = true;
    const partialBase = transcriptContainer?.dataset.transcriptPartialUrl || "";
    if (partialBase && transcriptContainer) {
      try {
        const partialUrl = new URL(partialBase, window.location.origin);
        partialUrl.searchParams.set("page", String(targetPage));
        if (transcriptContainer.dataset.transcriptQuery) {
          partialUrl.searchParams.set("q", transcriptContainer.dataset.transcriptQuery);
        }
        if (transcriptContainer.dataset.transcriptSpeaker) {
          partialUrl.searchParams.set("speaker", transcriptContainer.dataset.transcriptSpeaker);
        }
        if (transcriptContainer.dataset.transcriptFlag) {
          partialUrl.searchParams.set("flag", transcriptContainer.dataset.transcriptFlag);
        }
        if (transcriptContainer.dataset.transcriptBrowse) {
          partialUrl.searchParams.set("browse", transcriptContainer.dataset.transcriptBrowse);
        }
        if (transcriptContainer.dataset.transcriptReturn) {
          partialUrl.searchParams.set("entity_return_to", transcriptContainer.dataset.transcriptReturn);
        }
        const response = await fetch(partialUrl.toString(), {
          headers: { Accept: "text/html" },
          cache: "no-store",
        });
        if (!response.ok) throw new Error("Transcript page unavailable");
        transcriptContainer.innerHTML = await response.text();
        transcriptSegments = Array.from(transcriptContainer.querySelectorAll("[data-transcript-segment]"));
        transcriptPage = targetPage;
        mediaReview.dataset.transcriptPage = String(targetPage);
        activeTranscriptSegment = null;
        bindTranscriptContainerControls(transcriptContainer);
        const pageUrl = new URL(window.location.href);
        pageUrl.searchParams.set("page", String(targetPage));
        window.history.replaceState(window.history.state, "", pageUrl.toString());
        mediaPageNavigation = false;
        updateTranscriptPosition();
        return;
      } catch (_err) {
        // Fall back to full page navigation below if partial swap fails.
      }
    }
    writeSessionValue(mediaFollowResumeKey, JSON.stringify({
      startMs: Math.max(0, Math.round(milliseconds)),
      playing: !mediaPlayer.paused,
    }));
    const url = new URL(window.location.href);
    url.searchParams.set("page", String(targetPage));
    url.searchParams.set("start_ms", String(Math.max(0, Math.round(milliseconds))));
    url.searchParams.delete("segment");
    url.hash = "";
    window.location.assign(url.toString());
  };

  if (transcriptContainer) {
    bindTranscriptContainerControls(transcriptContainer);
  }

  const followTranscriptPage = (milliseconds, activeRow) => {
    if (
      activeRow
      || !mediaResumeApplied
      || mediaPlayer?.paused
      || !transcriptFollow?.checked
      || transcriptFiltered
      || !transcriptSegments.length
    ) return;
    const firstStart = Number(transcriptSegments[0].dataset.startMs || 0);
    const last = transcriptSegments[transcriptSegments.length - 1];
    const lastEnd = Number(last.dataset.endMs || last.dataset.startMs || 0);
    if (milliseconds >= lastEnd && transcriptPage < transcriptPages) {
      continueTranscriptOnPage(transcriptPage + 1, milliseconds);
    } else if (milliseconds < firstStart && transcriptPage > 1) {
      continueTranscriptOnPage(transcriptPage - 1, milliseconds);
    }
  };

  updateTranscriptPosition = () => {
    if (!mediaPlayer) return;
    const milliseconds = mediaPlayer.currentTime * 1000;
    saveMediaResume();
    if (mediaTime) mediaTime.textContent = formatMediaTime(milliseconds);
    if (noteMediaTimeLabel) noteMediaTimeLabel.textContent = formatMediaTime(milliseconds);
    const next = transcriptSegments.find((row) => {
      const start = Number(row.dataset.startMs || 0);
      const end = Number(row.dataset.endMs || start);
      return start <= milliseconds && milliseconds < end;
    }) || null;
    followTranscriptPage(milliseconds, next);
    if (next === activeTranscriptSegment) return;
    activeTranscriptSegment?.classList.remove("is-active");
    next?.classList.add("is-active");
    activeTranscriptSegment = next;
    followTranscriptRow(next);
  };

  if (noteMediaTimeInput && noteMediaTimeLabel) {
    noteMediaTimeInput.addEventListener("input", () => {
      noteMediaTimeLabel.textContent = formatMediaTime(noteMediaTimeInput.value);
    });
  }

  if (mediaPlayer && mediaReview) {
    const initialStart = Number(mediaReview.dataset.startMs || 0);
    const applyInitialStart = () => {
      let resume = null;
      if (mediaFollowResumeKey) {
        try {
          resume = JSON.parse(readSessionValue(mediaFollowResumeKey) || "null");
          removeSessionValue(mediaFollowResumeKey);
        } catch (_error) {
          resume = null;
        }
      }
      const resumeStart = Number(resume?.startMs || initialStart);
      if (resumeStart > 0) mediaPlayer.currentTime = resumeStart / 1000;
      mediaResumeApplied = true;
      updateTranscriptPosition();
      if (resume?.playing) mediaPlayer.play().catch(() => {});
    };
    if (mediaPlayer.readyState >= 1) applyInitialStart();
    else mediaPlayer.addEventListener("loadedmetadata", applyInitialStart, { once: true });
    mediaPlayer.addEventListener("timeupdate", updateTranscriptPosition);
    mediaPlayer.addEventListener("seeked", updateTranscriptPosition);
  }

  transcriptFollow?.addEventListener("change", () => {
    if (transcriptFollow.checked) followTranscriptRow(activeTranscriptSegment);
  });

  const clipStart = document.querySelector("[data-clip-start]");
  const clipEnd = document.querySelector("[data-clip-end]");
  const clipStartDisplay = document.querySelector("[data-clip-start-display]");
  const clipEndDisplay = document.querySelector("[data-clip-end-display]");
  const setClipBoundary = (input, display) => {
    if (!mediaPlayer || !input || !display) return;
    const milliseconds = Math.max(0, Math.round(mediaPlayer.currentTime * 1000));
    input.value = String(milliseconds);
    display.value = formatMediaTime(milliseconds);
    display.dataset.manualEdited = "false";
  };
  const syncManualClipInput = (display, hidden) => {
    if (!display || !hidden) return;
    const parsed = parseMediaTime(display.value);
    if (parsed !== null) hidden.value = String(parsed);
  };
  const onManualClipEdit = (display, hidden) => {
    if (!display) return;
    display.dataset.manualEdited = "true";
    syncManualClipInput(display, hidden);
  };
  clipStartDisplay?.addEventListener("input", () => onManualClipEdit(clipStartDisplay, clipStart));
  clipEndDisplay?.addEventListener("input", () => onManualClipEdit(clipEndDisplay, clipEnd));
  clipStartDisplay?.addEventListener("change", () => onManualClipEdit(clipStartDisplay, clipStart));
  clipEndDisplay?.addEventListener("change", () => onManualClipEdit(clipEndDisplay, clipEnd));
  document.querySelector("[data-set-clip-start]")?.addEventListener("click", () => {
    setClipBoundary(clipStart, clipStartDisplay);
  });
  document.querySelector("[data-set-clip-end]")?.addEventListener("click", () => {
    setClipBoundary(clipEnd, clipEndDisplay);
  });

  document.querySelector("[data-clip-form]")?.addEventListener("submit", (event) => {
    if (clipStartDisplay?.dataset.manualEdited === "true") syncManualClipInput(clipStartDisplay, clipStart);
    if (clipEndDisplay?.dataset.manualEdited === "true") syncManualClipInput(clipEndDisplay, clipEnd);
    const start = Number(clipStart?.value || 0);
    const end = Number(clipEnd?.value || 0);
    if (end - start < 1000 || end - start > 600000) {
      event.preventDefault();
      window.alert("Choose a clip between one second and ten minutes.");
    }
  });

  const pollMediaJob = async () => {
    if (!mediaStatusUrl) return;
    try {
      const response = await fetch(mediaStatusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Status unavailable");
      const progress = Math.max(0, Math.min(1, Number(payload.progress || 0)));
      if (mediaStage) mediaStage.textContent = payload.stage || "Transcribing";
      if (mediaMessage && payload.message) mediaMessage.textContent = payload.message;
      if (mediaPercent) mediaPercent.textContent = `${Math.round(progress * 100)}%`;
      if (mediaProgress) mediaProgress.style.width = `${progress * 100}%`;
      const nextPlaybackState = payload.playback_state || "unknown";
      if (playbackStatus) {
        playbackStatus.dataset.state = nextPlaybackState;
        playbackStatus.className = `playback-compatibility playback-${nextPlaybackState}`;
        if (playbackTitle) {
          playbackTitle.textContent = nextPlaybackState === "ready"
            ? "Browser playback ready"
            : nextPlaybackState === "original"
              ? "Original format ready"
              : nextPlaybackState === "failed"
                ? "Compatibility copy needs attention"
                : "Preparing browser playback";
        }
        if (playbackMessage && payload.playback_message) {
          playbackMessage.textContent = payload.playback_message;
        }
      }
      const transcriptChanged = payload.state !== observedMediaJobState
        && ["succeeded", "degraded", "failed", "needs_review", "playback_only"].includes(payload.state);
      const playbackChanged = nextPlaybackState !== observedPlaybackState
        && ["original", "ready", "failed"].includes(nextPlaybackState);
      const summaryChanged = payload.summary_state !== observedSummaryState
        && ["ready", "failed", "stale"].includes(payload.summary_state);
      observedMediaJobState = payload.state;
      observedPlaybackState = nextPlaybackState;
      observedSummaryState = payload.summary_state;
      if (transcriptChanged || playbackChanged || summaryChanged) {
        const url = new URL(window.location.href);
        if (mediaPlayer && Number.isFinite(mediaPlayer.currentTime)) {
          url.searchParams.set("start_ms", String(Math.max(0, Math.round(mediaPlayer.currentTime * 1000))));
        }
        const nextUrl = url.toString();
        if (nextUrl === window.location.href) window.location.reload();
        else window.location.replace(nextUrl);
        return;
      }
      const active = ["queued", "running"].includes(payload.state)
        || ["queued", "processing", "unknown"].includes(nextPlaybackState)
        || ["queued", "running", "stale"].includes(payload.summary_state);
      if (!active) return;
    } catch (_error) {
      if (mediaMessage) mediaMessage.textContent = "Status reconnecting; this work is still saved.";
      if (playbackMessage) playbackMessage.textContent = "Playback status is reconnecting; the original video remains saved.";
    }
    mediaPollTimer = window.setTimeout(pollMediaJob, 2500);
  };
  if (
    mediaStatusUrl
    && (
      ["queued", "running"].includes(observedMediaJobState)
      || ["queued", "processing", "unknown"].includes(observedPlaybackState)
      || ["queued", "running", "stale"].includes(observedSummaryState)
    )
  ) pollMediaJob();

  const focusedHash = /^#segment-\d+$/.test(window.location.hash) ? window.location.hash : "";
  const focusedTranscript = document.querySelector(".transcript-segment.focus-segment")
    || (focusedHash ? document.querySelector(focusedHash) : null);
  if (focusedTranscript) {
    window.requestAnimationFrame(() => focusedTranscript.scrollIntoView({ block: "center" }));
  }

  window.caseIntelligenceMedia = { seekMedia, formatMediaTime, updateTranscriptPosition };

  window.addEventListener("pagehide", () => {
    saveMediaResume(true);
    window.clearTimeout(mediaPollTimer);
    window.clearTimeout(mediaActivityTimer);
  });

})();
