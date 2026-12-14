/* One matter-wide, durable preparation projection shared by every workspace. */
(() => {
  const readiness = document.querySelector("[data-matter-readiness]");
  if (!readiness) return;
  let readinessTimer = 0;
  let pending = false;
  const panel = document.querySelector("[data-intake-refresh]");
  panel?.addEventListener("input", (event) => {
    if (event.target.closest(".source-library-filters, .source-collection-rename")) panel.dataset.edited = "true";
  });

  const refreshPanel = async () => {
    const editing = () => panel.dataset.edited || panel.matches(":focus-within")
      || panel.querySelector("details[open]:not(.source-filter-panel), [data-source-select]:checked");
    if (editing()) return;
    const response = await fetch(window.location.href, {cache: "no-store", redirect: "error"});
    if (!response.ok) throw new Error("Review queue unavailable");
    const html = new DOMParser().parseFromString(await response.text(), "text/html");
    const replacement = html.querySelector("[data-intake-refresh]");
    if (!replacement || editing()) return;
    const filters = replacement.querySelector(".source-filter-panel");
    if (filters) filters.open = panel.querySelector(".source-filter-panel").open;
    panel.replaceChildren(...replacement.childNodes);
    pending = false;
  };

  const renderReadiness = (payload) => {
    ["empty", "preparing", "attention", "ready", "review"].forEach((state) => {
      readiness.classList.toggle(`state-${state}`, payload.state === state);
    });
    readiness.dataset.state = payload.state || "";
    readiness.dataset.canQuery = payload.can_query === true ? "true" : "false";
    const counts = readiness.querySelector("[data-readiness-count]");
    if (counts.textContent !== payload.badge) {
      counts.textContent = payload.badge;
      pending = Boolean(panel);
    }
    const action = readiness.querySelector("[data-readiness-action]");
    action.href = payload.action_url || payload.sources_url;
    action.textContent = payload.action_url ? payload.action_label : "Open Source Library";
    const headline = readiness.querySelector("[data-readiness-headline]");
    const summary = readiness.querySelector("[data-readiness-summary]");
    const guidance = readiness.querySelector("[data-readiness-guidance]");
    const progress = readiness.querySelector("[data-readiness-progress]");
    if (headline) headline.textContent = payload.headline || "Matter status";
    if (summary) summary.textContent = payload.summary || "";
    if (guidance) guidance.textContent = payload.guidance || "";
    if (progress) progress.style.width = `${Math.max(0, Math.min(100, payload.progress_percent || 0))}%`;

    const activity = readiness.querySelector("[data-readiness-activity]");
    if (activity) {
      activity.replaceChildren();
      (payload.active_work || []).forEach((item) => {
        const line = document.createElement("span");
        line.dataset.workKey = item.key || "";
        const count = document.createElement("strong");
        count.textContent = String(item.count || 0);
        line.append(count, document.createTextNode(` ${item.label || "Working"}`));
        activity.append(line);
      });
      activity.hidden = !(payload.active_work || []).length;
    }
    (payload.stages || []).forEach((stage) => {
      const row = readiness.querySelector(`[data-processing-stage="${stage.key}"]`);
      if (!row) return;
      ["waiting", "working", "complete", "attention", "review"].forEach((state) => {
        row.classList.toggle(`state-${state}`, stage.state === state);
      });
      row.querySelector("[data-stage-description]").textContent = stage.description || "";
      row.querySelector("[data-stage-label]").textContent = stage.label || "";
      const count = row.querySelector("[data-stage-count]");
      const state = row.querySelector("[data-stage-state]");
      if (count) count.textContent = stage.count_label || "";
      if (state) state.textContent = stage.state_label || "";
    });
    const discovery = readiness.querySelector("[data-readiness-discovery]");
    if (discovery) {
      const found = payload.discovery || {};
      discovery.textContent = found.label || "";
      if (found.href) discovery.setAttribute("href", found.href);
      discovery.classList.toggle("is-working", found.working === true);
      discovery.hidden = !found.label;
    }
    const overview = readiness.querySelector("[data-processing-overview-note]");
    if (overview) {
      overview.textContent = payload.overview_note || "";
      overview.hidden = !payload.overview_note;
    }
    const updated = readiness.querySelector("[data-readiness-updated]");
    if (updated) updated.textContent = payload.state === "review"
      ? "Saved · Recordings are available for review."
      : "Updated just now · Work continues if you leave this page.";

    window.dispatchEvent(new CustomEvent("exculpata:readiness", { detail: payload }));
  };

  let polling = false;
  const pollReadiness = async () => {
    if (polling) return;
    polling = true;
    window.clearTimeout(readinessTimer);
    try {
      const response = await fetch(readiness.dataset.statusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.message || "Matter status is unavailable.");
      if (!payload.state || !Number.isInteger(payload.total_count)) throw new Error("Invalid matter status");
      renderReadiness(payload);
      if (pending) await refreshPanel();
      readinessTimer = window.setTimeout(pollReadiness, payload.poll_after_ms || 8000);
    } catch (_error) {
      const updated = readiness.querySelector("[data-readiness-updated]");
      if (updated) updated.textContent = "Status update paused · Reconnecting automatically. Background work continues.";
      readinessTimer = window.setTimeout(pollReadiness, 5000);
    } finally {
      polling = false;
    }
  };

  document.querySelector("[data-upload-form]")?.addEventListener("intake-recorded", pollReadiness);
  readinessTimer = window.setTimeout(pollReadiness, 1200);
  window.addEventListener("pagehide", () => window.clearTimeout(readinessTimer));
})();

(() => {
  const main = document.querySelector("#main-content");
  const skip = document.querySelector(".skip-link");
  if (!main || !skip) return;
  skip.addEventListener("click", (event) => {
    event.preventDefault();
    main.focus({ preventScroll: true });
    main.scrollIntoView({ block: "start", behavior: "instant" });
  });
})();

/* A workspace-wide activity drawer keeps background work visible across pages. */
(() => {
  const body = document.body;
  const onWorkbenchEvent = (name, handler) => {
    window.addEventListener(`exculpata:${name}`, handler);
    window.addEventListener(`recordbench:${name}`, handler);
  };
  const drawer = document.querySelector("[data-activity-drawer]");
  const contentSlot = drawer?.querySelector("[data-activity-body]");
  const toggle = document.querySelector("[data-activity-toggle]");
  const scrim = document.querySelector("[data-activity-scrim]");
  const badge = document.querySelector("[data-activity-badge]");
  if (!drawer || !contentSlot || !toggle) return;

  const closeButton = drawer.querySelector("[data-activity-close]");
  const backgroundState = new Map();
  let activityTimer = 0;
  let loaded = false;
  let loading = false;
  let opener = null;
  let pageHidden = false;

  const isOpen = () => body.classList.contains("activity-open");
  const canFocus = (element) => element instanceof HTMLElement && element.isConnected
    && (element.tabIndex >= 0 || element.hasAttribute("tabindex") || element.isContentEditable)
    && !element.matches(":disabled") && !element.closest("[inert], [hidden]") && element.getClientRects().length > 0
    && getComputedStyle(element).visibility !== "hidden";
  const focusable = () => Array.from(drawer.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')).filter(canFocus);
  const focusClose = () => (canFocus(closeButton) ? closeButton : drawer).focus({ preventScroll: true });

  // Only siblings along the dialog's ancestor path are background. Making the
  // whole app frame inert would also disable the dialog nested inside it.
  const suspendBackground = () => {
    for (let active = drawer; active && active !== body; active = active.parentElement) {
      for (const sibling of active.parentElement.children) {
        if (sibling === active || sibling === scrim || !(sibling instanceof HTMLElement)) continue;
        if (!backgroundState.has(sibling)) backgroundState.set(sibling, sibling.getAttribute("inert"));
        sibling.inert = true;
      }
    }
  };
  const restoreBackground = () => {
    for (const [element, previous] of backgroundState) {
      if (previous === null) element.removeAttribute("inert");
      else element.setAttribute("inert", previous);
    }
    backgroundState.clear();
  };

  const setActivityOpen = (open) => {
    if (open === isOpen()) return;
    if (open) opener = document.activeElement;
    body.classList.toggle("activity-open", open);
    drawer.setAttribute("aria-hidden", open ? "false" : "true");
    drawer.inert = !open;
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", open ? "Close background activity" : "Open background activity");
    if (open) {
      suspendBackground();
      focusClose();
      refreshActivity();
    } else {
      restoreBackground();
      const target = canFocus(opener) ? opener : canFocus(toggle) ? toggle : document.querySelector("#main-content");
      target?.focus({ preventScroll: true });
      opener = null;
    }
  };

  const updateActivityBadge = (content) => {
    if (!badge || !content) return;
    const count = Number(content.dataset.badgeCount || 0);
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.hidden = count <= 0;
    toggle.classList.toggle("has-attention", Number(content.dataset.attentionCount || 0) > 0);
    toggle.classList.toggle("is-working", Number(content.dataset.activeCount || 0) > 0);
  };

  const scheduleActivity = (delay) => {
    window.clearTimeout(activityTimer);
    if (!pageHidden) activityTimer = window.setTimeout(refreshActivity, Math.max(Number(delay) || 15000, 1500));
  };

  async function refreshActivity() {
    if (loading || document.visibilityState === "hidden") {
      scheduleActivity(3000);
      return;
    }
    loading = true;
    const loadingPanel = contentSlot.querySelector("[data-activity-loading]");
    if (loadingPanel) {
      loadingPanel.querySelector("strong").textContent = "Checking background work…";
      loadingPanel.querySelector(".activity-loading-mark").hidden = false;
      loadingPanel.querySelector("[data-activity-error]").hidden = true;
      // Keep a focused Retry button in place until a successful response lands.
      loadingPanel.querySelector("[data-activity-retry]").setAttribute("aria-disabled", "true");
    }
    try {
      const response = await fetch(drawer.dataset.activityUrl, {
        headers: { Accept: "text/html" },
        cache: "no-store",
      });
      if (!response.ok) throw new Error("Activity is temporarily unavailable.");
      const holder = document.createElement("div");
      holder.innerHTML = await response.text();
      const content = holder.querySelector("[data-activity-content]");
      if (!content) throw new Error("Activity response was incomplete.");
      const focused = document.activeElement;
      const replaceFocused = isOpen() && contentSlot.contains(focused);
      const action = focused?.dataset?.activityAction;
      const scrollTop = contentSlot.querySelector(".activity-list")?.scrollTop || 0;
      contentSlot.replaceChildren(content);
      // The permanent header never loses focus. A replaced record action keeps
      // its identity, even when a new status changes its position in the list.
      if (replaceFocused) {
        const replacement = action && Array.from(content.querySelectorAll("[data-activity-action]"))
          .find((element) => element.dataset.activityAction === action);
        if (canFocus(replacement)) replacement.focus({ preventScroll: true });
        else focusClose();
      }
      const list = content.querySelector(".activity-list");
      if (list) list.scrollTop = scrollTop;
      updateActivityBadge(content);
      loaded = true;
      scheduleActivity(content.dataset.pollAfterMs);
    } catch (_error) {
      if (loadingPanel?.isConnected) {
        loadingPanel.querySelector("strong").textContent = "Activity couldn’t be updated.";
        loadingPanel.querySelector(".activity-loading-mark").hidden = true;
        loadingPanel.querySelector("[data-activity-error]").hidden = false;
        const retry = loadingPanel.querySelector("[data-activity-retry]");
        retry.hidden = false;
        retry.removeAttribute("aria-disabled");
      }
      if (loaded) {
        contentSlot.querySelector("[data-activity-content]")?.classList.add("is-stale");
        const updated = contentSlot.querySelector("[data-activity-updated]");
        if (updated) updated.textContent = "Updates paused. Retrying…";
      }
      scheduleActivity(5000);
    } finally {
      loading = false;
    }
  }

  toggle.addEventListener("click", () => setActivityOpen(!isOpen()));
  scrim?.addEventListener("click", () => setActivityOpen(false));
  drawer.addEventListener("click", (event) => {
    if (event.target.closest("[data-activity-close]")) setActivityOpen(false);
    if (event.target.closest("[data-activity-retry]")) refreshActivity();
  });
  document.addEventListener("focusin", (event) => {
    if (isOpen() && !drawer.contains(event.target)) focusClose();
  });
  document.addEventListener("keydown", (event) => {
    if (!isOpen()) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      setActivityOpen(false);
    } else if (event.key === "Tab") {
      const items = focusable();
      const first = items[0], last = items.at(-1);
      if (!items.length) {
        event.preventDefault();
        drawer.focus({ preventScroll: true });
      } else if (!drawer.contains(document.activeElement) || document.activeElement === drawer) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus({ preventScroll: true });
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus({ preventScroll: true });
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus({ preventScroll: true });
      }
    }
  }, true);
  onWorkbenchEvent("readiness", () => scheduleActivity(400));
  window.addEventListener("pagehide", () => {
    pageHidden = true;
    window.clearTimeout(activityTimer);
  });
  window.addEventListener("pageshow", () => {
    pageHidden = false;
    scheduleActivity(600);
  });
  scheduleActivity(600);
})();

/* Per-workflow progress polling. */
(() => {
  const workflowMonitors = Array.from(document.querySelectorAll("[data-workflow-monitor]"));
  const workflowTimers = [];
  const monitorWorkflow = (panel) => {
    if (!panel?.dataset.statusUrl || panel.dataset.terminal === "true") return;
    panel.setAttribute("aria-live", "polite");
    const poll = async () => {
      if (document.visibilityState === "hidden") {
        workflowTimers.push(window.setTimeout(poll, 2500));
        return;
      }
      try {
        const response = await fetch(panel.dataset.statusUrl, {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!response.ok) throw new Error("Workflow status unavailable");
        const status = await response.json();
        const state = panel.querySelector("[data-workflow-state]");
        const stage = panel.querySelector("[data-workflow-stage]");
        const label = panel.querySelector("[data-workflow-progress-label]");
        const progress = panel.querySelector("[data-workflow-progress]");
        let eta = panel.querySelector("[data-workflow-eta]");
        if (!eta && progress?.parentElement) {
          eta = document.createElement("small");
          eta.className = "workflow-eta";
          eta.dataset.workflowEta = "";
          progress.parentElement.append(eta);
        }
        if (state) {
          state.textContent = String(status.state || "working").replaceAll("_", " ");
          state.className = `workflow-state-badge state-${status.state || "running"}`;
        }
        if (stage) stage.textContent = status.message || "Working…";
        const budget = panel.querySelector("[data-workflow-budget]");
        if (budget && status.review_budget_description) {
          budget.textContent = status.review_budget_description;
        }
        const completed = status.completed_steps ?? status.reviewed_count ?? 0;
        const total = status.total_steps ?? status.snapshot_count ?? 0;
        if (label) {
          label.textContent = `${Number(completed).toLocaleString()} / ${total ? Number(total).toLocaleString() : "—"} ${"snapshot_count" in status ? "sources" : "steps"}`;
        }
        if (progress) {
          progress.max = Math.max(Number(total) || 1, 1);
          progress.value = Number(completed) || 0;
        }
        if (eta) eta.textContent = status.eta_label || "";
        const counts = panel.querySelectorAll(".run-counts strong");
        const liveValues = "snapshot_count" in status
          ? [status.included_count, status.excluded_count, status.attention_count]
          : [status.candidate_count, status.evidence_count];
        liveValues.forEach((value, index) => {
          if (counts[index] && value !== undefined) {
            counts[index].textContent = Number(value).toLocaleString();
          }
        });
        if (status.terminal === true) {
          panel.dataset.terminal = "true";
          if (status.result_url) window.location.assign(status.result_url);
          return;
        }
      } catch (_error) {
        // Durable workflow state remains available after refresh; a transient
        // polling failure should not imply that the underlying run failed.
      }
      workflowTimers.push(window.setTimeout(poll, 2000));
    };
    workflowTimers.push(window.setTimeout(poll, 900));
  };
  workflowMonitors.forEach(monitorWorkflow);

  window.addEventListener("pagehide", () => {
    workflowTimers.forEach((timer) => window.clearTimeout(timer));
  });
})();
