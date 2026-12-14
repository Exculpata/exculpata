// A reader belongs to one authenticated dock. A transport failure permits
// one fallback GET, never a replay of the submission or cancellation.
const createAssistantStatusReader = (root) => {
  let active = null;
  let failedUrl = "";
  const current = /^(\/matters\/[^/]+)(?:\/|$)/.exec(window.location.pathname);
  const scope = /^(\/matters\/[a-zA-Z0-9_-]+)\/[a-zA-Z0-9_-]+\/$/.exec(root);
  const valid = (path) => Boolean(current && scope && current[1] === scope[1]
    && typeof path === "string" && path.startsWith(root) && /^[a-zA-Z0-9_-]+$/.test(path.slice(root.length)));
  const canCancel = (path, action) => valid(path) && action === path.replace(/$/, "/cancel");
  const close = () => {
    const previous = active;
    active = null;
    previous?.close();
  };
  const watch = (path, owns, receive, fallback) => {
    close();
    if (!valid(path) || failedUrl === path || typeof window.EventSource !== "function") return false;
    let stream;
    try {
      const endpoint = new URL(path.replace(/$/, "/events"), window.location.origin);
      stream = new window.EventSource(endpoint.href);
      active = stream;
    } catch {
      failedUrl = path;
      return false;
    }
    const failed = () => {
      if (active !== stream) return;
      close();
      if (!owns()) return;
      failedUrl = path;
      fallback();
    };
    stream.addEventListener("status", async (event) => {
      if (active !== stream) return;
      if (!owns()) return close();
      try {
        await receive(JSON.parse(event.data));
      } catch {
        failed();
      }
    });
    stream.onerror = failed;
    return true;
  };
  return { valid, canCancel, close, watch };
};

// Each submission must consult the current dock after asynchronous replacement.
const bindAssistantActions = ({
  currentDock, refreshing, assistantJson, holdAssistantNavigation,
  releaseAssistantNavigation, settleAssistantQuestionWrites,
  assistantCarriedDrafts, body, csrfToken,
}) => {
    currentDock().querySelectorAll("[data-assistant-save-passage]").forEach((saveForm) => {
      saveForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (saveForm.getAttribute("aria-busy") === "true") return;
        const button = saveForm.querySelector('button[type="submit"]');
        const feedback = saveForm.querySelector("[data-save-passage-status]");
        const submission = new FormData(saveForm);
        saveForm.setAttribute("aria-busy", "true");
        button.setAttribute("aria-disabled", "true");
        feedback.textContent = "Saving passage…";
        try {
          const response = await fetch(saveForm.action, {
            method: "POST", body: submission,
            headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
          });
          const result = await assistantJson(response);
          if (!result.item_id) throw new Error("The save could not be confirmed.");
          // A late response belongs only to its original claim, never a newly
          // selected conversation or reader. Do not refresh either surface.
          if (saveForm.isConnected) feedback.textContent = result.message;
        } catch (error) {
          if (saveForm.isConnected) feedback.textContent = `${error.message} You can safely try saving again.`;
        } finally {
          saveForm.removeAttribute("aria-busy");
          button.removeAttribute("aria-disabled");
        }
      });
    });

    // Suggest from an answer passage: preview what would be added, then Add or Dismiss.
    // Nothing is written until Add; found names are only ever set as text.
    currentDock().querySelectorAll("[data-assistant-suggest-passage]").forEach((suggestForm) => {
      const button = suggestForm.querySelector('button[type="submit"]');
      const feedback = suggestForm.querySelector("[data-suggest-passage-status]");
      const inbox = suggestForm.querySelector("[data-suggest-inbox]");
      const timeline = suggestForm.querySelector("[data-suggest-timeline]");
      const card = suggestForm.nextElementSibling;
      const busy = async (form, controls, message, work) => {
        if (form.getAttribute("aria-busy") === "true") return;
        form.setAttribute("aria-busy", "true");
        controls.forEach((control) => control.setAttribute("aria-disabled", "true"));
        feedback.textContent = message;
        try {
          await work();
        } catch (error) {
          if (form.isConnected) feedback.textContent = `${error.message} You can safely try again.`;
        } finally {
          form.removeAttribute("aria-busy");
          controls.forEach((control) => control.removeAttribute("aria-disabled"));
        }
      };
      const closeCard = () => {
        card.replaceChildren();
        card.hidden = true;
      };
      const showPreview = (preview) => {
        card.replaceChildren();
        const heading = document.createElement("h3");
        heading.textContent = "Suggestions from this passage";
        heading.tabIndex = -1;
        const list = document.createElement("ul");
        preview.items.forEach((item) => {
          const row = document.createElement("li");
          const label = document.createElement("strong");
          label.textContent = item.label;
          row.append(label, ` · ${item.kind_label}${item.count > 1 ? ` · found ${item.count} times` : ""}`);
          list.append(row);
        });
        const sources = document.createElement("p");
        sources.className = "suggestion-preview-sources";
        sources.textContent = `From: ${preview.passages.join("; ")}`;
        const addForm = document.createElement("form");
        addForm.method = "post";
        addForm.action = preview.save_url;
        const basis = document.createElement("input");
        basis.type = "hidden";
        basis.name = "basis";
        basis.value = preview.basis;
        const add = document.createElement("button");
        add.type = "submit";
        add.className = "button-primary";
        add.textContent = `Add ${preview.count} to suggestions`;
        const dismiss = document.createElement("button");
        dismiss.type = "button";
        dismiss.textContent = "Dismiss";
        const actions = document.createElement("div");
        actions.className = "suggestion-preview-actions";
        actions.append(add, dismiss);
        addForm.append(basis, actions);
        card.append(heading, list, sources, addForm);
        card.hidden = false;
        heading.focus();
        dismiss.addEventListener("click", () => {
          // While Add is pending its outcome is unknown, so Dismiss cannot claim nothing was added.
          if (addForm.getAttribute("aria-busy") === "true") return;
          closeCard();
          feedback.textContent = "Dismissed; nothing was added.";
          button.focus();
        });
        addForm.addEventListener("submit", (event) => {
          event.preventDefault();
          busy(addForm, [add, dismiss, button], "Adding suggestions…", async () => {
            const body = new FormData(addForm);
            const response = await fetch(addForm.action, {
              method: "POST", body, headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
            });
            const result = await assistantJson(response);
            if (typeof result.added !== "number") throw new Error("The suggestions could not be confirmed.");
            if (!suggestForm.isConnected) return;
            closeCard();
            feedback.textContent = result.message;
            if (inbox) inbox.hidden = false;
            if (timeline) timeline.hidden = !result.timeline_url;
            button.focus();
          });
        });
      };
      suggestForm.addEventListener("submit", (event) => {
        event.preventDefault();
        // A new preview is not requested while an Add from the current card is pending.
        if (card.querySelector('form[aria-busy="true"]')) return;
        busy(suggestForm, [button], "Finding people, things and dates in the cited passages…", async () => {
          const response = await fetch(suggestForm.action, {
            method: "POST", body: new FormData(suggestForm),
            headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
          });
          const preview = await assistantJson(response);
          if (!Array.isArray(preview.items) || !Array.isArray(preview.passages)) throw new Error("The suggestions could not be confirmed.");
          if (!suggestForm.isConnected) return;
          feedback.textContent = preview.message;
          // With nothing new, what was found may already be waiting in the inbox.
          if (inbox) inbox.hidden = Boolean(preview.items.length);
          if (timeline) timeline.hidden = true;
          if (preview.items.length) showPreview(preview);
          else closeCard();
        });
      });
    });

    // Draft questions from an answer's passages: a proposal card that saves nothing
    // until the reviewer chooses Save. Drafted text is only ever set as text.
    currentDock().querySelectorAll("[data-assistant-draft-questions]").forEach((draftForm) => {
      const card = draftForm.nextElementSibling;
      const feedback = draftForm.querySelector("[data-question-draft-status]");
      const element = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text) node.textContent = text;
        if (className) node.className = className;
        return node;
      };
      const hidden = (name, value) => {
        const input = element("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        return input;
      };
      const showDraft = (draft, opener, { focus = true } = {}) => {
        card.replaceChildren();
        card.questionDraft = draft;
        const heading = element("h3", `${draft.label} · draft for review`);
        heading.tabIndex = -1;
        card.append(heading, element("p", "Nothing is saved yet. Check each question against its sources.", "question-draft-hint"));
        if (draft.notice) card.append(element("p", draft.notice, "question-draft-notice"));
        if (!draft.questions.length) {
          const dismiss = element("button", "Dismiss");
          dismiss.type = "button";
          card.append(dismiss);
          card.hidden = false;
          if (focus) heading.focus();
          dismiss.addEventListener("click", () => {
            if (draftForm.getAttribute("aria-busy") === "true") return;
            card.replaceChildren();
            card.hidden = true;
            card.questionDraft = null;
            feedback.textContent = "Empty draft dismissed; nothing was saved.";
            opener?.focus();
          });
          return;
        }
        const saveForm = element("form");
        saveForm.method = "post";
        saveForm.action = draft.save_url;
        saveForm.append(hidden("csrf_token", csrfToken), hidden("purpose", draft.purpose), hidden("basis", draft.basis || ""));
        const list = element("ol", "", "question-draft-list");
        draft.questions.forEach((question) => {
          const item = element("li");
          item.append(element("p", question.text), element("small", `Sources: ${question.sources.join("; ")}`));
          saveForm.append(hidden("question", question.text), hidden("passages", question.passages.join(",")));
          list.append(item);
        });
        const actions = element("div", "", "question-draft-card-actions");
        const save = element("button", "Save to case notes", "button-primary");
        save.type = "submit";
        const dismiss = element("button", "Dismiss");
        dismiss.type = "button";
        const status = element("span", "", "question-draft-save-status");
        status.setAttribute("role", "status");
        status.setAttribute("aria-live", "polite");
        actions.append(save, dismiss, status);
        saveForm.append(list, actions);
        card.append(saveForm);
        card.hidden = false;
        if (focus) heading.focus();
        dismiss.addEventListener("click", () => {
          // While Save is pending its outcome is unknown, so Dismiss cannot claim nothing was saved;
          // while a replacement draft is pending, this card is about to be replaced.
          if (saveForm.getAttribute("aria-busy") === "true" || draftForm.getAttribute("aria-busy") === "true") return;
          card.replaceChildren();
          card.hidden = true;
          card.questionDraft = null;
          feedback.textContent = "Draft dismissed; nothing was saved.";
          opener?.focus();
        });
        saveForm.addEventListener("submit", async (event) => {
          event.preventDefault();
          // No save starts while a replacement draft is pending: its result would be lost with this card.
          if (saveForm.getAttribute("aria-busy") === "true" || draftForm.getAttribute("aria-busy") === "true") return;
          // Nor while the dock is being refreshed: the refresh would replace this card.
          if (refreshing()) {
            status.textContent = "The assistant is updating. Try Save again in a moment.";
            return;
          }
          saveForm.setAttribute("aria-busy", "true");
          const held = [save, dismiss, ...draftForm.querySelectorAll("button")];
          held.forEach((control) => control.setAttribute("aria-disabled", "true"));
          const dock = currentDock();
          dock.dataset.questionSavesPending = String(Number(dock.dataset.questionSavesPending || 0) + 1);
          holdAssistantNavigation(dock);
          status.textContent = "Saving…";
          try {
            const response = await fetch(saveForm.action, {
              method: "POST", body: new FormData(saveForm),
              headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
            });
            const result = await assistantJson(response);
            if (!result.item_id) throw new Error("The note could not be confirmed.");
            if (!saveForm.isConnected) return;
            status.textContent = result.message;
            const link = element("a", "Open case notes");
            link.href = result.notebook_url;
            actions.replaceChildren(status, link);
            card.questionDraft = null;
            if (refreshing()) {
              // A refresh is waiting to replace the dock; it carries this result over.
              const notices = JSON.parse(currentDock().dataset.questionSaveNotices || "[]");
              notices.push({ action: draftForm.getAttribute("action"), message: result.message, url: result.notebook_url });
              currentDock().dataset.questionSaveNotices = JSON.stringify(notices);
            }
          } catch (error) {
            if (saveForm.isConnected) status.textContent = `${error.message} You can safely try again.`;
          } finally {
            saveForm.removeAttribute("aria-busy");
            held.forEach((control) => control.removeAttribute("aria-disabled"));
            const remaining = Number(dock.dataset.questionSavesPending || 1) - 1;
            if (remaining > 0) dock.dataset.questionSavesPending = String(remaining);
            else delete dock.dataset.questionSavesPending;
            releaseAssistantNavigation(dock);
            settleAssistantQuestionWrites();
          }
        });
      };
      draftForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        // No new draft replaces a card whose Save is still pending.
        if (draftForm.getAttribute("aria-busy") === "true" || card.querySelector('form[aria-busy="true"]')) return;
        // Nor starts while the dock is being refreshed, which would replace this form.
        if (refreshing()) {
          feedback.textContent = "The assistant is updating. Try drafting again in a moment.";
          return;
        }
        const opener = event.submitter;
        const body = new FormData(draftForm);
        body.set("purpose", opener?.value || "witness");
        draftForm.setAttribute("aria-busy", "true");
        // An open card's Save and Dismiss are held too, until the replacement arrives or fails.
        const held = [...draftForm.querySelectorAll("button"), ...card.querySelectorAll("button")];
        held.forEach((button) => button.setAttribute("aria-disabled", "true"));
        feedback.textContent = "Drafting from the cited passages… this can take a minute.";
        // A refresh that arrives meanwhile waits for this draft, then carries it over.
        const dock = currentDock();
        dock.dataset.questionDraftsPending = String(Number(dock.dataset.questionDraftsPending || 0) + 1);
        holdAssistantNavigation(dock);
        try {
          const response = await fetch(draftForm.action, {
            method: "POST", body,
            headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
          });
          const draft = await assistantJson(response);
          if (!Array.isArray(draft.questions) || !draft.save_url || !draft.basis
              || (!draft.questions.length && draft.outcome?.status !== "no_usable_content")) {
            throw new Error("The draft could not be confirmed.");
          }
          if (!draftForm.isConnected) return;
          feedback.textContent = draft.questions.length
            ? `Drafted ${draft.questions.length} question${draft.questions.length === 1 ? "" : "s"} for review.`
            : draft.notice;
          showDraft(draft, opener);
        } catch (error) {
          if (draftForm.isConnected) feedback.textContent = `${error.message} You can safely try again.`;
        } finally {
          draftForm.removeAttribute("aria-busy");
          held.forEach((button) => button.removeAttribute("aria-disabled"));
          const remaining = Number(dock.dataset.questionDraftsPending || 1) - 1;
          if (remaining > 0) dock.dataset.questionDraftsPending = String(remaining);
          else delete dock.dataset.questionDraftsPending;
          releaseAssistantNavigation(dock);
          settleAssistantQuestionWrites();
        }
      });
      // A draft that was open when the dock refreshed stays open for review.
      const carried = assistantCarriedDrafts.get(draftForm.getAttribute("action"));
      if (carried) {
        draftForm.closest("details").open = true;
        assistantCarriedDrafts.delete(draftForm.getAttribute("action"));
        showDraft(carried, null, { focus: false });
        feedback.textContent = "The chat updated; this draft is still open for review.";
      }
    });
};

document.addEventListener("submit", async (event) => {
  const form = event.target instanceof HTMLFormElement && event.target.matches("[data-assistant-proposal-form]") ? event.target : null;
  if (!form || typeof window.fetch !== "function") return;
  event.preventDefault();
  const submitter = event.submitter instanceof HTMLButtonElement ? event.submitter : null;
  const buttons = Array.from(form.querySelectorAll('button[type="submit"]'));
  const status = form.querySelector("[data-assistant-proposal-status]");
  const revisionInput = form.querySelector("[data-assistant-proposal-revision]");
  const decision = submitter && submitter.name === "decision" ? submitter.value : "save";
  const body = submitter ? new FormData(form, submitter) : new FormData(form);
  if (submitter && submitter.name && !body.has(submitter.name)) {
    body.set(submitter.name, submitter.value);
  }
  buttons.forEach((btn) => { btn.disabled = true; });
  if (status) {
    status.dataset.state = "saving";
    status.textContent = decision === "review" ? "Marking reviewed..." : (decision === "dismiss" ? "Dismissing..." : "Saving to case memory...");
  }
  try {
    const response = await window.fetch(form.action, {
      method: "POST", body, headers: { Accept: "application/json" },
    });
    const data = await response.json().catch(() => ({}));
    buttons.forEach((btn) => { btn.disabled = false; });
    if (!response.ok) {
      if (status) { status.dataset.state = "error"; status.textContent = data.detail || "Could not update this proposal."; }
      return;
    }
    if (revisionInput && typeof data.updated_at === "string") {
      revisionInput.value = data.updated_at;
    }
    if (status) {
      status.dataset.state = data.status || "saved";
      if (data.status === "confirmed") {
        status.textContent = "Marked reviewed in case memory.";
      } else if (data.status === "dismissed") {
        status.textContent = "Dismissed in case memory.";
      } else {
        status.textContent = data.created ? "Saved to case memory." : "Already saved in case memory.";
      }
    }
  } catch {
    buttons.forEach((btn) => { btn.disabled = false; });
    if (status) { status.dataset.state = "error"; status.textContent = "Network error while updating proposal."; }
  }
});
