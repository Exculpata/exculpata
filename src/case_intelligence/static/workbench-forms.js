(() => {
  const body = document.body;
  const onWorkbenchEvent = (name, handler) => {
    window.addEventListener(`exculpata:${name}`, handler);
    window.addEventListener(`recordbench:${name}`, handler);
  };
  const csrfToken = body.dataset.csrfToken || "";
  // Match controls-to-spaces-v1 at this DOM boundary. Structured excerpts and
  // their full-unit digests remain exact; the Unicode flag preserves valid
  // supplementary characters while replacing lone surrogate code points.
  const presentCitedText = (value) => typeof value === "string"
    ? value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\ud800-\udfff\ufffe\uffff]/gu, " ")
    : "";
  const citedContextRequests = new WeakMap();
  const clearCitedContext = (details) => {
    citedContextRequests.get(details)?.abort();
    citedContextRequests.delete(details);
    details.removeAttribute("aria-busy");
    details.querySelector("[data-context-result]").hidden = true;
    ["source", "excerpt", "version", "digest"].forEach((field) => {
      details.querySelector(`[data-context-${field}]`).textContent = "";
    });
    const sourceLink = details.querySelector("[data-context-source-link]");
    sourceLink.hidden = true;
    sourceLink.removeAttribute("href");
    const retry = details.querySelector("[data-context-retry]");
    retry.hidden = true;
    retry.removeAttribute("aria-disabled");
    details.querySelector("[data-context-status]").textContent = "";
  };

  const loadCitedContext = async (details) => {
    const retry = details.querySelector("[data-context-retry]");
    const retryHadFocus = document.activeElement === retry;
    clearCitedContext(details);
    if (!details.open || !details.isConnected) return;
    const controller = new AbortController();
    citedContextRequests.set(details, controller);
    details.setAttribute("aria-busy", "true");
    const status = details.querySelector("[data-context-status]");
    status.textContent = "Checking access and cited source version…";
    if (retryHadFocus) {
      retry.hidden = false;
      retry.setAttribute("aria-disabled", "true");
      retry.focus({ preventScroll: true });
    }
    const isCurrent = () => (
      details.open && details.isConnected && citedContextRequests.get(details) === controller
    );
    const finishRetry = (visible) => {
      if (!visible && document.activeElement === retry) details.querySelector("summary").focus({ preventScroll: true });
      retry.hidden = !visible;
      retry.removeAttribute("aria-disabled");
    };
    try {
      const response = await fetch(`${details.dataset.contextUrl}?format=json`, {
        cache: "no-store",
        credentials: "same-origin",
        redirect: "error",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (!response.ok) throw new Error("Cited context unavailable");
      const context = await response.json();
      if (!isCurrent()) return;
      if (!context || !["available", "unavailable"].includes(context.state)) throw new Error("Invalid cited context");
      status.textContent = typeof context.notice === "string" ? context.notice : "";
      if (context.state === "unavailable") {
        if (!status.textContent) status.textContent = "Cited context is unavailable. Review the comparison page for details.";
        finishRetry(true);
        return;
      }
      if (typeof context.excerpt !== "string" || !context.excerpt) throw new Error("Missing cited context");
      const text = presentCitedText;
      details.querySelector("[data-context-source]").textContent = [text(context.source_name), text(context.location)].filter(Boolean).join(" · ");
      details.querySelector("[data-context-excerpt]").textContent = Array.from(presentCitedText(context.excerpt)).slice(0, 6000).join("");
      details.querySelector("[data-context-version]").textContent = text(context.source_version_id) || "Not recorded";
      details.querySelector("[data-context-digest]").textContent = text(context.excerpt_digest) || "Not recorded";
      if (typeof context.source_href === "string" && context.source_href.startsWith("/matters/")) {
        const sourceURL = new URL(context.source_href, window.location.origin);
        if (sourceURL.origin === window.location.origin) {
          const sourceLink = details.querySelector("[data-context-source-link]");
          sourceLink.href = sourceURL.href;
          sourceLink.hidden = false;
        }
      }
      details.querySelector("[data-context-result]").hidden = false;
      if (!status.textContent) status.textContent = "Cited context loaded. Compare it with the passage above.";
      finishRetry(false);
    } catch (_error) {
      if (!isCurrent()) return;
      status.textContent = "Cited context could not be loaded. Try again or open the comparison page.";
      finishRetry(true);
    } finally {
      if (isCurrent()) details.removeAttribute("aria-busy");
    }
  };

  // Capture native toggle events so replaced assistant fragments work as well.
  document.addEventListener("toggle", (event) => {
    const details = event.target;
    if (!(details instanceof HTMLDetailsElement) || !details.matches("[data-cited-context]")) return;
    if (details.open) loadCitedContext(details);
    else clearCitedContext(details);
  }, true);
  document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const retry = event.target.closest("[data-context-retry]");
    if (!retry || retry.getAttribute("aria-disabled") === "true") return;
    const details = retry.closest("[data-cited-context]");
    if (details?.open) loadCitedContext(details);
  });

  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm || "Continue?")) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    });
  });

  document.querySelectorAll("[data-working-form]").forEach((form) => {
    form.addEventListener("submit", () => {
      form.setAttribute("aria-busy", "true");
      const button = form.querySelector('button[type="submit"]');
      if (!button) return;
      button.disabled = true;
      button.textContent = form.dataset.workingLabel || "Working…";
    });
  });

  const criterionTemplates = {
    person: {
      title: "References to [person or organization]",
      instructions: "Mark a source for review when it names or clearly refers to [person or organization] in connection with [topic or event].",
      include: "Count aliases, titles, initials, and clear contextual references to the same person or organization.",
      exclude: "Leave out unrelated people or organizations with a similar name and incidental directory-style mentions.",
    },
    date: {
      title: "Events during [date range]",
      instructions: "Mark a source for review when it describes an event that occurred between [start date] and [end date].",
      include: "Count explicit dates and events whose date can be established from the surrounding passage.",
      exclude: "Leave out document creation dates and dates outside the range unless they describe an event inside the range.",
    },
    topic: {
      title: "Materials about [topic or event]",
      instructions: "Mark a source for review when it contains substantive information about [topic or event].",
      include: "Count direct descriptions, attributed statements, and records that materially explain the topic or event.",
      exclude: "Leave out passing mentions that add no substantive information and unrelated uses of the same words.",
    },
  };
  document.querySelectorAll("[data-criterion-form]").forEach((form) => {
    const fields = {
      title: form.querySelector("[data-criterion-title]"),
      instructions: form.querySelector("[data-criterion-instructions]"),
      include: form.querySelector("[data-criterion-include]"),
      exclude: form.querySelector("[data-criterion-exclude]"),
    };
    form.querySelectorAll("[data-criterion-template]").forEach((button) => {
      button.setAttribute("aria-pressed", "false");
      button.addEventListener("click", () => {
        const template = criterionTemplates[button.dataset.criterionTemplate];
        if (!template) return;
        Object.entries(fields).forEach(([key, field]) => {
          if (field) field.value = template[key] || "";
        });
        form.querySelectorAll("[data-criterion-template]").forEach((choice) => {
          choice.setAttribute("aria-pressed", choice === button ? "true" : "false");
        });
        fields.title?.focus({ preventScroll: true });
        fields.title?.select();
      });
    });
  });

  const notebookContext = document.querySelector(".composer-notebook-context");
  const notebookSelections = Array.from(
    notebookContext?.querySelectorAll('input[name="notebook_item"]') || [],
  );
  const notebookModes = Array.from(
    notebookContext?.querySelectorAll('input[name="notebook_mode"]') || [],
  );
  notebookSelections.forEach((selection) => {
    selection.addEventListener("change", () => {
      if (selection.checked) notebookModes.forEach((mode) => { mode.checked = false; });
      if (!notebookSelections.some((item) => item.checked) && !notebookModes.some((mode) => mode.checked)) {
        const off = notebookModes.find((mode) => mode.value === "");
        if (off) off.checked = true;
      }
    });
  });
  notebookModes.forEach((mode) => {
    mode.addEventListener("change", () => {
      if (mode.checked) notebookSelections.forEach((selection) => { selection.checked = false; });
    });
  });

  const downloadStatus = document.querySelector("[data-download-status]");
  let downloadStatusTimer;
  document.querySelectorAll("[data-download]").forEach((link) => {
    link.addEventListener("click", () => {
      if (!downloadStatus) return;
      window.clearTimeout(downloadStatusTimer);
      downloadStatus.hidden = false;
      downloadStatus.textContent = "Preparing your download. Your browser will show the file when it is ready.";
      downloadStatusTimer = window.setTimeout(() => {
        downloadStatus.textContent = "Download requested. If it did not appear, choose the export again.";
      }, 2500);
    });
  });

  document.querySelectorAll("[data-courtroom-download]").forEach(link => {
    const report = document.createElement("div");
    report.className = "notice notice-neutral download-status";
    report.setAttribute("role", "status");
    report.hidden = true;
    link.after(report);
    link.addEventListener("click", async event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (link.hasAttribute("aria-busy")) return;
      report.hidden = false;
      report.textContent = "Verifying original files and preparing the offline archive…";
      link.setAttribute("aria-busy", "true");
      try {
        const target = new URL(link.href);
        const limited = target.searchParams.has("disclose");
        const response = await fetch(target, {
          mode:"same-origin", credentials:"same-origin", cache:"no-store", redirect:"error"
        });
        const root = response.headers.get("X-Exculpata-Root-SHA256");
        const kind = response.headers.get("X-Exculpata-Root-Kind");
        const digest = response.headers.get(limited ? "X-Exculpata-Proof-SHA256" : "X-Courtroom-Manifest-SHA256");
        if (!response.ok || kind !== (limited ? "independent-disclosure" : "private-binder") ||
            ![root,digest].every(value => /^[a-f0-9]{64}$/.test(value))) {
          throw Error("Unverified archive");
        }
        const file = document.createElement("a");
        file.download = limited ? "independent-disclosure.zip" : "courtroom-binder.zip";
        file.href = URL.createObjectURL(await response.blob());
        file.click();
        window.setTimeout(() => URL.revokeObjectURL(file.href), 60000);
        const code = document.createElement("code");
        code.textContent = root;
        const checksum = document.createElement("code");
        checksum.textContent = digest;
        report.replaceChildren(limited
          ? "This independent disclosure has a new root. To open a saved binder, use its original ZIP and --select. "
          : "Keep this private binder and use --select for openings under its root. ",
          "Save both values separately on a trusted device. Merkle root ",code,
          document.createElement("br"),limited ? "Proof SHA-256 " : "Manifest SHA-256 ", checksum);
      } catch {
        report.textContent = "Export unavailable. Check sign-in, access and export readiness, then try again.";
      } finally {
        link.removeAttribute("aria-busy");
      }
    });
  });
  const conversationLibrary = document.querySelector("[data-conversation-library]");
  const conversationFilter = conversationLibrary?.querySelector("[data-conversation-filter]");
  const conversationGroups = Array.from(
    conversationLibrary?.querySelectorAll("[data-conversation-group]") || [],
  );
  const conversationFilterEmpty = conversationLibrary?.querySelector(
    "[data-conversation-filter-empty]",
  );

  const filterConversations = () => {
    const query = (conversationFilter?.value || "").trim().toLocaleLowerCase();
    let visibleTotal = 0;
    conversationGroups.forEach((group) => {
      const items = Array.from(group.querySelectorAll("[data-conversation-item]"));
      let visibleInGroup = 0;
      items.forEach((item) => {
        const title = item.querySelector(".conversation-history-item > span")?.textContent || "";
        const visible = !query || title.toLocaleLowerCase().includes(query);
        item.hidden = !visible;
        if (visible) visibleInGroup += 1;
      });
      group.hidden = visibleInGroup === 0;
      const count = group.querySelector("[data-conversation-group-count]");
      if (count) count.textContent = String(visibleInGroup);
      if (query && visibleInGroup && group.matches("details")) group.open = true;
      visibleTotal += visibleInGroup;
    });
    if (conversationFilterEmpty) conversationFilterEmpty.hidden = visibleTotal !== 0;
  };

  conversationFilter?.addEventListener("input", filterConversations);
  conversationFilter?.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !conversationFilter.value) return;
    conversationFilter.value = "";
    filterConversations();
  });

  const library = document.querySelector("#source-library");
  const updateSelection = (event) => {
    const form = library?.querySelector("[data-source-bulk-form]");
    if (!form) return;
    const all = form.querySelector("[data-source-select-all]");
    const rows = Array.from(library.querySelectorAll("[data-source-select]:enabled"));
    if (event?.target === all) rows.forEach((row) => { row.checked = all.checked; });
    const checked = rows.filter((row) => row.checked).length;
    all.checked = Boolean(checked) && checked === rows.length;
    all.indeterminate = checked > 0 && checked < rows.length;
    const action = form.elements.action.value;
    for (const [key, field] of [["move", "collection_id"], ["add_to_set", "source_set_id"], ["create_set", "source_set_name"]]) {
      const control = form.elements[field];
      control.hidden = action !== key;
      control.required = action === key;
    }
    form.querySelector("[data-source-selected-count]").textContent = String(checked);
    form.querySelector("[data-source-bulk-submit]").disabled = !checked || !action;
    form.classList.toggle("has-selection", checked > 0);
  };
  library?.addEventListener("change", updateSelection);
  updateSelection();

  const questionForm = document.querySelector("[data-question-form]");
  const answerRequestKey = questionForm?.querySelector("[data-answer-request-key]");
  const newAnswerRequestKey = () => refreshRequestKey(answerRequestKey);
  if (questionForm) {
    const textarea = questionForm.querySelector("textarea");
    const thread = document.querySelector("[data-thread]");
    const status = document.querySelector("[data-answer-wait-status]");
    const title = status.querySelector("[data-answer-wait-title]");
    const message = status.querySelector("[data-answer-wait-message]");
    const buttons = status.querySelectorAll("button");
    const hint = questionForm.querySelector("[data-composer-readiness-hint]");
    const coverage = questionForm.querySelector("[data-conversation-coverage]");
    const receipt = status.querySelector("[data-answer-context]");
    const saved = status.querySelector("[data-request-saved]");
    const scope = questionForm.querySelector("select");
    notebookContext.addEventListener("change", () => {
      const selected = notebookContext.querySelector('input:checked:not([value=""])');
      const label = scope.value ? "Selected set" : "Scope";
      notebookContext.querySelector("summary").textContent = selected ? `${label} · Context on` : `${label} & context`;
    });
    const notice = (label, detail = "") => {
      status.hidden = false;
      title.textContent = label;
      message.textContent = detail;
    };
    let pending = textarea.readOnly || questionForm.dataset.reviewWorkActive === "true";
    let pollTimer;
    let request = 0;
    const busy = (waiting) => {
      pending = waiting;
      const ready = questionForm.dataset.sourcesReady === "true";
      textarea.readOnly = pending;
      textarea.disabled = !ready;
      questionForm.setAttribute("aria-busy", String(pending));
      questionForm.querySelectorAll("button[type=submit]").forEach((button) => {
        button.disabled = pending || !ready;
      });
    };
    onWorkbenchEvent("readiness", ({detail}) => {
      questionForm.dataset.sourcesReady = String(detail.can_query);
      scope.options[0].textContent = `All searchable sources (${detail.searchable_count || 0})`;
      hint.textContent = detail.can_query ? "" : detail.guidance;
      coverage.hidden = !detail.partial_query;
      coverage.querySelector("p").textContent = detail.coverage_notice;
      coverage.querySelector("a").href = detail.sources_url;
      busy(pending);
    });
    textarea.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      if (!pending) questionForm.requestSubmit(questionForm.querySelector(".ask-button"));
    });
    const resize = () => {
      textarea.style.height = "auto";
      textarea.style.height = `${Math.min(textarea.scrollHeight, 126)}px`;
    };
    textarea.addEventListener("input", resize);
    const complete = async (job, current) => {
      const response = await fetch(job.workspace_url, { cache: "no-store", redirect: "error" });
      const page = document.createElement("template");
      page.innerHTML = await response.text();
      if (current !== request) return;
      const updated = page.content.querySelector("[data-thread]");
      const nextKey = page.content.querySelector("[data-answer-request-key]");
      if (!response.ok || updated?.dataset.thread !== thread.dataset.thread || !nextKey) {
        throw new Error("Unable to reopen the saved conversation.");
      }
      thread.replaceChildren(...updated.children);
      document.querySelector("#conversation-heading").textContent = job.conversation_title;
      const selected = conversationLibrary.querySelector('[aria-current="true"]');
      const revised = page.content.querySelector('[data-conversation-library] [aria-current="true"]');
      if (selected && revised) selected.replaceWith(revised);
      answerRequestKey.value = nextKey.value;
      status.hidden = true;
      status.dataset.answerStatusUrl = "";
      busy(false);
      thread.lastElementChild?.scrollIntoView({ block: "nearest" });
      window.dispatchEvent(new CustomEvent("exculpata:answer-complete", { detail: job }));
    };
    // A later submit, cancel or retry supersedes any pending status response.
    const update = async (url, submission = null) => {
      const current = ++request;
      window.clearTimeout(pollTimer);
      busy(true);
      if (submission) {
        buttons.forEach((button) => { button.hidden = true; });
        receipt.hidden = true;
        saved.hidden = true;
        notice("Saving request…");
      }
      const poll = (delay) => { pollTimer = window.setTimeout(() => update(status.dataset.answerStatusUrl), delay); };
      try {
        const response = await fetch(url, {
          method: submission ? "POST" : "GET", cache: "no-store", redirect: "error",
          body: submission, headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
        });
        const job = await response.json();
        if (current !== request) return;
        if (!response.ok) throw new Error(job.message || job.detail || "Could not confirm this request.");
        if (job.destination) {
          window.location.assign(job.destination);
          return;
        }
        if (!job.status_url || job.conversation_id !== thread.dataset.thread) throw new Error("Conversation changed.");
        if (submission?.has("question")) {
          textarea.value = "";
          const savedContext = questionForm.querySelector('[name="use_saved_context"]');
          if (savedContext) savedContext.checked = false;
          resize();
          document.querySelector(".one-box-route")?.remove();
        }
        saved.hidden = false;
        receipt.hidden = !job.context_url;
        if (job.context_url) receipt.href = job.context_url;
        status.dataset.answerStatusUrl = job.status_url;
        notice(job.stage_label, job.queue_position ? `${job.queue_position} in queue` : job.message);
        if (job.state === "succeeded") {
          submission = null;
          await complete(job, current);
          return;
        }
        buttons.forEach((button) => {
          const cancel = button.hasAttribute("data-answer-cancel");
          button.hidden = !(cancel ? job.can_cancel : job.can_retry);
          button.dataset.actionUrl = cancel ? job.cancel_url : job.retry_url;
        });
        if (job.state === "queued" || job.state === "running") poll(1000);
        else {
          newAnswerRequestKey();
          busy(false);
        }
      } catch (error) {
        if (current !== request) return;
        if (submission?.has("question")) {
          busy(false);
          notice("Request not confirmed", error.message);
        } else if (status.dataset.answerStatusUrl) {
          notice("Reconnecting to saved request", "The conversation will update automatically.");
          poll(4000);
        }
      }
    };
    questionForm.addEventListener("submit", (event) => {
      if (event.submitter?.value === "research" && !pending) return;
      event.preventDefault();
      if (pending || !textarea.value.trim()) return;
      const submission = new FormData(questionForm);
      submission.set("review_task", "answer");
      notebookContext.open = false;
      update(questionForm.action, submission);
    });
    buttons.forEach((button) => button.addEventListener("click", () => {
      if (button.dataset.actionUrl) update(button.dataset.actionUrl, new FormData());
    }));
    window.addEventListener("pagehide", () => { request += 1; window.clearTimeout(pollTimer); });
    window.addEventListener("pageshow", (event) => {
      if (event.persisted && status.dataset.answerStatusUrl) update(status.dataset.answerStatusUrl);
      else if (event.persisted && questionForm.dataset.reviewWorkActive !== "true") busy(false);
    });
    if (status.dataset.answerStatusUrl) update(status.dataset.answerStatusUrl);
  }

})();
