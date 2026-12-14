// One checkpoint namespace per matter, with the limits advertised by the server.
const createUploadPlan = ({
  uploadSessionKey, maximumUploadItems, maximumUploadBatchItems,
  maximumPreflightRequestBytes, maximumUploadSessionBytes, maximumMediaFileBytes,
  maximumUploadFileBytes, mediaLimitLabel, documentLimitLabel,
}) => {
  const securityCheckedSuffixes = new Set(["jpg", "jpeg", "png", "tif", "tiff", "eml", "csv", "tsv", "xlsx", "dat", "opt", "lfp", "dii", "zip", "tar", "gz", "bz2", "mbox", "xml", "html", "sqlite", "pptx"]);
  const requiresSecurityCheck = (name, policy = "extended") => {
    if (policy === "disabled") return false;
    if (policy === "all") return true;
    const normalized = String(name || "").toLowerCase();
    const dot = normalized.lastIndexOf(".");
    return dot >= 0 && securityCheckedSuffixes.has(normalized.slice(dot + 1));
  };
  const formatBytes = (value) => {
    if (!Number.isFinite(value) || value <= 0) return "0 B";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
    const amount = value / (1024 ** index);
    return `${amount >= 10 || index === 0 ? amount.toFixed(0) : amount.toFixed(1)} ${units[index]}`;
  };

  const preflightStateLabels = {
    valid: "Ready",
    needs_attention: "Needs attention",
    unsupported: "Unsupported",
    duplicate_candidate: "Repeated path",
    over_limit: "Over limit",
    failed: "Cannot use",
  };

  const preflightDescriptor = (file) => ({
    name: file.name,
    relative_path: file.webkitRelativePath || file.name,
    size: file.size,
    media_type: file.type,
  });

  let memoryUploadCheckpoint = null;
  const storedUploadCheckpoint = () => {
    const fingerprintPattern = /^[0-9a-f]{64}$/;
    const sessionPattern = /^upload-session-[0-9a-f]{32}$/;
    const collectionPattern = /^source-collection-[0-9a-f]{32}$/;
    if (!uploadSessionKey) return null;
    try {
      let parsed = memoryUploadCheckpoint;
      try { parsed = JSON.parse(window.localStorage.getItem(uploadSessionKey) || "null"); } catch (_error) { /* retain same-page recovery when storage is unavailable */ }
      const sessionId = String(parsed?.session_id || "");
      const collectionId = String(parsed?.collection_id || "");
      const identifiersValid = sessionPattern.test(sessionId) && collectionPattern.test(collectionId);
      if (
        parsed?.version === 3
        && fingerprintPattern.test(String(parsed.plan_fingerprint || ""))
        && identifiersValid
        && Number.isSafeInteger(parsed.batch_index)
        && parsed.batch_index >= 0
      ) {
        return {
          version: 3,
          plan_fingerprint: String(parsed.plan_fingerprint),
          session_id: sessionId,
          collection_id: collectionId,
          batch_index: parsed.batch_index,
        };
      }
      const eligibleIndexes = parsed?.eligible_indexes;
      if (
        parsed?.version === 4
        && fingerprintPattern.test(String(parsed.raw_selection_fingerprint || ""))
        && fingerprintPattern.test(String(parsed.structure_fingerprint || ""))
        && fingerprintPattern.test(String(parsed.plan_fingerprint || ""))
        && identifiersValid
        && Array.isArray(eligibleIndexes)
        && eligibleIndexes.length > 0
        && eligibleIndexes.length <= maximumUploadItems
        && eligibleIndexes.every((index, offset) => (
          Number.isSafeInteger(index)
          && index >= 0
          && index < maximumUploadItems
          && (offset === 0 || index > eligibleIndexes[offset - 1])
        ))
        && Number.isSafeInteger(parsed.batch_count)
        && parsed.batch_count > 0
        && parsed.batch_count <= maximumUploadItems
        && Number.isSafeInteger(parsed.batch_index)
        && parsed.batch_index >= 0
        && parsed.batch_index < parsed.batch_count
      ) {
        return {
          version: 4,
          raw_selection_fingerprint: String(parsed.raw_selection_fingerprint),
          structure_fingerprint: String(parsed.structure_fingerprint),
          eligible_indexes: eligibleIndexes.slice(),
          plan_fingerprint: String(parsed.plan_fingerprint),
          batch_count: parsed.batch_count,
          session_id: sessionId,
          collection_id: collectionId,
          batch_index: parsed.batch_index,
        };
      }
    } catch (_error) {
      // Untrusted browser storage cannot authorize a capacity credit.
    }
    return null;
  };

  const storedPreflightCheckpoint = () => {
    const checkpoint = storedUploadCheckpoint();
    return checkpoint || { version: 0, session_id: "", collection_id: "" };
  };

  const safeFolderDisplayPath = (relativePath, displayName, pathSafetyValidated) => {
    if (typeof relativePath !== "string" || typeof displayName !== "string") return "";
    if (pathSafetyValidated !== true) return "";
    const normalized = relativePath.normalize("NFC");
    const normalizedName = displayName.normalize("NFC");
    if (
      !normalized.includes("/")
      || normalized.startsWith("/")
      || normalized.startsWith("\\")
      || normalized.includes("\\")
      || normalized.includes(":")
    ) return "";
    const parts = normalized.split("/");
    if (parts.some((part) => !part || part === "." || part === "..")) return "";
    return parts[parts.length - 1] === normalizedName ? normalized : "";
  };

  const validatedScannerCapability = (item) => {
    const scan = item?.scan;
    const invalid = () => {
      throw new Error("The selection review returned an incomplete security check.");
    };
    if (!scan || typeof scan !== "object" || Array.isArray(scan) || typeof scan.required !== "boolean") {
      return invalid();
    }
    if ((item.state === "valid") !== (item.eligible === true)) return invalid();
    if (scan.required) {
      if (!["ready", "unavailable"].includes(scan.capability) || scan.result !== "not_run") {
        return invalid();
      }
      if (
        (item.state === "valid" && scan.capability !== "ready")
        || (item.state === "needs_attention" && scan.capability !== "unavailable")
      ) return invalid();
      return scan.capability;
    }
    if (
      scan.capability !== "not_required"
      || !["not_required", "not_run"].includes(scan.result)
      || item.state === "needs_attention"
      || (item.state === "valid" && scan.result !== "not_required")
    ) return invalid();
    return "";
  };

  const scannerSnapshotCapability = (responses) => {
    let capability = "";
    for (const response of responses) {
      if (!Array.isArray(response?.items)) continue;
      for (const item of response.items) {
        const candidate = validatedScannerCapability(item);
        if (!capability && candidate) capability = candidate;
      }
    }
    return capability;
  };

  const applyScannerSnapshot = (item, capability) => {
    const itemCapability = validatedScannerCapability(item);
    const wasDuplicateCandidate = item.state === "duplicate_candidate";
    if (!itemCapability) {
      if (!wasDuplicateCandidate) return item;
      return {
        ...item,
        state: "valid",
        eligible: true,
        duplicate: "not_evaluated",
        message: "Ready to upload. File contents will be checked after transfer.",
      };
    }
    if (!capability) {
      throw new Error("The selection review returned an incomplete security check.");
    }
    const normalized = {
      ...item,
      scan: { ...item.scan, capability, result: "not_run" },
    };
    if (!["valid", "needs_attention", "duplicate_candidate"].includes(normalized.state)) return normalized;
    if (capability === "ready") {
      normalized.state = "valid";
      normalized.eligible = true;
      normalized.duplicate = "not_evaluated";
      normalized.message = "Ready to upload. File contents will be checked after transfer.";
    } else {
      normalized.state = "needs_attention";
      normalized.eligible = false;
      normalized.message = "A security scan is required but has not run because scanning is unavailable. Retry when security checks are ready.";
    }
    return normalized;
  };

  const localPreflightFailure = (index) => ({
    index,
    display_name: `Selected file ${index + 1}`,
    state: "failed",
    eligible: false,
    supplied_type: null,
    expected_type: null,
    detected_type: null,
    size: null,
    readability: "pending_upload",
    source_version: "pending_upload",
    scan: { required: false, capability: "not_required", result: "not_run" },
    duplicate: "not_evaluated",
    message: "This selection entry is too large to review safely. Choose it again.",
  });

  const selectionNonce = () => {
    if (!window.crypto?.getRandomValues) {
      throw new Error("Selection review is unavailable in this browser.");
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  };

  const sha256Fingerprint = async (value) => {
    if (!window.crypto?.subtle || typeof TextEncoder === "undefined") return "";
    try {
      const digest = await window.crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(JSON.stringify(value)),
      );
      return Array.from(
        new Uint8Array(digest),
        (byte) => byte.toString(16).padStart(2, "0"),
      ).join("");
    } catch (_error) {
      return "";
    }
  };

  const normalizedFileBinding = (file) => ({
    name: String(file.name || "").normalize("NFC"),
    relative_path: String(file.webkitRelativePath || file.name || "").normalize("NFC"),
    size: Number(file.size),
    media_type: String(file.type || "").trim().toLowerCase(),
    last_modified: Number(file.lastModified),
  });

  const rawSelectionFingerprint = (files) => sha256Fingerprint({
    version: 1,
    files: Array.from(files, normalizedFileBinding),
  });

  const buildPreflightBatches = (files, nonce, checkpoint) => {
    const encoder = new TextEncoder();
    const context = { selection_nonce: nonce };
    if (checkpoint.session_id && checkpoint.collection_id) {
      context.checkpoint_session_id = checkpoint.session_id;
      context.checkpoint_collection_id = checkpoint.collection_id;
    }
    const serializedContext = JSON.stringify(context);
    const prefix = `${serializedContext.slice(0, -1)},"files":[`;
    const suffix = "]}";
    const emptyBytes = encoder.encode(prefix + suffix).byteLength;
    const batches = [];
    const failures = new Map();
    let entries = [];
    let bodyBytes = emptyBytes;
    const flush = () => {
      if (!entries.length) return;
      const body = `${prefix}${entries.map((entry) => entry.serialized).join(",")}${suffix}`;
      batches.push({ entries, body, bytes: encoder.encode(body).byteLength });
      entries = [];
      bodyBytes = emptyBytes;
    };
    files.forEach((file, index) => {
      const descriptor = preflightDescriptor(file);
      const serialized = JSON.stringify(descriptor);
      const descriptorBytes = encoder.encode(serialized).byteLength;
      const addition = descriptorBytes + (entries.length ? 1 : 0);
      if (
        entries.length
        && (entries.length >= maximumUploadBatchItems || bodyBytes + addition > maximumPreflightRequestBytes)
      ) {
        flush();
      }
      if (emptyBytes + descriptorBytes > maximumPreflightRequestBytes) {
        failures.set(index, localPreflightFailure(index));
        return;
      }
      entries.push({
        index,
        serialized,
        folderRelativePath: file.webkitRelativePath ? descriptor.relative_path : "",
      });
      bodyBytes += descriptorBytes + (entries.length > 1 ? 1 : 0);
    });
    flush();
    return { batches, failures };
  };

  const validatedMatterCapacity = (response) => {
    const capacity = response?.matter_capacity;
    const quota = capacity?.quota_bytes;
    const used = capacity?.used_bytes;
    const totalReserved = capacity?.total_reserved_bytes;
    const freshAvailable = capacity?.fresh_available_bytes;
    const checkpointValidated = capacity?.checkpoint_validated;
    const checkpointRemaining = capacity?.checkpoint_remaining_bytes;
    const otherReserved = capacity?.other_reserved_bytes;
    const available = capacity?.available_bytes;
    if (
      !capacity
      || typeof capacity !== "object"
      || Array.isArray(capacity)
      || capacity.version !== 2
      || !Number.isSafeInteger(quota)
      || quota <= 0
      || !Number.isSafeInteger(used)
      || used < 0
      || !Number.isSafeInteger(totalReserved)
      || totalReserved < 0
      || !Number.isSafeInteger(freshAvailable)
      || freshAvailable < 0
      || typeof checkpointValidated !== "boolean"
      || !Number.isSafeInteger(checkpointRemaining)
      || checkpointRemaining < 0
      || checkpointRemaining > totalReserved
      || !Number.isSafeInteger(otherReserved)
      || otherReserved < 0
      || !Number.isSafeInteger(available)
      || available < 0
      || freshAvailable !== Math.max(quota - used - totalReserved, 0)
      || (!checkpointValidated && checkpointRemaining !== 0)
      || otherReserved !== totalReserved - checkpointRemaining
      || available !== Math.max(quota - used - otherReserved, 0)
    ) {
      throw new Error("The selection review returned an incomplete matter-capacity check.");
    }
    return {
      available,
      checkpointRemaining,
      checkpointValidated,
      freshAvailable,
    };
  };

  const consolidatePreflight = async (files, batches, responses, failures, checkpoint) => {
    const selectedCount = files.length;
    const items = Array(selectedCount);
    const scannerCapability = scannerSnapshotCapability(responses);
    const capacitySnapshots = responses.map(validatedMatterCapacity);
    const capacity = {
      available: capacitySnapshots.length
        ? Math.min(...capacitySnapshots.map((snapshot) => snapshot.available))
        : 0,
      checkpointRemaining: capacitySnapshots.length
        ? Math.max(...capacitySnapshots.map((snapshot) => snapshot.checkpointRemaining))
        : 0,
      checkpointValidated: capacitySnapshots.length > 0
        && capacitySnapshots.every((snapshot) => snapshot.checkpointValidated),
      freshAvailable: capacitySnapshots.length
        ? Math.min(...capacitySnapshots.map((snapshot) => snapshot.freshAvailable))
        : 0,
    };
    failures.forEach((item, index) => { items[index] = item; });
    batches.forEach((batch, batchIndex) => {
      const responseItems = responses[batchIndex]?.items;
      if (!Array.isArray(responseItems) || responseItems.length !== batch.entries.length) {
        throw new Error("The selection review returned an incomplete result.");
      }
      responseItems.forEach((item, localIndex) => {
        if (!item || item.index !== localIndex) {
          throw new Error("The selection review returned files out of order.");
        }
        if (
          typeof item.path_safety_validated !== "boolean"
          || (item.path_safety_validated !== true && item.state !== "failed")
        ) {
          throw new Error("The selection review returned an incomplete path check.");
        }
        const entry = batch.entries[localIndex];
        const index = entry.index;
        const displayPath = safeFolderDisplayPath(
          entry.folderRelativePath,
          item.display_name,
          item.path_safety_validated,
        );
        const normalizedItem = { ...item, index };
        delete normalizedItem.display_path;
        const normalized = applyScannerSnapshot(normalizedItem, scannerCapability);
        if (displayPath) normalized.display_path = displayPath;
        items[index] = normalized;
      });
    });
    if (Array.from(items).some((item) => !item)) {
      throw new Error("The selection review returned an incomplete result.");
    }
    const tokens = [];
    const tokenGroups = new Map();
    const duplicateGroups = [];
    items.forEach((item, index) => {
      const token = typeof item.duplicate_token === "string"
        && /^[0-9a-f]{64}$/.test(item.duplicate_token)
        ? item.duplicate_token
        : "";
      if (["valid", "needs_attention", "duplicate_candidate", "over_limit"].includes(item.state) && !token) {
        throw new Error("The selection review returned an incomplete duplicate check.");
      }
      tokens[index] = token;
      if (token && !tokenGroups.has(token)) tokenGroups.set(token, tokenGroups.size);
      duplicateGroups[index] = token ? tokenGroups.get(token) : -1;
    });
    const [rawFingerprint, structureFingerprint] = await Promise.all([
      rawSelectionFingerprint(files),
      sha256Fingerprint({
        version: 1,
        items: items.map((item, index) => ({
          index,
          state: String(item.state || "failed"),
          eligible: item.eligible === true,
          size: Number.isSafeInteger(item.size) ? item.size : null,
          path_safety_validated: item.path_safety_validated === true,
          scan: {
            required: item.scan?.required === true,
            capability: String(item.scan?.capability || ""),
            result: String(item.scan?.result || ""),
          },
          duplicate_group: duplicateGroups[index],
        })),
      }),
    ]);
    let frozenIndexes = null;
    const checkpointStructureMatches = Boolean(
      checkpoint?.version === 4
      && rawFingerprint
      && structureFingerprint
      && checkpoint.raw_selection_fingerprint === rawFingerprint
      && checkpoint.structure_fingerprint === structureFingerprint
    );
    if (checkpointStructureMatches) {
      const candidateIndexes = checkpoint.eligible_indexes;
      if (
        candidateIndexes.some((index) => index >= selectedCount)
        || candidateIndexes.some((index) => (
          items[index]?.state !== "valid" || items[index]?.eligible !== true
        ))
      ) {
        throw new Error("The saved reviewed upload plan no longer matches this selection.");
      }
      const candidateFiles = candidateIndexes.map((index) => files[index]);
      const candidateBatches = buildUploadBatches(candidateFiles);
      const candidatePlanFingerprint = await uploadPlanFingerprint(candidateBatches);
      if (
        !candidatePlanFingerprint
        || candidatePlanFingerprint !== checkpoint.plan_fingerprint
        || candidateBatches.length !== checkpoint.batch_count
        || checkpoint.batch_index >= candidateBatches.length
      ) {
        throw new Error("The saved reviewed upload plan no longer matches this selection.");
      }
      const seenFrozenGroups = new Set();
      for (const index of candidateIndexes) {
        const group = duplicateGroups[index];
        if (group >= 0 && seenFrozenGroups.has(group)) {
          throw new Error("The saved reviewed upload plan contains a repeated path.");
        }
        if (group >= 0) seenFrozenGroups.add(group);
      }
      if (capacity.checkpointValidated) {
        const currentBatchBytes = candidateBatches[checkpoint.batch_index]
          .reduce((sum, file) => sum + Number(file.size || 0), 0);
        const laterBatchBytes = candidateBatches
          .slice(checkpoint.batch_index + 1)
          .reduce(
            (sum, batch) => sum + batch.reduce(
              (batchSum, file) => batchSum + Number(file.size || 0),
              0,
            ),
            0,
          );
        const remainingPlanBytes = capacity.checkpointRemaining + laterBatchBytes;
        if (
          !Number.isSafeInteger(currentBatchBytes)
          || !Number.isSafeInteger(laterBatchBytes)
          || !Number.isSafeInteger(remainingPlanBytes)
          || capacity.checkpointRemaining > currentBatchBytes
          || laterBatchBytes > capacity.freshAvailable
          || remainingPlanBytes > capacity.available
        ) {
          throw new Error("The saved reviewed upload plan no longer fits this matter.");
        }
        frozenIndexes = candidateIndexes;
      }
    }
    const counts = Object.fromEntries(Object.keys(preflightStateLabels).map((state) => [state, 0]));
    const eligibleIndexes = [];
    const seenTokens = new Set();
    const frozenSet = frozenIndexes ? new Set(frozenIndexes) : null;
    const frozenGroups = frozenIndexes
      ? new Set(frozenIndexes.map((index) => duplicateGroups[index]).filter((group) => group >= 0))
      : null;
    let remainingCapacity = checkpoint?.version === 4 && !frozenSet
      ? capacity.freshAvailable
      : capacity.available;
    items.forEach((item, index) => {
      const token = tokens[index];
      if (item.state === "valid" && item.eligible === true) {
        if (!Number.isSafeInteger(item.size) || item.size <= 0) {
          throw new Error("The selection review returned an incomplete matter-capacity check.");
        }
        if (frozenSet && !frozenSet.has(index)) {
          item.state = frozenGroups.has(duplicateGroups[index])
            ? "duplicate_candidate"
            : "over_limit";
          item.eligible = false;
          item.message = item.state === "duplicate_candidate"
            ? "This relative path appears more than once in the selection. Keep one copy or rename it before upload."
            : "This file remains outside the saved capacity-limited upload plan. Finish or release that plan before changing its reviewed files.";
        } else if (!frozenSet && item.size > remainingCapacity) {
          item.state = "over_limit";
          item.eligible = false;
          item.message = `This matter has ${formatBytes(remainingCapacity)} of upload capacity remaining. Remove unneeded sources or choose another matter; smaller later files may still fit.`;
        } else if (token && seenTokens.has(token)) {
          item.state = "duplicate_candidate";
          item.eligible = false;
          item.duplicate = "selection_collision";
          item.message = "This relative path appears more than once in the selection. Keep one copy or rename it before upload.";
        } else if (token) {
          seenTokens.add(token);
          if (!frozenSet) remainingCapacity -= item.size;
        }
      }
      delete item.duplicate_token;
      if (!(item.state in counts)) item.state = "failed";
      counts[item.state] += 1;
      if (item.state === "valid" && item.eligible === true) eligibleIndexes.push(index);
      else item.eligible = false;
    });
    if (
      checkpointStructureMatches
      && !frozenSet
      && (
        eligibleIndexes.length !== checkpoint.eligible_indexes.length
        || eligibleIndexes.some(
          (index, offset) => index !== checkpoint.eligible_indexes[offset],
        )
      )
    ) {
      throw new Error("The saved reviewed upload plan no longer fits this matter.");
    }
    const eligibleFiles = eligibleIndexes.map((index) => files[index]);
    const uploadPlanBatches = buildUploadBatches(eligibleFiles);
    const planFingerprint = await uploadPlanFingerprint(uploadPlanBatches);
    if (
      checkpoint?.version === 3
      && checkpoint.batch_index > 0
      && (!planFingerprint || checkpoint.plan_fingerprint !== planFingerprint)
    ) {
      throw new Error("The saved multi-batch upload cannot be safely resumed from this capacity snapshot.");
    }
    const checkpointBinding = (
      rawFingerprint
      && structureFingerprint
      && planFingerprint
      && eligibleIndexes.length > 0
      && uploadPlanBatches.length > 0
    ) ? {
        raw_selection_fingerprint: rawFingerprint,
        structure_fingerprint: structureFingerprint,
        eligible_indexes: eligibleIndexes.slice(),
        plan_fingerprint: planFingerprint,
        batch_count: uploadPlanBatches.length,
      }
      : null;
    return {
      status: eligibleIndexes.length === 0
        ? "blocked"
        : eligibleIndexes.length === selectedCount
          ? "ready"
          : "partial",
      selected_count: selectedCount,
      counts,
      eligible_indexes: eligibleIndexes,
      items,
      checkpoint_binding: checkpointBinding,
    };
  };

  const validateSelectedFiles = (files) => {
    if (!files.length) throw new Error("Choose at least one supported file.");
    if (files.length > maximumUploadItems) throw new Error(`Choose no more than ${maximumUploadItems.toLocaleString()} items in one collection.`);
    const paths = new Set();
    let total = 0;
    files.forEach((file) => {
      const path = file.webkitRelativePath || file.name;
      const suffix = file.name.toLocaleLowerCase().split(".").pop();
      const mediaSuffixes = ["wav", "mp3", "m4a", "ogg", "opus", "mp4", "mov", "webm", "mkv"];
      const reviewSuffixes = ["pdf", "docx", "txt", "jpg", "jpeg", "png", "tif", "tiff", "eml", "csv", "tsv", "xlsx", "dat", "opt", "lfp", "dii", "zip", "tar", "gz", "bz2", "mbox", "xml", "html", "sqlite", "pptx"];
      if (![...reviewSuffixes, ...mediaSuffixes].includes(suffix)) throw new Error(`${file.name} is not a supported review source.`);
      if (!file.size) throw new Error(`${file.name} is empty.`);
      const maximum = mediaSuffixes.includes(suffix) ? maximumMediaFileBytes : maximumUploadFileBytes;
      if (file.size > maximum) throw new Error(`${file.name} is larger than ${mediaSuffixes.includes(suffix) ? mediaLimitLabel : documentLimitLabel}.`);
      const key = path.toLocaleLowerCase();
      if (paths.has(key)) throw new Error(`The selected records contain ${path} twice.`);
      paths.add(key);
      total += file.size;
    });
    return total;
  };

  const buildUploadBatches = (files) => {
    const batches = [];
    let batch = [];
    let batchBytes = 0;
    files.forEach((file) => {
      if (
        batch.length
        && (batch.length >= maximumUploadBatchItems || batchBytes + file.size > maximumUploadSessionBytes)
      ) {
        batches.push(batch);
        batch = [];
        batchBytes = 0;
      }
      batch.push(file);
      batchBytes += file.size;
    });
    if (batch.length) batches.push(batch);
    return batches;
  };

  const clearUploadResumeState = () => {
    memoryUploadCheckpoint = null;
    if (!uploadSessionKey) return;
    try { window.localStorage.removeItem(uploadSessionKey); } catch (_error) { /* no-op */ }
  };

  const uploadPlanFingerprint = async (batches) => {
    const plan = batches.map((batch) => batch.map(normalizedFileBinding));
    return sha256Fingerprint({ version: 1, batches: plan });
  };

  const readUploadResumeState = (planFingerprint, batchCount, checkpointBinding) => {
    const empty = { version: 0, session_id: "", collection_id: "", batch_index: 0, stale: false };
    if (!uploadSessionKey) return empty;
    const parsed = storedUploadCheckpoint();
    if (parsed?.version === 3) {
      return {
        ...parsed,
        stale: (
          !planFingerprint
          || parsed.plan_fingerprint !== planFingerprint
          || parsed.batch_index >= batchCount
        ),
      };
    }
    if (parsed?.version === 4) {
      const bindingMatches = (
        checkpointBinding
        && parsed.raw_selection_fingerprint === checkpointBinding.raw_selection_fingerprint
        && parsed.structure_fingerprint === checkpointBinding.structure_fingerprint
        && parsed.plan_fingerprint === checkpointBinding.plan_fingerprint
        && parsed.batch_count === checkpointBinding.batch_count
        && parsed.eligible_indexes.length === checkpointBinding.eligible_indexes.length
        && parsed.eligible_indexes.every(
          (index, offset) => index === checkpointBinding.eligible_indexes[offset],
        )
      );
      return {
        ...parsed,
        stale: (
          !bindingMatches
          || !planFingerprint
          || parsed.plan_fingerprint !== planFingerprint
          || parsed.batch_count !== batchCount
          || parsed.batch_index >= batchCount
        ),
      };
    }
    clearUploadResumeState();
    return empty;
  };

  const writeUploadResumeState = (
    planFingerprint,
    sessionId,
    collectionId,
    batchIndex,
    batchCount,
    checkpointBinding,
  ) => {
    if (!uploadSessionKey || !planFingerprint) return;
    if (
      !/^upload-session-[0-9a-f]{32}$/.test(sessionId)
      || !/^source-collection-[0-9a-f]{32}$/.test(collectionId)
      || !Number.isSafeInteger(batchIndex)
      || batchIndex < 0
    ) {
      clearUploadResumeState();
      return;
    }
    try {
      const shared = {
        plan_fingerprint: planFingerprint,
        session_id: sessionId,
        collection_id: collectionId,
        batch_index: batchIndex,
      };
      const value = (
        checkpointBinding
        && checkpointBinding.plan_fingerprint === planFingerprint
        && checkpointBinding.batch_count === batchCount
      ) ? {
          version: 4,
          raw_selection_fingerprint: checkpointBinding.raw_selection_fingerprint,
          structure_fingerprint: checkpointBinding.structure_fingerprint,
          eligible_indexes: checkpointBinding.eligible_indexes.slice(),
          batch_count: batchCount,
          ...shared,
        }
        : { version: 3, ...shared };
      memoryUploadCheckpoint = value;
      window.localStorage.setItem(uploadSessionKey, JSON.stringify(value));
    } catch (_error) { /* no-op */ }
  };

  return Object.freeze({
    requiresSecurityCheck, validateSelectedFiles, preflightStateLabels, formatBytes,
    storedPreflightCheckpoint, buildPreflightBatches, selectionNonce, consolidatePreflight,
    clearUploadResumeState, rawSelectionFingerprint, sha256Fingerprint, preflightDescriptor,
    buildUploadBatches, uploadPlanFingerprint, readUploadResumeState, writeUploadResumeState,
  });
};
