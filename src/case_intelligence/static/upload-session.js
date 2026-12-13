(() => {
  const body = document.body;
  const csrfToken = body.dataset.csrfToken || "";
  const uploadForm = document.querySelector("[data-upload-form]");
  const uploadDrop = document.querySelector("[data-upload-drop]");
  const fileInput = document.querySelector("[data-file-input]");
  const folderInput = document.querySelector("[data-folder-input]");
  const fileChooser = document.querySelector("[data-file-chooser]");
  if (fileChooser) fileChooser.hidden = false;
  const folderChooser = document.querySelector("[data-folder-chooser]");
  const fileSummary = document.querySelector("[data-file-summary]");
  const uploadCollectionName = document.querySelector("[data-upload-collection-name]");
  const selectionLabel = uploadForm?.querySelector("[data-name-on-selection]");
  if (selectionLabel && folderInput) selectionLabel.hidden = true;
  const uploadProgress = document.querySelector("[data-upload-progress]");
  const uploadTitle = document.querySelector("[data-upload-title]");
  const uploadStatus = document.querySelector("[data-upload-status]");
  const uploadProgressBar = document.querySelector("[data-upload-progress-bar]");
  const uploadCount = document.querySelector("[data-upload-count]");
  const uploadBytes = document.querySelector("[data-upload-bytes]");
  const uploadErrors = document.querySelector("[data-upload-errors]");
  const uploadCancel = document.querySelector("[data-upload-cancel]");
  const uploadReview = document.querySelector("[data-upload-review]");
  const uploadPreflight = document.querySelector("[data-upload-preflight]");
  const uploadPreflightState = document.querySelector("[data-upload-preflight-state]");
  const uploadPreflightStatus = document.querySelector("[data-upload-preflight-status]");
  const uploadPreflightCounts = document.querySelector("[data-upload-preflight-counts]");
  const uploadPreflightItems = document.querySelector("[data-upload-preflight-items]");
  const productionInspection = document.querySelector("exculpata-production-inspection");
  const uploadPreflightConfirm = document.querySelector("[data-upload-preflight-confirm]");
  const uploadPreflightCancel = document.querySelector("[data-upload-preflight-cancel]");
  let confirmingUploadPreflight = false;
  const uploadPreflightRetry = document.querySelector("[data-upload-preflight-retry]");
  const uploadSessionKey = uploadForm?.dataset.matterSlug
    ? `case-intelligence:upload:${uploadForm.dataset.matterSlug}`
    : "";
  const uploadChunkBytes = 2 * 1024 * 1024;
  const configuredUploadLimit = (name, fallback) => {
    const value = Number(uploadForm?.dataset[name]);
    return Number.isSafeInteger(value) && value > 0 ? value : fallback;
  };
  const maximumUploadItems = configuredUploadLimit("maxUploadItems", 2000);
  const maximumUploadBatchItems = configuredUploadLimit("maxUploadBatchItems", 2000);
  const maximumPreflightRequestBytes = configuredUploadLimit("maxPreflightRequestBytes", 6 * 1024 * 1024);
  const maximumUploadFileBytes = configuredUploadLimit("maxDocumentBytes", 25 * 1024 * 1024);
  const maximumMediaFileBytes = configuredUploadLimit("maxMediaBytes", 5 * 1024 * 1024 * 1024);
  const maximumUploadSessionBytes = configuredUploadLimit("maxCollectionBytes", 5 * 1024 * 1024 * 1024);
  const documentLimitLabel = uploadForm?.dataset.documentLimitLabel || "25 MiB";
  const mediaLimitLabel = uploadForm?.dataset.mediaLimitLabel || "5 GiB";
  const collectionLimitLabel = uploadForm?.dataset.collectionLimitLabel || "5 GiB";
  let selectedUploadFiles = [];
  let uploadBatches = [];
  let activeUploadBatchIndex = 0;
  let activeUpload = null;
  let uploadAbortController = null;
  let uploadProcessingTimer = 0;
  let preflightFiles = [];
  let activePreflight = null;
  let preflightAbortController = null;
  let preflightVersion = 0;
  const {
    requiresSecurityCheck, validateSelectedFiles, preflightStateLabels, formatBytes,
    storedPreflightCheckpoint, buildPreflightBatches, selectionNonce, consolidatePreflight,
    clearUploadResumeState, rawSelectionFingerprint, sha256Fingerprint, preflightDescriptor,
    buildUploadBatches, uploadPlanFingerprint, readUploadResumeState, writeUploadResumeState,
  } = createUploadPlan({
    uploadSessionKey, maximumUploadItems, maximumUploadBatchItems,
    maximumPreflightRequestBytes, maximumUploadSessionBytes, maximumMediaFileBytes,
    maximumUploadFileBytes, mediaLimitLabel, documentLimitLabel,
  });
  if (fileInput && fileChooser) fileInput.tabIndex = -1;
  if (fileInput && folderInput && folderChooser) {
    fileInput.required = false;
    folderInput.hidden = folderInput.disabled = folderChooser.hidden = false;
  }
  const readUploadJson = async (response) => {
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.message || payload.detail || "The upload could not continue.");
      error.status = response.status;
      error.code = String(payload.code || "");
      throw error;
    }
    if (payload.delta && activeUpload?.upload_session_id === payload.upload_session_id) {
      const changed = payload.items?.[0];
      const items = changed
        ? (activeUpload.items || []).map((item) => (
          item.upload_item_id === changed.upload_item_id ? { ...item, ...changed } : item
        ))
        : (activeUpload.items || []);
      return { ...activeUpload, ...payload, items, delta: false };
    }
    return payload;
  };

  const revealUploadPreflight = () => {
    if (!uploadPreflight || uploadPreflight.hidden) return;
    window.requestAnimationFrame(() => {
      (selectionLabel || uploadPreflight).scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
        block: "start",
      });
    });
  };

  const renderUploadPreflight = (preview) => {
    if (!uploadPreflight || !preview) return;
    uploadPreflight.hidden = false;
    const eligible = Array.isArray(preview.eligible_indexes) ? preview.eligible_indexes.length : 0;
    const selected = Number(preview.selected_count || 0);
    const counts = preview.counts || {};
    if (uploadPreflightState) {
      uploadPreflightState.textContent = preview.status === "ready"
        ? "Ready to confirm"
        : preview.status === "partial"
          ? "Some files need attention"
          : "Nothing ready yet";
    }
    if (uploadPreflightStatus) {
      uploadPreflightStatus.textContent = preview.status === "ready"
        ? `${selected.toLocaleString()} selected ${selected === 1 ? "file is" : "files are"} ready for upload.`
        : preview.status === "partial"
          ? `${eligible.toLocaleString()} of ${selected.toLocaleString()} selected files can proceed. Files needing attention will stay visible and will not be uploaded.`
          : `None of the ${selected.toLocaleString()} selected files can proceed. Nothing has been copied.`;
    }
    if (uploadPreflightCounts) {
      const labels = [
        ["valid", "ready"],
        ["needs_attention", "need attention"],
        ["unsupported", "unsupported"],
        ["duplicate_candidate", "repeated paths"],
        ["over_limit", "over limit"],
        ["failed", "cannot use"],
      ];
      uploadPreflightCounts.replaceChildren();
      labels.forEach(([key, label]) => {
        const count = Number(counts[key] || 0);
        const item = document.createElement("span");
        item.hidden = count === 0;
        item.textContent = `${count.toLocaleString()} ${label}`;
        uploadPreflightCounts.append(item);
      });
    }
    if (uploadPreflightItems) {
      uploadPreflightItems.replaceChildren();
      (preview.items || []).forEach((item) => {
        const row = document.createElement("li");
        row.className = "upload-preflight-item";
        row.dataset.state = String(item.state || "failed");

        const details = document.createElement("details");
        details.open = !item.eligible;
        const identity = document.createElement("summary");
        const name = document.createElement("strong");
        name.textContent = String(item.display_path || item.display_name || "Selected file");
        const state = document.createElement("span");
        state.className = "upload-preflight-item-state";
        state.textContent = preflightStateLabels[item.state] || "Cannot use";
        identity.append(name, state);

        const copy = document.createElement("div");
        copy.className = "upload-preflight-item-copy";
        const facts = document.createElement("span");
        const expected = item.expected_type
          ? `Expected from filename: ${item.expected_type}`
          : "Expected type: unavailable";
        const supplied = item.supplied_type ? `Supplied by browser: ${item.supplied_type}` : "Browser type not supplied";
        facts.textContent = `${formatBytes(Number(item.size || 0))} · ${expected} · ${supplied}`;
        const pending = document.createElement("span");
        const scan = item.scan || {};
        const scanText = scan.required
          ? scan.capability === "ready"
            ? "Security scan required and not run yet for upload"
            : "Security scan required, unavailable, and not run"
          : "Security scan not required";
        pending.textContent = `Detected type, readability, source version, and content duplicates pending upload · ${scanText}`;
        const message = document.createElement("span");
        message.textContent = String(item.message || "Choose this file again.");
        copy.append(facts, document.createElement("br"), pending, document.createElement("br"), message);
        details.append(identity, copy);
        row.append(details);
        uploadPreflightItems.append(row);
      });
    }
    if (uploadPreflightConfirm) {
      uploadPreflightConfirm.textContent = eligible ? `Upload ${eligible.toLocaleString()} ready ${eligible === 1 ? "file" : "files"}` : "Save selection receipt";
      uploadPreflightConfirm.disabled = selected === 0;
    }
    if (uploadPreflightRetry) uploadPreflightRetry.hidden = true;
    revealUploadPreflight();
  };

  const previewSelectedFiles = async (files) => {
    if (!uploadForm?.dataset.preflightUrl || !uploadPreflight || confirmingUploadPreflight) return;
    const priorReceiptLink = document.querySelector('[data-intake-receipt-link]');
    if (priorReceiptLink) priorReceiptLink.hidden = true;
    document.querySelector('[data-intake-receipt-open]')?.removeAttribute('href');
    const version = preflightVersion + 1;
    preflightVersion = version;
    productionInspection?.clearSelection?.();
    preflightAbortController?.abort();
    const controller = new AbortController();
    preflightAbortController = controller;
    preflightFiles = Array.from(files || []);
    activePreflight = null;
    uploadPreflight.hidden = false;
    if (selectionLabel) selectionLabel.hidden = false;
    if (uploadProgress) uploadProgress.hidden = true;
    window.clearTimeout(uploadProcessingTimer);
    uploadAbortController?.abort();
    activeUpload = null;
    uploadDrop?.classList.remove("upload-error");
    if (uploadPreflightCounts) uploadPreflightCounts.replaceChildren();
    if (uploadPreflightItems) uploadPreflightItems.replaceChildren();
    if (uploadPreflightConfirm) {
      uploadPreflightConfirm.disabled = true;
      uploadPreflightConfirm.textContent = "Upload 0 ready files";
    }
    if (uploadPreflightRetry) uploadPreflightRetry.hidden = true;
    if (!preflightFiles.length) {
      uploadPreflight.removeAttribute("aria-busy");
      if (uploadPreflightState) uploadPreflightState.textContent = "Waiting for a selection";
      if (uploadPreflightStatus) uploadPreflightStatus.textContent = "Choose files to see what can proceed.";
      if (fileSummary) fileSummary.textContent = "";
      return;
    }
    if (fileSummary) {
      fileSummary.textContent = `${preflightFiles.length.toLocaleString()} selected ${preflightFiles.length === 1 ? "file" : "files"} · reviewing before upload`;
    }
    uploadPreflight.setAttribute("aria-busy", "true");
    if (uploadPreflightState) uploadPreflightState.textContent = "Reviewing selection";
    if (uploadPreflightStatus) uploadPreflightStatus.textContent = "Checking filenames, sizes, format support, and required capabilities. No file bytes are being copied.";
    try {
      if (preflightFiles.length > maximumUploadItems) {
        throw new Error(`Choose no more than ${maximumUploadItems.toLocaleString()} items in one collection.`);
      }
      const checkpoint = storedPreflightCheckpoint();
      const { batches, failures } = buildPreflightBatches(
        preflightFiles,
        selectionNonce(),
        checkpoint,
      );
      const responses = [];
      for (const batch of batches) {
        if (version !== preflightVersion) return;
        const response = await fetch(uploadForm.dataset.preflightUrl, {
          method: "POST",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/json",
            "X-CSRF-Token": csrfToken,
          },
          body: batch.body,
          cache: "no-store",
          signal: controller.signal,
        });
        responses.push(await readUploadJson(response));
      }
      if (version !== preflightVersion) return;
      const preview = await consolidatePreflight(
        preflightFiles,
        batches,
        responses,
        failures,
        checkpoint,
      );
      if (version !== preflightVersion) return;
      activePreflight = preview;
      renderUploadPreflight(preview);
      productionInspection?.setSelection?.(preflightFiles, preview.items);
      const eligible = preview.eligible_indexes.length;
      const total = preflightFiles.reduce((sum, file) => sum + Number(file.size || 0), 0);
      if (fileSummary) fileSummary.textContent = `${preflightFiles.length.toLocaleString()} selected · ${eligible.toLocaleString()} ready · ${formatBytes(total)}`;
    } catch (error) {
      if (error.name === "AbortError" || version !== preflightVersion) return;
      uploadDrop?.classList.add("upload-error");
      if (uploadPreflightState) uploadPreflightState.textContent = "Selection review paused";
      if (uploadPreflightStatus) uploadPreflightStatus.textContent = `${error.message} Your selection is still here; retry before uploading.`;
      if (uploadPreflightRetry) uploadPreflightRetry.hidden = false;
      revealUploadPreflight();
    } finally {
      if (version === preflightVersion) uploadPreflight.removeAttribute("aria-busy");
    }
  };

  const renderUpload = (session, errorMessage = "") => {
    if (!session || !uploadProgress) return;
    activeUpload = session;
    uploadProgress.hidden = false;
    const queued = Number(session.queued_count || 0);
    const failed = Number(session.failed_count || 0);
    const processing = Number(session.processing_count || 0);
    const ready = Number(session.ready_count || 0);
    const playbackOnly = Number(session.playback_only_count || 0);
    const attention = Number(session.attention_count || 0);
    const total = Number(session.item_count || 0);
    const received = Number(session.received_bytes || 0);
    const totalBytes = Number(session.total_bytes || 0);
    const batchCount = Math.max(uploadBatches.length, 1);
    const batchNumber = Math.min(activeUploadBatchIndex + 1, batchCount);
    const batchPrefix = batchCount > 1 ? `Batch ${batchNumber} of ${batchCount} · ` : "";
    const completedBeforeItems = uploadBatches
      .slice(0, activeUploadBatchIndex)
      .reduce((sum, batch) => sum + batch.length, 0);
    const batchBytes = (batches) => batches
      .reduce((sum, batch) => sum + batch.reduce((batchSum, file) => batchSum + file.size, 0), 0);
    const intakeItems = uploadBatches.reduce((sum, batch) => sum + batch.length, 0) || total;
    const completedBeforeBytes = batchBytes(uploadBatches.slice(0, activeUploadBatchIndex));
    const selectedUploadTotalBytes = batchBytes(uploadBatches);
    const intakeReceived = completedBeforeBytes + received;
    const terminal = ["complete", "partial", "cancelled"].includes(session.state);
    const finalBatch = activeUploadBatchIndex >= batchCount - 1;
    const finalizing = (session.items || []).some((item) => item.state === "uploaded");
    const securityChecking = (session.items || []).filter((item) => item.state === "uploaded" && requiresSecurityCheck(item.relative_path, uploadForm?.dataset.malwareScanMode));
    const activeWork = (session.items || []).find((item) => ["queued", "processing"].includes(item.work_state));
    const workProgress = total
      ? (session.items || []).reduce((sum, item) => sum + Math.max(0, Math.min(1, Number(item.work_progress || 0))), 0) / total
      : 0;
    const percent = batchCount > 1
      ? selectedUploadTotalBytes
        ? Math.min(100, (intakeReceived / selectedUploadTotalBytes) * 100)
        : 0
      : terminal
        ? Math.min(100, workProgress * 100)
        : totalBytes
          ? Math.min(100, (received / totalBytes) * 100)
          : 0;
    if (uploadProgressBar) uploadProgressBar.style.width = `${percent}%`;
    if (uploadCount) {
      uploadCount.textContent = batchCount > 1
        ? `${batchPrefix}${Math.min(completedBeforeItems + queued + failed, intakeItems).toLocaleString()} of ${intakeItems.toLocaleString()} saved${failed ? ` · ${failed} need attention in this batch` : ""}`
        : finalizing
          ? `${total} uploaded · finalizing`
          : terminal
            ? `${ready} ready · ${processing} processing${playbackOnly ? ` · ${playbackOnly} playback only` : ""}${attention ? ` · ${attention} need attention` : ""}`
            : `${queued} of ${total} queued${failed ? ` · ${failed} need attention` : ""}`;
    }
    if (uploadBytes) {
      uploadBytes.textContent = batchCount > 1
        ? `${formatBytes(intakeReceived)} of ${formatBytes(selectedUploadTotalBytes)}`
        : terminal
          ? `Upload complete · ${formatBytes(totalBytes)} saved`
          : `${formatBytes(received)} of ${formatBytes(totalBytes)}`;
    }
    if (uploadTitle) {
      uploadTitle.textContent = batchCount > 1 && terminal && finalBatch
        ? `${intakeItems.toLocaleString()} sources saved`
        : securityChecking.length
        ? "Security checking uploads"
        : finalizing
        ? "Finalizing upload collection"
        : processing
        ? session.contains_media ? "Transcription in progress" : "Source processing in progress"
        : ready === total && total
          ? session.contains_media ? "Transcript ready" : "Sources ready"
          : attention
            ? "Upload collection needs attention"
            : playbackOnly && ready + playbackOnly === total
              ? "Sources available for review"
            : session.state === "complete"
              ? "Upload collection queued"
        : session.state === "partial"
          ? "Upload collection needs attention"
          : "Uploading selected records";
    }
    if (uploadStatus) {
      uploadStatus.textContent = errorMessage || (
        batchCount > 1 && terminal && finalBatch
          ? "The full collection is durable. Source processing continues in the background while you review the matter."
          : securityChecking.length
          ? `${securityChecking.length.toLocaleString()} ${securityChecking.length === 1 ? "record is" : "records are"} being scanned before entering the matter. Large files may take a moment.`
          : finalizing
          ? "The selected records are saved. Checking them and preparing their processing tasks."
          : session.work_complete && (playbackOnly || attention)
            ? "Processing finished. Open sources to review available items and choose any needed next steps."
          : activeWork
          ? `${activeWork.work_stage || "Processing"}${activeWork.work_progress ? ` · ${Math.round(Number(activeWork.work_progress) * 100)}%` : ""}. You may leave this page; the saved work will continue.`
          : ready === total && total
            ? session.contains_media
              ? "The transcript is searchable and ready to review with the recording."
              : "Every source is searchable and ready to review."
            : session.state === "complete"
          ? "Every source is saved in the durable processing queue."
          : session.state === "partial"
            ? "Usable sources were retained. Review the items that could not be added."
            : "You may keep working in another matter; this saved collection can resume after a connection interruption."
      );
    }
    const failures = (session.items || []).filter((item) => item.work_state === "attention" || ["failed", "cancelled"].includes(item.state));
    if (uploadErrors) {
      uploadErrors.replaceChildren();
      failures.slice(0, 10).forEach((item) => {
        const row = document.createElement("li");
        row.textContent = `${item.relative_path}: ${item.work_stage || item.message || "Processing did not finish."}`;
        uploadErrors.append(row);
      });
      if (failures.length > 10) {
        const row = document.createElement("li");
        row.textContent = `${failures.length - 10} additional item(s) need attention.`;
        uploadErrors.append(row);
      }
      uploadErrors.hidden = failures.length === 0;
    }
    if (uploadCancel) uploadCancel.hidden = terminal;
    if (uploadReview) {
      uploadReview.textContent = processing && session.contains_media
        ? "View transcription status"
        : ready && session.contains_media
          ? "Review transcript"
          : "Review uploaded sources";
      if (session.primary_review_url || session.library_url) {
        uploadReview.href = session.primary_review_url || session.library_url;
      }
      uploadReview.hidden = !session.review_ready;
    }
  };

  const uploadStatusRefresh = async (compact = true) => {
    if (!activeUpload?.status_url) return activeUpload;
    const separator = activeUpload.status_url.includes("?") ? "&" : "?";
    const target = compact
      ? `${activeUpload.status_url}${separator}compact=1`
      : activeUpload.status_url;
    const response = await fetch(target, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: uploadAbortController?.signal,
    });
    const session = await readUploadJson(response);
    renderUpload(session);
    return session;
  };

  const uploadOneFile = async (file, ordinal) => {
    let item = activeUpload.items.find((candidate) => candidate.ordinal === ordinal);
    if (!item || ["queued", "failed", "cancelled"].includes(item.state)) return;
    let offset = Number(item.received_size || 0);
    let failures = 0;
    while (offset < file.size) {
      const body = file.slice(offset, Math.min(offset + uploadChunkBytes, file.size));
      try {
        const response = await fetch(item.chunk_url, {
          method: "PUT",
          body,
          headers: {
            Accept: "application/json",
            "Content-Type": "application/octet-stream",
            "X-CSRF-Token": csrfToken,
            "X-Upload-Offset": String(offset),
          },
          signal: uploadAbortController.signal,
        });
        activeUpload = await readUploadJson(response);
        item = activeUpload.items.find((candidate) => candidate.ordinal === ordinal);
        offset = Number(item.received_size || 0);
        failures = 0;
        renderUpload(activeUpload);
      } catch (error) {
        if (error.name === "AbortError") throw error;
        failures += 1;
        try {
          activeUpload = await uploadStatusRefresh();
          item = activeUpload.items.find((candidate) => candidate.ordinal === ordinal);
          offset = Number(item?.received_size || offset);
        } catch (_statusError) {
          // Retrying the exact offset is safe; the server will return its saved offset.
        }
        if (failures >= 4) throw error;
        await new Promise((resolve) => window.setTimeout(resolve, failures * 500));
      }
    }
    if (item?.state === "uploaded") {
      let finalizeFailures = 0;
      while (item?.state === "uploaded") {
        try {
          const response = await fetch(item.finalize_url, {
            method: "POST",
            headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
            signal: uploadAbortController.signal,
          });
          activeUpload = await readUploadJson(response);
          renderUpload(activeUpload);
          return;
        } catch (error) {
          if (error.name === "AbortError") throw error;
          finalizeFailures += 1;
          try {
            // A compact poll intentionally omits item rows. After a finalize
            // rejection, fetch the full session once so a terminal failed or
            // isolated item replaces the browser's stale "uploaded" copy.
            activeUpload = await uploadStatusRefresh(false);
            item = activeUpload.items.find((candidate) => candidate.ordinal === ordinal);
            if (["queued", "failed", "cancelled"].includes(item?.state)) return;
          } catch (_statusError) {
            // The finalization endpoint is retry-safe after a lost response.
          }
          if (finalizeFailures >= 4) throw error;
          await new Promise((resolve) => window.setTimeout(resolve, finalizeFailures * 500));
        }
      }
    }
  };

  const runUploadQueue = async (files) => {
    let nextOrdinal = 1;
    const worker = async () => {
      while (nextOrdinal <= files.length) {
        const ordinal = nextOrdinal;
        nextOrdinal += 1;
        await uploadOneFile(files[ordinal - 1], ordinal);
      }
    };
    await Promise.all(Array.from({ length: Math.min(3, files.length) }, worker));
    activeUpload = await uploadStatusRefresh();
  };

  const pollUploadProcessing = async () => {
    window.clearTimeout(uploadProcessingTimer);
    if (!activeUpload?.status_url || !Number(activeUpload.processing_count || 0)) return;
    try {
      activeUpload = await uploadStatusRefresh();
    } catch (error) {
      if (error.name === "AbortError") return;
      if (uploadStatus) uploadStatus.textContent = "Status reconnecting; the saved preparation is still running.";
    }
    if (Number(activeUpload?.processing_count || 0)) {
      uploadProcessingTimer = window.setTimeout(pollUploadProcessing, 2500);
    }
  };

  const reconcileStaleUploadResumeState = async (resumeState) => {
    if (!resumeState.stale) return resumeState;
    const sessionRoot = String(uploadForm?.dataset.sessionUrl || "").replace(/\/+$/, "");
    const failureMessage = "The earlier interrupted upload could not be released. Retry this selection before starting new work.";
    if (!sessionRoot) throw new Error(failureMessage);
    const sessionUrl = `${sessionRoot}/${encodeURIComponent(resumeState.session_id)}`;
    const fresh = { version: 0, session_id: "", collection_id: "", batch_index: 0, stale: false };
    try {
      const statusResponse = await fetch(`${sessionUrl}?compact=true`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: uploadAbortController.signal,
      });
      if (statusResponse.status === 404) {
        clearUploadResumeState();
        activeUpload = null;
        return fresh;
      }
      const status = await statusResponse.json().catch(() => ({}));
      if (
        !statusResponse.ok
        || status.upload_session_id !== resumeState.session_id
        || status.collection_id !== resumeState.collection_id
        || !["open", "complete", "partial", "cancelled"].includes(status.state)
      ) {
        throw new Error(failureMessage);
      }
      if (["complete", "partial", "cancelled"].includes(status.state)) {
        clearUploadResumeState();
        activeUpload = null;
        return fresh;
      }
      const cancelResponse = await fetch(
        `${sessionUrl}/cancel`,
        {
          method: "POST",
          headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
          cache: "no-store",
          signal: uploadAbortController.signal,
        },
      );
      const cancelled = await cancelResponse.json().catch(() => ({}));
      if (
        !cancelResponse.ok
        || cancelled.upload_session_id !== resumeState.session_id
        || cancelled.collection_id !== resumeState.collection_id
        || cancelled.state !== "cancelled"
      ) {
        throw new Error(failureMessage);
      }
    } catch (error) {
      if (error.name === "AbortError") throw error;
      throw new Error(failureMessage);
    }
    clearUploadResumeState();
    activeUpload = null;
    return fresh;
  };

  const intakeResumeKey = uploadSessionKey ? `${uploadSessionKey}:selection-receipt` : "";
  let memoryIntakeCheckpoint = null;
  const clearIntakeResumeState = () => {
    memoryIntakeCheckpoint = null;
    if (!intakeResumeKey) return;
    try { window.localStorage.removeItem(intakeResumeKey); } catch (_error) { /* the durable receipt remains available */ }
  };
  const intakeCollectionName = (name) => {
    if (typeof name !== "string") throw new Error("Enter a collection name.");
    const normalized = name.normalize("NFC").trim();
    if (!normalized) throw new Error("Enter a collection name.");
    if (Array.from(normalized).length > 160) throw new Error("Use a collection name of 160 characters or fewer.");
    if (/[\p{Cc}\p{Cf}\p{Cs}]/u.test(normalized)) throw new Error("The collection name contains unsupported characters. Edit the name and try again.");
    return normalized;
  };
  const recordConfirmedSelection = async (files, preview, version, profiles = new Map()) => {
    const root = uploadForm?.dataset.intakeUrl;
    if (!root) throw new Error("The selected-file receipt is unavailable. Refresh Sources and try again.");
    const rawFingerprint = await rawSelectionFingerprint(files);
    const fingerprint = profiles.size ? await sha256Fingerprint({
      selection: rawFingerprint, profiles: Array.from(profiles).sort(([left], [right]) => left - right),
    }) : rawFingerprint;
    if (!rawFingerprint || !fingerprint) throw new Error("This browser cannot save a resumable selection receipt. Use a current browser and try again.");
    const indexes = preview.eligible_indexes.slice();
    let checkpoint = null;
    let saved = memoryIntakeCheckpoint;
    try { saved ||= JSON.parse(window.localStorage.getItem(intakeResumeKey) || "null"); } catch (_error) { /* use same-page checkpoint */ }
    if (saved) {
      try { saved.collection_name = intakeCollectionName(saved.collection_name); }
      catch (_error) { saved = null; clearIntakeResumeState(); }
    }
    if (saved?.version === 1 && (saved.raw_selection_fingerprint || saved.selection_fingerprint) === rawFingerprint
      && saved.selection_fingerprint !== fingerprint) {
      throw new Error("Reapply the producer mappings used when this selection receipt was started to resume it.");
    }
    {
      if (saved?.version === 1 && /^[0-9a-f]{32}$/.test(saved.selection_key)
        && saved.selection_fingerprint === fingerprint && saved.selected_count === files.length
        && Array.isArray(saved.eligible_indexes) && JSON.stringify(saved.eligible_indexes) === JSON.stringify(indexes)
        && typeof saved.collection_name === "string" && saved.collection_name.length <= 160) checkpoint = saved;
    }
    checkpoint ||= { version: 1, selection_key: selectionNonce(), selection_fingerprint: fingerprint,
      ...(profiles.size ? { raw_selection_fingerprint: rawFingerprint } : {}),
      selected_count: files.length, eligible_indexes: indexes,
      collection_name: intakeCollectionName(uploadCollectionName?.value || "Uploaded sources") };
    memoryIntakeCheckpoint = checkpoint;
    if (uploadCollectionName) uploadCollectionName.value = checkpoint.collection_name;
    try { window.localStorage.setItem(intakeResumeKey, JSON.stringify(checkpoint)); } catch (_error) { /* same-page retries remain possible */ }
    const post = async (url, payload) => {
      if (version !== preflightVersion) throw new Error("The selection changed. Review the current files before uploading.");
      const response = await fetch(url, { method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json", "X-CSRF-Token": csrfToken }, body: JSON.stringify(payload), cache: "no-store" });
      return readUploadJson(response);
    };
    let receipt = await post(root, checkpoint);
    const receiptId = receipt.receipt_id;
    if (!/^intake-[0-9a-f]{32}$/.test(receiptId)) throw new Error("The selection receipt could not be verified. Try again.");
    const linkBox = document.querySelector("[data-intake-receipt-link]");
    const link = document.querySelector("[data-intake-receipt-open]");
    if (link && linkBox) {
      // Build the local route from a validated opaque identity.
      link.href = `${root.replace(/\/intake-receipts$/, "/intake")}/${receiptId}`;
      linkBox.hidden = false;
    }
    const descriptors = files.map((file, index) => preview.items[index]?.path_safety_validated
      ? { ...preflightDescriptor(file), ...(profiles.has(index) ? { dat_profile: profiles.get(index) } : {}) }
      : { name: "", relative_path: "", size: Number.isSafeInteger(file.size) ? file.size : null,
          media_type: preview.items[index]?.supplied_type || "" });
    const encoder = new TextEncoder();
    let start = 0;
    while (start < files.length) {
      let count = Math.min(maximumUploadBatchItems, files.length - start);
      let payload;
      while (count > 0) {
        payload = { start, files: descriptors.slice(start, start + count),
          reviewed_states: preview.items.slice(start, start + count).map(item => item.state) };
        if (encoder.encode(JSON.stringify(payload)).byteLength <= maximumPreflightRequestBytes) break;
        count = Math.floor(count / 2);
      }
      if (!count) throw new Error("A selection entry is too large to record. Review that entry again.");
      if (uploadPreflightStatus) uploadPreflightStatus.textContent = `Saving selection receipt: ${start.toLocaleString()} of ${files.length.toLocaleString()} files recorded.`;
      receipt = await post(`${root}/${receiptId}/items`, payload);
      start += count;
    }
    receipt = await post(`${root}/${receiptId}/seal`, {});
    if (receipt.state !== "ready" || receipt.recorded_count !== files.length) throw new Error("The selection receipt is incomplete. Try again before uploading.");
    if (version !== preflightVersion) throw new Error("The selection changed. Review the current files before uploading.");
    return { receipt_id: receiptId, ordinals: new Map(files.map((file, ordinal) => [file, ordinal])) };
  };

  const startResumableUpload = async (files, intake, version) => {
    if (!uploadForm?.dataset.sessionUrl) return;
    selectedUploadFiles = Array.from(files);
    const checkpointBinding = activePreflight?.checkpoint_binding || null;
    let totalBytes;
    try {
      totalBytes = validateSelectedFiles(selectedUploadFiles);
    } catch (error) {
      if (fileSummary) fileSummary.textContent = error.message;
      uploadDrop?.classList.add("upload-error");
      return;
    }
    uploadBatches = buildUploadBatches(selectedUploadFiles);
    const planFingerprint = await uploadPlanFingerprint(uploadBatches);
    const names = selectedUploadFiles.slice(0, 3).map((file) => file.name);
    const remainder = selectedUploadFiles.length - names.length;
    if (fileSummary) fileSummary.textContent = `${names.join(", ")}${remainder > 0 ? ` and ${remainder.toLocaleString()} more` : ""} · ${formatBytes(totalBytes)}`;
    uploadDrop?.classList.remove("upload-error");
    uploadDrop?.classList.add("uploading");
    uploadForm.setAttribute("aria-busy", "true");
    uploadAbortController = new AbortController();
    if (uploadProgress) uploadProgress.hidden = false;
    if (uploadTitle) uploadTitle.textContent = "Saving upload collection";
    if (uploadStatus) uploadStatus.textContent = "Creating a durable queue for the selected records.";
    let resumeState = readUploadResumeState(
      planFingerprint,
      uploadBatches.length,
      checkpointBinding,
    );
    try {
      resumeState = await reconcileStaleUploadResumeState(resumeState);
      let retriedFresh = false;
      while (true) {
        let collectionId = resumeState.collection_id;
        try {
          for (
            activeUploadBatchIndex = resumeState.batch_index;
            activeUploadBatchIndex < uploadBatches.length;
            activeUploadBatchIndex += 1
          ) {
            selectedUploadFiles = uploadBatches[activeUploadBatchIndex];
            if (uploadTitle && uploadBatches.length > 1) {
              uploadTitle.textContent = `Creating batch ${activeUploadBatchIndex + 1} of ${uploadBatches.length}`;
            }
            const resumeSessionId = activeUploadBatchIndex === resumeState.batch_index
              ? resumeState.session_id
              : "";
            const response = await fetch(uploadForm.dataset.sessionUrl, {
              method: "POST",
              headers: {
                Accept: "application/json",
                "Content-Type": "application/json",
                "X-CSRF-Token": csrfToken,
              },
              body: JSON.stringify({
                collection_name: uploadCollectionName?.value || "Uploaded sources",
                collection_id: collectionId,
                resume_session_id: resumeSessionId,
                files: selectedUploadFiles.map(preflightDescriptor),
                intake_receipt_id: intake.receipt_id,
                intake_ordinals: selectedUploadFiles.map(file => intake.ordinals.get(file)),
              }),
              signal: uploadAbortController.signal,
            });
            activeUpload = await readUploadJson(response);
            collectionId = activeUpload.collection_id;
            writeUploadResumeState(
              planFingerprint,
              activeUpload.upload_session_id,
              collectionId,
              activeUploadBatchIndex,
              uploadBatches.length,
              checkpointBinding,
            );
            renderUpload(activeUpload);
            await runUploadQueue(selectedUploadFiles);
          }
          break;
        } catch (error) {
          if (
            error.code === "upload_resume_mismatch"
            && resumeState.session_id
            && resumeState.version !== 4
            && !retriedFresh
          ) {
            clearUploadResumeState();
            resumeState = {
              version: 0,
              session_id: "",
              collection_id: "",
              batch_index: 0,
            };
            activeUpload = null;
            retriedFresh = true;
            continue;
          }
          throw error;
        }
      }
      activeUploadBatchIndex = Math.max(uploadBatches.length - 1, 0);
      renderUpload(activeUpload);
      pollUploadProcessing();
      uploadForm.dispatchEvent(new Event("intake-recorded"));
      if (["complete", "partial"].includes(activeUpload.state)) {
        uploadPreflight.hidden = true;
        if (selectionLabel) selectionLabel.hidden = true;
        if (fileInput) fileInput.value = "";
        if (folderInput) folderInput.value = "";
        activePreflight = null;
        preflightFiles = [];
        clearUploadResumeState();
        clearIntakeResumeState();
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        if (uploadTitle) uploadTitle.textContent = "Upload paused";
        if (uploadStatus) uploadStatus.textContent = `${error.message} Try again with this selection, or reselect the same records to resume from the saved offsets.`;
        if (version === preflightVersion && uploadPreflightConfirm) uploadPreflightConfirm.disabled = false;
      }
    } finally {
      uploadDrop?.classList.remove("uploading");
      uploadForm.removeAttribute("aria-busy");
    }
  };

  const setUploadConfirmationBusy = (busy) => {
    confirmingUploadPreflight = busy;
    [fileInput, folderInput, fileChooser, folderChooser, uploadCollectionName,
      uploadPreflightCancel, uploadPreflightRetry].forEach((control) => {
      if (control) control.disabled = busy;
    });
  };

  const confirmUploadPreflight = async () => {
    if (confirmingUploadPreflight) return;
    if (uploadCollectionName) {
      uploadCollectionName.value = uploadCollectionName.value.trim();
      if (!uploadCollectionName.reportValidity()) return;
    }
    const preview = activePreflight;
    const files = preflightFiles.slice();
    const version = preflightVersion;
    const indexes = Array.isArray(preview?.eligible_indexes) ? preview.eligible_indexes : [];
    const eligibleFiles = indexes.filter(index => Number.isSafeInteger(index) && index >= 0 && index < files.length).map(index => files[index]);
    if (!preview || !files.length || eligibleFiles.length !== indexes.length) {
      previewSelectedFiles(files);
      return;
    }
    setUploadConfirmationBusy(true);
    const mapping = productionInspection?.mapping?.collect?.() || { profiles: new Map() };
    if (mapping.message) {
      setUploadConfirmationBusy(false);
      if (!productionInspection.mapping.hidden && Number(productionInspection.chooser.value) === mapping.index) {
        productionInspection.mapping.querySelector("details").open = true;
        productionInspection.mapping.status.textContent = mapping.message;
        productionInspection.mapping.producer.focus();
      } else {
        productionInspection.chooser.value = String(mapping.index);
        productionInspection.resetReport();
        productionInspection.status.replaceChildren(mapping.message, " Inspect this DAT to review its mapping.");
        productionInspection.inspect.focus();
      }
      return;
    }
    productionInspection?.resetReport?.();
    if (productionInspection) productionInspection.hidden = true;
    if (uploadPreflightConfirm) uploadPreflightConfirm.disabled = true;
    if (uploadPreflightState) uploadPreflightState.textContent = "Saving selected-file receipt";
    try {
      const intake = await recordConfirmedSelection(files, preview, version, mapping.profiles);
      if (!eligibleFiles.length) {
        clearIntakeResumeState();
        if (uploadPreflightState) uploadPreflightState.textContent = "Selection receipt saved";
        if (uploadPreflightStatus) uploadPreflightStatus.textContent = `All ${files.length.toLocaleString()} selected files are recorded. No file bytes were uploaded. Open the receipt to review what needs attention.`;
        return;
      }
      if (uploadPreflightState) uploadPreflightState.textContent = "Uploading reviewed files";
      uploadPreflightStatus.textContent = "Selection recorded. Only eligible files will transfer.";
      await startResumableUpload(eligibleFiles, intake, version);
    } catch (error) {
      if (version !== preflightVersion) return;
      if (productionInspection?.chooser.length) productionInspection.hidden = false;
      if (uploadPreflightState) uploadPreflightState.textContent = "Selection receipt paused";
      if (uploadPreflightStatus) uploadPreflightStatus.textContent = `${error.message} Your selection is still here. Try confirming again, or reselect the same files to resume.`;
      if (uploadPreflightConfirm) uploadPreflightConfirm.disabled = false;
    } finally {
      setUploadConfirmationBusy(false);
    }
  };

  fileChooser?.addEventListener("click", () => {
    if (!confirmingUploadPreflight) fileInput?.click();
  });
  folderChooser?.addEventListener("click", () => {
    if (!confirmingUploadPreflight) folderInput?.click();
  });
  uploadPreflightCancel?.addEventListener("click", () => {
    if (confirmingUploadPreflight) return;
    preflightVersion += 1;
    productionInspection?.clearSelection?.();
    preflightAbortController?.abort();
    preflightAbortController = null;
    preflightFiles = [];
    activePreflight = null;
    if (fileInput) fileInput.value = "";
    if (folderInput) folderInput.value = "";
    uploadPreflightCounts?.replaceChildren();
    uploadPreflightItems?.replaceChildren();
    if (selectionLabel) selectionLabel.hidden = true;
    if (uploadPreflight) {
      uploadPreflight.hidden = true;
      uploadPreflight.removeAttribute("aria-busy");
    }
    if (uploadPreflightConfirm) uploadPreflightConfirm.disabled = true;
    if (uploadPreflightRetry) uploadPreflightRetry.hidden = true;
    uploadDrop?.classList.remove("upload-error");
    if (fileSummary) fileSummary.textContent = "Selection cleared. Previously saved uploads and receipts are unchanged.";
    fileChooser?.focus();
  });

  uploadForm?.addEventListener("submit", (event) => {
    if (!uploadPreflight) return;
    event.preventDefault();
    if (activePreflight?.selected_count) {
      confirmUploadPreflight();
    } else if (preflightFiles.length) {
      previewSelectedFiles(preflightFiles);
    } else if (fileInput?.files?.length) {
      previewSelectedFiles(fileInput.files);
    }
  });
  uploadPreflightConfirm?.addEventListener("click", confirmUploadPreflight);
  uploadPreflightRetry?.addEventListener("click", () => previewSelectedFiles(preflightFiles));
  fileInput?.addEventListener("change", () => {
    if (uploadPreflight) return previewSelectedFiles(fileInput.files);
    const files = Array.from(fileInput.files);
    const error = files.length > maximumUploadItems ? `Choose at most ${maximumUploadItems} files for a direct upload.` : "";
    fileInput.setCustomValidity(error);
    fileSummary.textContent = error || files.map(file => file.name).join(" · ");
    uploadForm.querySelector("button[type=submit]").disabled = Boolean(error);
  });
  folderInput?.addEventListener("change", () => previewSelectedFiles(folderInput.files));
  if (uploadDrop) {
    const disclosure = uploadDrop.closest(".add-discovery");
    const dropTarget = disclosure ? document : uploadDrop;
    dropTarget.addEventListener("dragover", (event) => {
      if (!event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      if (disclosure) disclosure.open = true;
      uploadDrop.classList.add("drag-active");
    });
    dropTarget.addEventListener("dragleave", (event) => {
      if (!dropTarget.contains(event.relatedTarget)) uploadDrop.classList.remove("drag-active");
    });
    dropTarget.addEventListener("drop", (event) => {
      uploadDrop.classList.remove("drag-active");
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      if (disclosure) disclosure.open = true;
      if (uploadPreflight) return previewSelectedFiles(event.dataTransfer.files);
      fileInput.files = event.dataTransfer.files;
      fileInput.dispatchEvent(new Event("change"));
    });
  }

  uploadCancel?.addEventListener("click", async () => {
    const cancelUrl = activeUpload?.cancel_url;
    uploadAbortController?.abort();
    if (!cancelUrl) return;
    try {
      const response = await fetch(cancelUrl, {
        method: "POST",
        headers: { Accept: "application/json", "X-CSRF-Token": csrfToken },
      });
      activeUpload = await readUploadJson(response);
      renderUpload(activeUpload, "Upload cancelled. Sources already queued remain in this matter.");
      clearUploadResumeState();
      clearIntakeResumeState();
    } catch (error) {
      if (uploadStatus) uploadStatus.textContent = error.message;
    }
  });

  window.addEventListener("pagehide", () => window.clearTimeout(uploadProcessingTimer));
})();
