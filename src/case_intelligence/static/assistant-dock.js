/* Compact matter navigation, persisted appearance, and the cross-workspace assistant. */
(() => {
  const body = document.body;
  const onWorkbenchEvent = (name, handler) => {
    window.addEventListener(`exculpata:${name}`, handler);
    window.addEventListener(`recordbench:${name}`, handler);
  };
  const previousStorageKey = (key) => key.replace(/^exculpata:/, "recordbench:");
  const readBrowserValue = (storage, key) => {
    let current = null;
    try { current = storage.getItem(key); } catch (_error) { return null; }
    if (current !== null) return current;
    const previousKey = previousStorageKey(key);
    if (previousKey === key) return null;
    let previous = null;
    try { previous = storage.getItem(previousKey); } catch (_error) { return null; }
    if (previous === null) return null;
    try {
      storage.setItem(key, previous);
      storage.removeItem(previousKey);
    } catch (_error) { /* The previous value still applies for this page. */ }
    return previous;
  };
  const writeBrowserValue = (storage, key, value) => {
    storage.setItem(key, value);
    const previousKey = previousStorageKey(key);
    if (previousKey !== key) storage.removeItem(previousKey);
  };
  const csrfToken = body.dataset.csrfToken || "";

  const matterFilter = document.querySelector("[data-matter-filter]");
  const matterItems = Array.from(document.querySelectorAll("[data-matter-item]"));
  const matterFilterEmpty = document.querySelector("[data-matter-filter-empty]");
  matterFilter?.addEventListener("input", () => {
    const query = matterFilter.value.trim().toLocaleLowerCase();
    let visible = 0;
    matterItems.forEach((item) => {
      const matches = !query || (item.dataset.searchText || "").toLocaleLowerCase().includes(query);
      item.hidden = !matches;
      if (matches) visible += 1;
    });
    if (matterFilterEmpty) matterFilterEmpty.hidden = visible !== 0;
  });

  document.querySelectorAll("[data-accent-picker]").forEach((accentPicker) => {
    accentPicker.addEventListener("change", () => {
      accentPicker.closest("[data-accent-form]")?.requestSubmit();
    });
  });
  document.querySelectorAll("[data-theme-picker]").forEach((themePicker) => {
    themePicker.addEventListener("change", () => {
      themePicker.closest("[data-theme-form]")?.requestSubmit();
    });
  });

  const assistantPreferenceKey = "exculpata:assistant:display:v2";
  const compactAssistant = window.matchMedia("(max-width: 900px)");
  const assistantDisplayKey = () => compactAssistant.matches
    ? `${assistantPreferenceKey}:compact` : assistantPreferenceKey;
  let assistantDock = document.querySelector("[data-assistant-dock]");
  let assistantPollTimer = 0;
  let assistantDraft = false;
  let assistantDraftBuffer = null;
  let assistantEpoch = 0;
  // Draft saves and dock refreshes are coordinated: no save starts while a refresh is in
  // flight, and a refresh waits for pending saves, then keeps their results visible.
  let assistantRefreshesInFlight = 0;
  let assistantSavesSettled = [];
  // Open, unsaved question drafts keyed by their form's action, carried into a refreshed dock.
  let assistantCarriedDrafts = new Map();
  const assistantQuestionWritesPending = () => Number(assistantDock?.dataset.questionSavesPending || 0)
    + Number(assistantDock?.dataset.questionDraftsPending || 0);
  const settleAssistantQuestionWrites = () => {
    if (!assistantQuestionWritesPending()) assistantSavesSettled.splice(0).forEach((resolve) => resolve());
  };
  // Changing or starting a conversation would replace the dock and hide a pending draft or
  // save, so the picker and New chat are held until every pending draft and save is known.
  const holdAssistantNavigation = (dock) => {
    const picker = dock.querySelector("[data-assistant-conversation-picker]");
    const holds = Number(dock.dataset.questionNavigationHolds || 0);
    if (!holds) dock.dataset.questionPickerWasDisabled = String(Boolean(picker?.disabled));
    dock.dataset.questionNavigationHolds = String(holds + 1);
    if (picker) picker.disabled = true;
    dock.querySelector("[data-assistant-new-chat]")?.setAttribute("aria-disabled", "true");
  };
  const releaseAssistantNavigation = (dock) => {
    const remaining = Number(dock.dataset.questionNavigationHolds || 1) - 1;
    if (remaining > 0) {
      dock.dataset.questionNavigationHolds = String(remaining);
      return;
    }
    const picker = dock.querySelector("[data-assistant-conversation-picker]");
    const pickerWasDisabled = dock.dataset.questionPickerWasDisabled === "true";
    delete dock.dataset.questionNavigationHolds;
    delete dock.dataset.questionPickerWasDisabled;
    if (picker && !pickerWasDisabled) picker.disabled = false;
    dock.querySelector("[data-assistant-new-chat]")?.removeAttribute("aria-disabled");
  };
  let assistantHistorySwitch = null;
  let reviewQuestionScope = null;
  // Set by the source reader: limits the next question to the open source.
  let selectReviewSource = null;

  const releaseAssistantHistorySwitch = (operation = assistantHistorySwitch) => {
    if (!operation || assistantHistorySwitch !== operation) return;
    assistantHistorySwitch = null;
    if (operation.dock !== assistantDock || !operation.picker.isConnected) return;
    operation.picker.disabled = false;
    operation.picker.value = assistantDraft ? "__draft__" : assistantDock.dataset.conversationId || "";
  };

  const assistantConversationPreferenceKey = () => {
    const matterId = assistantDock?.dataset.matterId || "";
    return matterId ? `exculpata:assistant:conversation:${matterId}` : "";
  };

  const readAssistantPreference = () => {
    try {
      const saved = readBrowserValue(window.localStorage, assistantDisplayKey());
      if (saved === "collapsed") return true;
      if (saved === "open") return false;
      return body.dataset.assistantDefault === "collapsed"
        || window.matchMedia("(max-width: 900px)").matches;
    } catch (_error) {
      return body.dataset.assistantDefault === "collapsed"
        || window.matchMedia("(max-width: 900px)").matches;
    }
  };

  const saveAssistantPreference = (collapsed) => {
    try {
      writeBrowserValue(window.localStorage, assistantDisplayKey(), collapsed ? "collapsed" : "open");
    } catch (_error) {
      // The assistant remains usable when browser preference storage is unavailable.
    }
  };

  const readAssistantConversationPreference = () => {
    try {
      const key = assistantConversationPreferenceKey();
      return key ? readBrowserValue(window.localStorage, key) || "" : "";
    } catch (_error) {
      return "";
    }
  };

  const saveAssistantConversationPreference = (conversationId) => {
    try {
      const key = assistantConversationPreferenceKey();
      if (key && conversationId) writeBrowserValue(window.localStorage, key, conversationId);
    } catch (_error) {
      // The selected chat still works for this page without local storage.
    }
  };

  const assistantFragmentUrl = (conversationId) => {
    const current = assistantDock?.dataset.fragmentUrl;
    if (!current) return "";
    const url = new URL(current, window.location.origin);
    url.searchParams.set("conversation", conversationId);
    return `${url.pathname}${url.search}`;
  };

  const setAssistantCollapsed = (collapsed, { focus = false, persist = true, preserveFocus = false } = {}) => {
    const pageX = window.scrollX;
    const pageY = window.scrollY;
    const previousFocus = document.activeElement;
    body.classList.toggle("assistant-collapsed", collapsed);
    if (persist) saveAssistantPreference(collapsed);
    window.scrollTo(pageX, pageY);
    if (focus) {
      window.requestAnimationFrame(() => {
        window.scrollTo(pageX, pageY);
        if (document.activeElement && document.activeElement !== previousFocus
            && document.activeElement !== document.body) return;
        const previousVisible = preserveFocus && previousFocus?.isConnected
          && !previousFocus.disabled && previousFocus.getClientRects().length
          && getComputedStyle(previousFocus).visibility !== "hidden";
        const target = previousVisible ? previousFocus : collapsed
          ? assistantDock?.querySelector("[data-assistant-expand]")
          : assistantDock?.querySelector("textarea:not(:disabled)")
            || assistantDock?.querySelector("[data-assistant-collapse]");
        target?.focus({ preventScroll: true });
      });
    }
  };

  const assistantJson = async (response) => {
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.message || payload.detail || "The request could not be completed.");
    }
    return payload;
  };

  const assistantStatusReader = createAssistantStatusReader(assistantDock?.dataset.statusRoot);
  const closeAssistantStream = assistantStatusReader.close;
  const supersedeAssistantRead = () => {
    assistantEpoch += 1;
    closeAssistantStream();
    window.clearTimeout(assistantPollTimer);
    releaseAssistantHistorySwitch();
  };

  const assistantStatusMessage = (job) => {
    if (job.queue_position) return `${job.stage_label || "Request saved"} · ${job.queue_position} in queue`;
    if (["failed", "cancelled"].includes(job.state)) return job.message || (job.state === "cancelled" ? "Request cancelled" : "Request needs attention");
    const label = job.stage_label || "Working from the matter sources";
    const msg = (job.message || "").trim();
    const started = Date.parse(job.started_at || "");
    const elapsed = Number.isFinite(started) ? Math.max(0, Math.floor((Date.now() - started) / 1000)) : 0;
    const suffix = elapsed >= 2 ? " (__ELAPSED__s)".replace("__ELAPSED__", String(elapsed)) : "";
    if (msg && msg !== label && !msg.startsWith("Adding this question")) {
      return "__LABEL__: __MSG____SUFFIX__"
        .replace("__LABEL__", () => label)
        .replace("__MSG__", () => msg)
        .replace("__SUFFIX__", () => suffix);
    }
    return "__LABEL____SUFFIX__"
      .replace("__LABEL__", () => label)
      .replace("__SUFFIX__", () => suffix);
  };

  const newAssistantRequestKey = () =>
    refreshRequestKey(assistantDock?.querySelector("[data-assistant-request-key]"));

  const appendAssistantUserMessage = (question) => {
    const thread = assistantDock?.querySelector("[data-assistant-thread]");
    if (!thread) return;
    if (thread.dataset.hasMessages !== "true") thread.replaceChildren();
    const article = document.createElement("article");
    article.className = "assistant-message assistant-user-message";
    const avatar = document.createElement("span");
    avatar.className = "assistant-message-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = "You";
    const content = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = "You";
    const bodyCopy = document.createElement("p");
    bodyCopy.textContent = question;
    content.append(label, bodyCopy);
    article.append(avatar, content);
    thread.append(article);
    thread.dataset.hasMessages = "true";
    thread.scrollTop = thread.scrollHeight;
  };

  const ensureAssistantDraftOption = () => {
    if (!assistantDraftBuffer || !assistantDock) return;
    const picker = assistantDock.querySelector("[data-assistant-conversation-picker]");
    if (!picker || picker.querySelector('[value="__draft__"]')) return;
    const option = document.createElement("option");
    option.value = "__draft__";
    option.textContent = "Draft · Unsaved";
    option.dataset.assistantDraftOption = "true";
    picker.prepend(option);
  };

  const beginAssistantDraft = () => {
    if (!assistantDock) return;
    supersedeAssistantRead();
    if (assistantDraft && assistantDock.querySelector("[data-assistant-question-form]")?.getAttribute("aria-busy") !== "true") {
      const picker = assistantDock.querySelector("[data-assistant-conversation-picker]");
      if (picker) { picker.value = "__draft__"; picker.disabled = false; }
      assistantDraftBuffer = null;
      assistantDock.querySelector("textarea")?.focus({ preventScroll: true });
      return;
    }
    const buffered = assistantDraftBuffer;
    assistantDraftBuffer = null;
    window.clearTimeout(assistantPollTimer);
    assistantDraft = true;
    assistantDock.classList.add("is-draft");
    assistantDock.dataset.conversationId = "";
    const picker = assistantDock.querySelector("[data-assistant-conversation-picker]");
    picker?.querySelector("[data-assistant-draft-option]")?.remove();
    if (picker) {
      const option = document.createElement("option");
      option.value = "__draft__";
      option.textContent = "Draft · Unsaved";
      option.dataset.assistantDraftOption = "true";
      picker.prepend(option);
      picker.value = "__draft__";
      picker.disabled = false;
    }
    const thread = assistantDock.querySelector("[data-assistant-thread]");
    if (thread) {
      const existingMark = assistantDock.querySelector(".assistant-brand-mark");
      const mark = existingMark
        ? existingMark.outerHTML
        : '<span class="assistant-brand-mark" aria-hidden="true">EX</span>';
      thread.innerHTML = `<div class="assistant-empty assistant-draft-empty">${mark}<h2>New chat</h2><p>This draft is saved with the matter when you send its first question.</p></div>`;
      thread.dataset.hasMessages = "false";
      const suggestions = assistantDock.querySelector("[data-assistant-suggestions-template]");
      const empty = thread.querySelector(".assistant-draft-empty");
      if (suggestions && empty) {
        empty.append(suggestions.content.cloneNode(true));
        bindAssistantSuggestions(empty);
      }
    }
    const status = assistantDock.querySelector("[data-assistant-status]");
    if (status) {
      status.hidden = true;
      status.dataset.statusUrl = "";
      status.dataset.state = "";
      status.classList.remove("is-terminal", "is-failed");
    }
    const recovery = assistantDock.querySelector("[data-assistant-recovery]");
    if (recovery) recovery.hidden = true;
    const form = assistantDock.querySelector("[data-assistant-question-form]");
    const conversation = form?.querySelector('input[name="conversation"]');
    const textarea = form?.querySelector("textarea");
    const submit = form?.querySelector('button[type="submit"]');
    if (conversation) conversation.value = "";
    if (textarea) {
      textarea.value = buffered?.question || "";
      textarea.disabled = form?.dataset.sourcesReady !== "true";
      resizeAssistantTextarea(textarea);
    }
    if (submit) submit.disabled = form?.dataset.sourcesReady !== "true";
    form?.removeAttribute("aria-busy");
    const scope = form?.querySelector('select[name="source_set"]');
    if (scope) {
      scope.value = buffered?.sourceSet || "";
      if (scope.selectedIndex < 0) scope.selectedIndex = 0;
      reviewQuestionScope = { id: scope.value, name: scope.selectedOptions[0]?.textContent || "" };
    }
    const requestKey = form?.querySelector("[data-assistant-request-key]");
    if (requestKey && buffered?.requestKey) requestKey.value = buffered.requestKey;
    else newAssistantRequestKey();
    textarea?.focus({ preventScroll: true });
  };

  const saveAcceptedAssistantDraft = (job) => {
    if (!assistantDock || !job?.conversation_id) return;
    assistantDraft = false;
    assistantDraftBuffer = null;
    assistantDock.classList.remove("is-draft");
    assistantDock.dataset.conversationId = job.conversation_id;
    if (job.fragment_url) {
      // Keep the page the dock is shown on, which the job's own URL does not carry.
      const next = new URL(job.fragment_url, window.location.origin);
      const page = new URL(assistantDock.dataset.fragmentUrl || job.fragment_url, window.location.origin).searchParams.get("assistant_from");
      if (page && !next.searchParams.has("assistant_from")) next.searchParams.set("assistant_from", page);
      assistantDock.dataset.fragmentUrl = `${next.pathname}${next.search}`;
    }
    const form = assistantDock.querySelector("[data-assistant-question-form]");
    const conversation = form?.querySelector('input[name="conversation"]');
    if (conversation) conversation.value = job.conversation_id;
    const picker = assistantDock.querySelector("[data-assistant-conversation-picker]");
    const draftOption = picker?.querySelector("[data-assistant-draft-option]");
    if (draftOption) {
      draftOption.value = job.conversation_id;
      draftOption.textContent = `${job.conversation_title || "New chat"} · 1 message`;
      draftOption.removeAttribute("data-assistant-draft-option");
      draftOption.selected = true;
    }
    saveAssistantConversationPreference(job.conversation_id);
  };

  const renderAssistantJob = (job) => {
    if (!assistantDock || !job) return;
    const status = assistantDock.querySelector("[data-assistant-status]");
    const copy = assistantDock.querySelector("[data-assistant-status-copy]");
    const form = assistantDock.querySelector("[data-assistant-question-form]");
    const textarea = form?.querySelector("textarea");
    const submit = form?.querySelector('button[type="submit"]');
    const working = ["queued", "running"].includes(job.state);
    if (status) {
      status.hidden = false;
      status.dataset.statusUrl = job.status_url || "";
      status.dataset.state = job.state || "";
      status.classList.toggle("is-terminal", !working);
      status.classList.toggle("is-failed", job.state === "failed");
      let cancel = status.querySelector("[data-assistant-cancel]");
      if (working && job.can_cancel && assistantStatusReader.canCancel(job.status_url, job.cancel_url)) {
        if (!cancel) { cancel = document.createElement("button"); cancel.type = "button"; cancel.dataset.assistantCancel = ""; cancel.textContent = "Cancel"; status.append(cancel); }
        cancel.dataset.actionUrl = job.cancel_url;
        cancel.disabled = false;
      } else cancel?.remove();
    }
    if (copy) copy.textContent = assistantStatusMessage(job);
    if (textarea) textarea.disabled = working || form.dataset.sourcesReady !== "true";
    if (submit) submit.disabled = working || form.dataset.sourcesReady !== "true";
    form?.toggleAttribute("aria-busy", working);
  };

  const ownsAssistantOperation = (operation) => operation.epoch === assistantEpoch
    && operation.dock === assistantDock;

  const assistantHistoryFailure = "The request finished, but its history could not refresh. Your draft is kept. Open Full conversation to inspect the saved result.";

  const recoverAssistantRead = (message) => {
    const status = assistantDock?.querySelector("[data-assistant-status]");
    const copy = status?.querySelector("[data-assistant-status-copy]");
    if (status) status.hidden = false;
    if (copy) copy.textContent = message;
    window.clearTimeout(assistantPollTimer);
    // Resume reads only. An uncertain cancellation must never retry its POST,
    // and terminal jobs must not be resurrected by a recovery timer.
    if (status?.dataset.statusUrl && ["queued", "running"].includes(status.dataset.state)) {
      assistantPollTimer = window.setTimeout(pollAssistant, 1000);
    }
  };

  const replaceAssistantDock = async (requestedFragmentUrl, operation) => {
    closeAssistantStream();
    window.clearTimeout(assistantPollTimer);
    if (!requestedFragmentUrl) releaseAssistantHistorySwitch();
    const fragmentUrl = requestedFragmentUrl || assistantDock?.dataset.fragmentUrl;
    // Transfer ownership synchronously to the refresh, including its failure
    // path. Callers never predict which epoch this function will allocate.
    operation.epoch = ++assistantEpoch;
    operation.dock = assistantDock;
    if (!fragmentUrl) throw new Error("Assistant history is unavailable. Open Full conversation.");
    const originatingDock = operation.dock;
    const originatingComposer = originatingDock.querySelector("[data-assistant-question-form]");
    const response = await fetch(fragmentUrl, {
      headers: { Accept: "text/html" },
      cache: "no-store",
    });
    if (!response.ok) throw new Error("Assistant status is temporarily unavailable.");
    const holder = document.createElement("div");
    holder.innerHTML = await response.text();
    if (!ownsAssistantOperation(operation)) return;
    const replacement = holder.querySelector("[data-assistant-dock]");
    if (!replacement || !assistantDock) throw new Error("Assistant response was incomplete.");
    // Replacing the dock would hide a pending draft or draft save's result, so wait for every one.
    while (assistantQuestionWritesPending() > 0) {
      await new Promise((resolve) => assistantSavesSettled.push(resolve));
      if (!ownsAssistantOperation(operation)) return;
    }
    // Open, unsaved drafts stay open for review in the refreshed dock.
    assistantCarriedDrafts = new Map(Array.from(assistantDock.querySelectorAll("[data-assistant-draft-questions]"))
      .map((form) => [form.getAttribute("action"), form.nextElementSibling])
      .filter(([, card]) => card && !card.hidden && card.questionDraft)
      .map(([action, card]) => [action, card.questionDraft]));
    let savedNotices = [];
    try {
      savedNotices = JSON.parse(assistantDock.dataset.questionSaveNotices || "[]");
    } catch (_error) {
      savedNotices = [];
    }
    // A terminal job enables writing before its refreshed history arrives.
    // Preserve the current composer state, including choices made before the
    // fetch, only within the same conversation and epoch (scope changes and
    // New chat invalidate the refresh above).
    const sameConversation = replacement.dataset.conversationId === originatingDock.dataset.conversationId;
    // The dock shows only recent messages; an answer with an open draft that a refresh of
    // the same conversation would leave out is kept at the top of the new thread so the
    // draft is not lost. Switching conversations leaves the other conversation's drafts.
    if (!sameConversation) assistantCarriedDrafts = new Map();
    const replacementThread = replacement.querySelector("[data-assistant-thread]");
    const replacementActions = new Set(Array.from(replacement.querySelectorAll("[data-assistant-draft-questions]"))
      .map((form) => form.getAttribute("action")));
    Array.from(assistantDock.querySelectorAll("[data-assistant-draft-questions]"))
      .filter((form) => assistantCarriedDrafts.has(form.getAttribute("action"))
        && !replacementActions.has(form.getAttribute("action")))
      .reverse()
      .forEach((form) => {
        const message = form.closest(".assistant-message");
        if (!message || !replacementThread) return;
        const kept = message.cloneNode(true);
        // The copy starts clean; binding the new dock restores its open draft.
        kept.querySelectorAll("[data-question-draft-card], [data-suggest-preview-card]").forEach((card) => {
          card.replaceChildren();
          card.hidden = true;
        });
        kept.querySelectorAll("[data-question-draft-status], [data-save-passage-status], [data-suggest-passage-status]")
          .forEach((status) => status.replaceChildren());
        kept.querySelectorAll("[aria-busy], [aria-disabled]").forEach((node) => {
          node.removeAttribute("aria-busy");
          node.removeAttribute("aria-disabled");
        });
        replacementThread.prepend(kept);
        replacementThread.dataset.hasMessages = "true";
      });
    const currentTextarea = originatingComposer?.querySelector("textarea");
    const replacementComposer = replacement.querySelector("[data-assistant-question-form]");
    const replacementTextarea = replacementComposer?.querySelector("textarea");
    const retainFocus = sameConversation && document.activeElement === currentTextarea;
    const selection = retainFocus ? [currentTextarea.selectionStart, currentTextarea.selectionEnd] : null;
    if (sameConversation && currentTextarea && replacementTextarea) {
      replacementTextarea.value = currentTextarea.value;
      const currentContext = originatingComposer.querySelector('[name="use_saved_context"]');
      const replacementContext = replacementComposer.querySelector('[name="use_saved_context"]');
      if (currentContext && replacementContext) {
        replacementContext.checked = currentContext.checked;
        const revision = originatingComposer.querySelector('[name="expected_selection_revision"]');
        const replacementRevision = replacementComposer.querySelector('[name="expected_selection_revision"]');
        if (revision && replacementRevision) replacementRevision.value = revision.value;
      }
    }
    assistantDock.replaceWith(replacement);
    assistantDock = replacement;
    assistantDraft = false;
    saveAssistantConversationPreference(assistantDock.dataset.conversationId || "");
    ensureAssistantDraftOption();
    bindAssistant();
    // A draft save that finished while this refresh waited keeps its result and link.
    savedNotices.forEach((notice) => {
      const draftForm = Array.from(assistantDock.querySelectorAll("[data-assistant-draft-questions]"))
        .find((candidate) => candidate.getAttribute("action") === notice.action);
      const feedback = draftForm?.querySelector("[data-question-draft-status]");
      if (!feedback) return;
      draftForm.closest("details").open = true;
      const link = document.createElement("a");
      link.href = notice.url;
      link.textContent = "Open case notes";
      feedback.replaceChildren(document.createTextNode(`${notice.message} `), link);
    });
    if (retainFocus && replacementTextarea && !replacementTextarea.disabled) {
      replacementTextarea.focus({ preventScroll: true });
      replacementTextarea.setSelectionRange(...selection);
    }
    const thread = assistantDock.querySelector("[data-assistant-thread]");
    if (thread?.dataset.hasMessages === "true") thread.scrollTop = thread.scrollHeight;
  };

  const refreshAssistant = async (requestedFragmentUrl, operation) => {
    assistantRefreshesInFlight += 1;
    try {
      return await replaceAssistantDock(requestedFragmentUrl, operation);
    } finally {
      assistantRefreshesInFlight -= 1;
    }
  };

  const pollAssistant = async (accepted = null) => {
    window.clearTimeout(assistantPollTimer);
    const status = assistantDock?.querySelector("[data-assistant-status]");
    if (!status || (!accepted && !["queued", "running"].includes(status.dataset.state))) return;
    const statusUrl = accepted ? accepted.status_url : status.dataset.statusUrl;
    const operation = { epoch: assistantEpoch, dock: assistantDock };
    const owns = () => ownsAssistantOperation(operation);
    const message = (text) => {
      const copy = assistantDock?.querySelector("[data-assistant-status-copy]");
      if (copy) copy.textContent = text;
    };
    if (!assistantStatusReader.valid(statusUrl)) {
      closeAssistantStream();
      message("The saved request could not be identified. Open Full conversation to check its status.");
      return;
    }
    const later = (delay) => {
      window.clearTimeout(assistantPollTimer);
      assistantPollTimer = window.setTimeout(pollAssistant, delay);
    };
    const receive = async (job) => {
      if (!owns()) return;
      if (job?.status_url !== statusUrl || !["queued", "running", "succeeded", "failed", "cancelled"].includes(job.state)) {
        throw new Error("Unexpected answer status.");
      }
      renderAssistantJob(job);
      if (["queued", "running"].includes(job.state)) return;
      closeAssistantStream();
      try {
        await refreshAssistant("", operation);
      } catch {
        if (owns()) message(assistantHistoryFailure);
      }
    };
    // Always consume an accepted POST first, including terminal retries.
    // Establish the event stream only on a subsequent, active read.
    if (!accepted && assistantStatusReader.watch(statusUrl, owns, receive, () => later(600))) return;
    try {
      await receive(accepted || await assistantJson(await fetch(statusUrl, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      })));
      if (owns() && ["queued", "running"].includes(status.dataset.state)) later(1000);
    } catch {
      if (!owns()) return;
      message("Reconnecting to the saved request…");
      if (["queued", "running"].includes(status.dataset.state)) later(3500);
    }
  };

  // Suggestions only fill the question box; a source suggestion first limits
  // the next question to the open source.
  const bindAssistantSuggestions = (root) => {
    root.querySelectorAll("[data-assistant-suggestion]").forEach((button) => {
      button.addEventListener("click", async () => {
        const textarea = assistantDock?.querySelector("[data-assistant-question-form] textarea");
        if (!textarea || textarea.disabled) return;
        if (button.dataset.assistantSuggestionScope === "source") {
          const group = button.closest(".assistant-suggestions");
          const status = group?.querySelector("[data-assistant-suggestion-status]");
          const sourceForm = document.querySelector("[data-review-ask-source]");
          // Nothing can be sent, typed or chosen until the scope is settled, so a
          // question cannot go out with the previous scope or be overwritten.
          // The flag also keeps readiness updates and submission from reopening it.
          const composer = textarea.form;
          const submit = composer?.querySelector('button[type="submit"]');
          const choices = [...(group?.querySelectorAll("[data-assistant-suggestion]") || [])];
          const heldChoices = choices.filter((control) => !control.disabled);
          if (composer) composer.dataset.scopePending = "true";
          [textarea, submit, ...heldChoices].forEach((control) => { if (control) control.disabled = true; });
          group?.setAttribute("aria-busy", "true");
          if (status) status.textContent = "Limiting your next question to this source…";
          let selected = false;
          try {
            selected = Boolean(sourceForm && selectReviewSource && await selectReviewSource(sourceForm));
          } finally {
            if (composer) delete composer.dataset.scopePending;
            heldChoices.forEach((control) => { control.disabled = false; });
            group?.removeAttribute("aria-busy");
            // Restore the composer from current readiness and any answer in progress.
            const state = assistantDock?.querySelector("[data-assistant-status]")?.dataset.state || "";
            const blocked = composer?.dataset.sourcesReady !== "true" || composer?.getAttribute("aria-busy") === "true"
              || ["queued", "running"].includes(state);
            textarea.disabled = blocked;
            if (submit) submit.disabled = blocked;
          }
          if (status) status.textContent = selected ? "Your next question is limited to this source."
            : "This source could not be selected, so nothing was filled in. Try again or choose Ask using this source.";
          if (!selected || !textarea.isConnected) return;
        }
        textarea.value = button.dataset.assistantSuggestion || "";
        resizeAssistantTextarea(textarea);
        textarea.focus({ preventScroll: true });
      });
    });
  };

  const resizeAssistantTextarea = (textarea) => {
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 102)}px`;
  };

  const resumeAssistantAfterScopeChange = () => {
    const status = assistantDock?.querySelector("[data-assistant-status]");
    if (status?.dataset.statusUrl && ["queued", "running"].includes(status.dataset.state)) {
      pollAssistant();
      return;
    }
    const composer = assistantDock?.querySelector("[data-assistant-question-form]");
    if (composer?.getAttribute("aria-busy") === "true") {
      composer.removeAttribute("aria-busy");
      composer.querySelectorAll("textarea, button[type=submit]").forEach((control) => { control.disabled = composer.dataset.sourcesReady !== "true"; });
      newAssistantRequestKey();
      const copy = status?.querySelector("[data-assistant-status-copy]");
      if (copy) copy.textContent = "Scope changed. Any earlier submitted question remains in its original conversation.";
    }
  };

  const applyReviewQuestionScope = () => {
    if (!reviewQuestionScope || !assistantDock) return;
    const select = assistantDock.querySelector('select[name="source_set"]');
    if (!select) return;
    if (!Array.from(select.options).some((option) => option.value === reviewQuestionScope.id)) {
      select.add(new Option(reviewQuestionScope.name, reviewQuestionScope.id));
    }
    select.value = reviewQuestionScope.id;
  };

  function bindAssistant() {
    if (!assistantDock || assistantDock.dataset.bound === "true") return;
    assistantDock.dataset.bound = "true";
    applyReviewQuestionScope();
    assistantDock.querySelector('select[name="source_set"]')?.addEventListener("change", (event) => {
      supersedeAssistantRead();
      reviewQuestionScope = { id: event.target.value, name: event.target.selectedOptions[0]?.textContent || "" };
      resumeAssistantAfterScopeChange();
    });
    assistantDock.querySelector("[data-assistant-collapse]")?.addEventListener("click", () => {
      setAssistantCollapsed(true, { focus: true });
    });
    assistantDock.querySelector("[data-assistant-expand]")?.addEventListener("click", () => {
      setAssistantCollapsed(false, { focus: true });
    });

    bindAssistantActions({
      currentDock: () => assistantDock,
      refreshing: () => assistantRefreshesInFlight > 0,
      assistantJson, holdAssistantNavigation, releaseAssistantNavigation,
      settleAssistantQuestionWrites, assistantCarriedDrafts, body, csrfToken,
    });

    const conversationPicker = assistantDock.querySelector("[data-assistant-conversation-picker]");
    conversationPicker?.addEventListener("change", async () => {
      if (assistantQuestionWritesPending() > 0) return;
      const conversationId = conversationPicker.value;
      if (conversationId === "__draft__") {
        beginAssistantDraft();
        return;
      }
      if (!conversationId || conversationId === assistantDock?.dataset.conversationId) return;
      if (assistantDraft) {
        const form = assistantDock.querySelector("[data-assistant-question-form]");
        const question = form?.querySelector("textarea")?.value || "";
        if (question.trim()) {
          assistantDraftBuffer = {
            question,
            requestKey: form?.querySelector("[data-assistant-request-key]")?.value || "",
            sourceSet: form?.querySelector('select[name="source_set"]')?.value || "",
          };
        }
      }
      releaseAssistantHistorySwitch();
      const historyOperation = { dock: assistantDock, picker: conversationPicker };
      assistantHistorySwitch = historyOperation;
      conversationPicker.disabled = true;
      try {
        await refreshAssistant(assistantFragmentUrl(conversationId), historyOperation);
      } catch (_error) {
        if (!ownsAssistantOperation(historyOperation)) return;
        recoverAssistantRead("That saved chat could not be opened. Try again. Any active request is still being checked.");
      } finally {
        releaseAssistantHistorySwitch(historyOperation);
      }
    });

    assistantDock.querySelector("[data-assistant-new-chat]")?.addEventListener("click", () => {
      // A pending draft or draft save keeps this dock until its result is shown.
      if (assistantQuestionWritesPending() > 0) return;
      beginAssistantDraft();
    });

    const form = assistantDock.querySelector("[data-assistant-question-form]");
    const textarea = form?.querySelector("textarea");
    textarea?.addEventListener("input", () => resizeAssistantTextarea(textarea));
    resizeAssistantTextarea(textarea);
    bindAssistantSuggestions(assistantDock);

    form?.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!textarea?.value.trim()) {
        textarea?.focus();
        return;
      }
      if (form.getAttribute("aria-busy") === "true" || form.dataset.scopePending === "true") return;
      // A new submission supersedes history work even when that work began
      // at the terminal transition of the previous question.
      supersedeAssistantRead();
      const epoch = assistantEpoch;
      const originatingDock = assistantDock;
      const submittedQuestion = textarea.value.trim();
      const submittedDraft = !form.querySelector('input[name="conversation"]')?.value;
      // Capture successful controls before the busy state disables the
      // textarea. Disabled controls are intentionally omitted by FormData.
      const submission = new FormData(form);
      const status = assistantDock.querySelector("[data-assistant-status]");
      const copy = assistantDock.querySelector("[data-assistant-status-copy]");
      const submit = form.querySelector('button[type="submit"]');
      const recovery = assistantDock.querySelector("[data-assistant-recovery]");
      if (recovery) recovery.hidden = true;
      status.hidden = false;
      status.classList.remove("is-terminal", "is-failed");
      if (copy) copy.textContent = "Saving your question…";
      textarea.disabled = true;
      if (submit) submit.disabled = true;
      form.setAttribute("aria-busy", "true");
      try {
        const response = await fetch(form.action, {
          method: "POST",
          body: submission,
          headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
        });
        const job = await assistantJson(response);
        if (epoch !== assistantEpoch || originatingDock !== assistantDock) return;
        if (submittedDraft) saveAcceptedAssistantDraft(job);
        // The accepted request keeps its captured key. The next intentional
        // question needs a new key even before terminal history refreshes.
        newAssistantRequestKey();
        textarea.value = "";
        resizeAssistantTextarea(textarea);
        appendAssistantUserMessage(submittedQuestion);
        pollAssistant(job);
      } catch (error) {
        if (epoch !== assistantEpoch || originatingDock !== assistantDock) return;
        form.removeAttribute("aria-busy");
        textarea.disabled = form.dataset.sourcesReady !== "true";
        if (submit) submit.disabled = form.dataset.sourcesReady !== "true";
        if (submittedDraft || assistantDraft) {
          status.hidden = true;
          if (recovery) recovery.hidden = false;
        } else {
          status.classList.add("is-terminal", "is-failed");
          if (copy) copy.textContent = `${error.message} You can safely send the question again.`;
        }
      }
    });

    assistantDock.querySelector("[data-assistant-retry-submit]")?.addEventListener("click", () => {
      const currentForm = assistantDock?.querySelector("[data-assistant-question-form]");
      if (currentForm?.querySelector("textarea")?.value.trim()) currentForm.requestSubmit();
    });
    assistantDock.querySelector("[data-assistant-dismiss-error]")?.addEventListener("click", () => {
      const recovery = assistantDock?.querySelector("[data-assistant-recovery]");
      if (recovery) recovery.hidden = true;
      assistantDock?.querySelector("textarea")?.focus({ preventScroll: true });
    });

    assistantDock.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-assistant-cancel]");
      if (!button || button.disabled) return;
      const actionUrl = button.dataset.actionUrl;
      const statusUrl = assistantDock.querySelector("[data-assistant-status]")?.dataset.statusUrl;
      if (!assistantStatusReader.canCancel(statusUrl, actionUrl)) return;
      // A cancellation supersedes pending status reads as well as their timer.
      supersedeAssistantRead();
      const operation = { epoch: assistantEpoch, dock: assistantDock };
      button.disabled = true;
      let accepted = false;
      try {
        const response = await fetch(actionUrl, {
          method: "POST",
          headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
        });
        const job = await assistantJson(response);
        if (!ownsAssistantOperation(operation)) return;
        if (job.status_url !== statusUrl) throw new Error("Unexpected cancellation status.");
        accepted = true;
        renderAssistantJob(job);
        await refreshAssistant("", operation);
      } catch (_error) {
        if (!ownsAssistantOperation(operation)) return;
        if (button.isConnected) button.disabled = false;
        const active = ["queued", "running"].includes(assistantDock.querySelector("[data-assistant-status]")?.dataset.state);
        recoverAssistantRead(accepted
          ? active ? "Cancellation was requested, but history could not refresh. Checking the saved request…" : assistantHistoryFailure
          : "Cancellation could not be confirmed. Checking the saved request; open Full conversation to inspect its status.");
      }
    });

    const status = assistantDock.querySelector("[data-assistant-status]");
    if (["queued", "running"].includes(status?.dataset.state || "")) pollAssistant();
  }

  onWorkbenchEvent("readiness", (event) => {
    if (!assistantDock) return;
    const readiness = event.detail || {};
    const ready = readiness.can_query === true;
    assistantDock.dataset.matterReady = ready ? "true" : "false";
    const form = assistantDock.querySelector("[data-assistant-question-form]");
    if (form) form.dataset.sourcesReady = ready ? "true" : "false";
    const status = assistantDock.querySelector("[data-assistant-status]");
    const working = form?.getAttribute("aria-busy") === "true" || form?.dataset.scopePending === "true"
      || ["queued", "running"].includes(status?.dataset.state || "");
    const textarea = form?.querySelector("textarea");
    const submit = form?.querySelector('button[type="submit"]');
    if (textarea) textarea.disabled = !ready || working;
    if (submit) submit.disabled = !ready || working;
    const hint = assistantDock.querySelector("[data-assistant-readiness-hint]");
    if (hint) {
      hint.textContent = readiness.partial_query === true
        ? "Partial searchable text only. Inspect Search coverage & extraction limits above."
        : ready
          ? "Generated answers use selected passages; check claims against the original sources."
          : readiness.state === "preparing"
            ? "Questions will be available when active preparation finishes."
            : readiness.guidance || "No source is searchable yet.";
    }
    const collapsedCopy = assistantDock.querySelector("[data-assistant-readiness-copy]");
    if (collapsedCopy) {
      const excluded = Number(readiness.excluded_count || 0) > 0
        ? ` · ${readiness.excluded_count || 0} excluded`
        : "";
      collapsedCopy.textContent = `${readiness.searchable_count || 0} of ${readiness.total_count || 0} searchable${excluded}`;
    }
    const coverage = assistantDock.querySelector("[data-assistant-coverage]");
    if (coverage) {
      const copy = coverage.querySelector("[data-assistant-coverage-copy]");
      const action = coverage.querySelector("[data-assistant-coverage-action]");
      if (copy) copy.textContent = readiness.coverage_notice || "";
      if (action && readiness.sources_url) action.href = readiness.sources_url;
      coverage.hidden = readiness.partial_query !== true;
    }
    const allSources = form?.querySelector('select[name="source_set"] option[value=""]');
    if (allSources) allSources.textContent = `All searchable sources (${readiness.searchable_count || 0})`;
  });

  if (assistantDock) {
    setAssistantCollapsed(readAssistantPreference(), { persist: false });
    bindAssistant();
    compactAssistant.addEventListener("change", () => {
      setAssistantCollapsed(readAssistantPreference(), {
        persist: false,
        focus: assistantDock.contains(document.activeElement),
        preserveFocus: true,
      });
    });
    // A mobile workspace should not compete with two open surfaces. Choosing
    // a section or account action tucks the Assistant away without changing
    // its conversation, draft, work in progress, or desktop display preference.
    document.addEventListener("toggle", (event) => {
      if (compactAssistant.matches && event.target.open
          && event.target.matches(".matter-section-disclosure, .account-menu")) {
        setAssistantCollapsed(true);
      }
    }, true);
    const thread = assistantDock.querySelector("[data-assistant-thread]");
    if (thread?.dataset.hasMessages === "true") thread.scrollTop = thread.scrollHeight;
    const preferredConversation = readAssistantConversationPreference();
    const currentConversation = assistantDock.dataset.conversationId || "";
    const preferredOption = preferredConversation
      ? Array.from(assistantDock.querySelectorAll("[data-assistant-conversation-picker] option"))
          .some((option) => option.value === preferredConversation)
      : false;
    if (preferredConversation && preferredConversation !== currentConversation && preferredOption) {
      const preferenceOperation = {};
      refreshAssistant(assistantFragmentUrl(preferredConversation), preferenceOperation).catch(() => {
        if (!ownsAssistantOperation(preferenceOperation)) return;
        saveAssistantConversationPreference(currentConversation);
        recoverAssistantRead("Your preferred chat could not be opened. The current chat is kept and any active request is still being checked.");
      });
    } else {
      saveAssistantConversationPreference(currentConversation);
    }
  }

  window.addEventListener("pagehide", supersedeAssistantRead);
  window.addEventListener("pageshow", (event) => { if (event.persisted && assistantDock) pollAssistant(); });

  const reviewWorkspace = document.querySelector("[data-review-workspace]");
  if (reviewWorkspace) {
    const showNote = bindSourceReview(reviewWorkspace, {
      body, readBrowserValue, writeBrowserValue, csrfToken, assistantJson,
    });
    selectReviewSource = async (form) => {
      const button = form.querySelector("button");
      if (button.disabled) return false;
      button.disabled = true;
      let feedback = form.querySelector("[role=status]");
      if (!feedback) { feedback = document.createElement("span"); feedback.setAttribute("role", "status"); form.append(feedback); }
      feedback.textContent = "Selecting source…";
      const epoch = assistantEpoch;
      const originatingDock = assistantDock;
      try {
        const response = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json", "X-CSRF-Token": csrfToken } });
        const result = await assistantJson(response);
        if (!result.source_set_id || typeof result.name !== "string") throw new Error("The source selection could not be confirmed. Try again.");
        if (epoch !== assistantEpoch || originatingDock !== assistantDock) {
          feedback.textContent = "The conversation changed. Select this source again for the current question.";
          return false;
        }
        supersedeAssistantRead();
        reviewQuestionScope = { id: result.source_set_id, name: result.name };
        applyReviewQuestionScope();
        resumeAssistantAfterScopeChange();
        showNote(false, false);
        setAssistantCollapsed(false, { focus: true });
        feedback.textContent = "Source selected for your next question.";
        return true;
      } catch (error) { feedback.textContent = error.message; return false; }
      finally { button.disabled = false; }
    };
    reviewWorkspace.querySelector("[data-review-ask-source]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      selectReviewSource(event.currentTarget);
    });
  }

})();
