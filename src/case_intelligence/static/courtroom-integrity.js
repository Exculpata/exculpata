// An extracted binder runs from file: and cannot fetch sibling files.
// Hash their actual bytes after the reviewer grants read access with the folder picker.
const BinderIntegrity = (() => {
  "use strict";
  const encode = text => new TextEncoder().encode(text);
  const digest = async bytes => new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  function hex(bytes) {
    const digits = "0123456789abcdef";
    const codes = [];
    for (const byte of bytes) codes.push(digits.charCodeAt(byte >> 4), digits.charCodeAt(byte & 15));
    return String.fromCharCode(...codes);
  }
  // Subtraction has purely numeric semantics for both Number and BigInt.
  // Keep arithmetic separate from string construction, including malformed input.
  function add(a, b) {
    check(typeof a === typeof b && ["number", "bigint"].includes(typeof a), "Invalid operand");
    return a - (-b);
  }
  const hash = async bytes => hex(await digest(bytes));
  function check(ok, message) {
    if (!ok) throw Error(message);
  }
  function canonical(value) {
    return JSON.stringify(value, (_, item) => {
      if (item && typeof item === "object" && !Array.isArray(item)) {
        return Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]]));
      }
      check(typeof item !== "number" || Number.isSafeInteger(item), "Unsafe number");
      return item;
    });
  }
  async function proofRoot(proof) {
    let chain = new Uint8Array(32);
    for (const key of Object.keys(proof).sort()) {
      if (key === "root_sha256") continue;
      const payload = encode(canonical([key, proof[key]]));
      const step = new Uint8Array(add(32, payload.length));
      step.set(chain);
      step.set(payload, 32);
      chain = await digest(step);
    }
    return hex(chain);
  }

  // Fixed decimal values are represented by a signed integer and a power-of-ten scale.
  // Division and averages stay rational until final half-up rounding.
  function decimal(raw) {
    let text = String(raw).replace(/\s/g, "");
    if (text.startsWith("(") && text.endsWith(")")) text = text.slice(0, -1).replace("(", "-");
    text = text.replace(/[$€£,%]/g, "");
    const m = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(text);
    check(m && (m[2] || m[3]) && text.length <= 256, "Invalid decimal");
    const scale = (m[3] || "").length - Number(m[4] || 0);
    check(Math.abs(scale) <= 512, "Scale out of range");
    const n = BigInt(text.split(/e/i)[0].replace(".", ""));
    return [n * 10n ** BigInt(Math.max(0, -scale)), 10n ** BigInt(Math.max(0, scale))];
  }
  function time(raw, dateOnly) {
    const text = String(raw).trim();
    const clock = /^(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?:\.(\d{1,6}))?$/.exec(text);
    if (clock && !dateOnly) {
      const seconds = clock.slice(1, 4).filter(Boolean).reduce((s, part) => add(s * 60n, BigInt(part)), 0n);
      return [add(seconds * 1000000n, BigInt((clock[4] || "").padEnd(6, "0"))), "media"];
    }
    const m = /^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.(\d{1,6}))?(Z|[+-]\d\d:?\d\d)?)?$/i.exec(text);
    check(m && Boolean(m[4]) !== dateOnly, "Ambiguous time");
    const year = Number(m[1]), month = Number(m[2]), day = Number(m[3]);
    const utcDate = new Date(0);
    utcDate.setUTCFullYear(year, month - 1, day);
    check(year >= 1 && month >= 1 && month <= 12 && day >= 1 && day <= 31 &&
      utcDate.getUTCFullYear() === year && utcDate.getUTCMonth() === month - 1 &&
      utcDate.getUTCDate() === day, "Invalid date");
    let clockPart = "00:00";
    if (m[4]) {
      const hour = Number(m[4]), minute = Number(m[5]), second = Number(m[6] || "0");
      check(hour <= 23 && minute <= 59 && second <= 59, "Invalid time");
      clockPart = "{hh}:{mm}:{ss}".replace("{hh}", m[4]).replace("{mm}", m[5]).replace("{ss}", m[6] || "00");
    }
    let offsetPart = "Z";
    if (m[8]) {
      const rawZone = m[8].toUpperCase();
      if (rawZone !== "Z") {
        const compact = rawZone.replace(":", "");
        const oh = Number(compact.slice(1, 3)), om = Number(compact.slice(3, 5));
        check(oh <= 23 && om <= 59 && compact !== "-0000", "Invalid offset");
        offsetPart = "{sign}{hh}:{mm}".replace("{sign}", compact[0])
          .replace("{hh}", compact.slice(1, 3)).replace("{mm}", compact.slice(3, 5));
      }
    }
    const datePart = "{y}-{mo}-{d}".replace("{y}", m[1]).replace("{mo}", m[2]).replace("{d}", m[3]);
    // A pair of unzoned wall readings uses the same arithmetic origin. Never use the host timezone.
    const iso = "{date}T{time}{offset}".replace("{date}", datePart)
      .replace("{time}", clockPart).replace("{offset}", offsetPart);
    const ms = Date.parse(iso);
    check(Number.isSafeInteger(ms), "Invalid timestamp");
    return [add(BigInt(ms) * 1000n, BigInt((m[7] || "").padEnd(6, "0"))), m[8] ? "offset" : "local"];
  }
  function calculation(receipt) {
    const {operation: op, result, precision, inputs} = receipt;
    check(inputs.length && inputs.length <= 5000 && Number.isInteger(precision) &&
      precision >= -1 && precision <= 12, "Invalid receipt");
    let numerator, divisor;
    if (["minutes_between", "days_between", "seconds_between"].includes(op)) {
      const [a, b] = inputs.map(i => time(i.value, op === "days_between"));
      check(inputs.length === 2 && a[1] === b[1], "Incompatible clocks");
      numerator = b[0] - a[0];
      divisor = 1000000n * (op === "days_between" ? 86400n : op === "minutes_between" ? 60n : 1n);
    } else {
      const values = inputs.map(i => decimal(i.value));
      divisor = values.reduce((max, [, d]) => d > max ? d : max, 1n);
      const nums = values.map(([n, d]) => n * (divisor / d));
      const sum = nums.reduce(add, 0n);
      switch (op) {
        case "sum": case "count": case "running_balance": case "reference_audit": numerator = sum; break;
        case "negate": check(nums.length === 1, "Invalid negation"); numerator = -nums[0]; break;
        case "subtract": check(nums.length > 1, "Incomplete difference"); numerator = nums[0] * 2n - sum; break;
        case "avg": numerator = sum; divisor *= BigInt(nums.length); break;
        case "min": numerator = nums.reduce((a, b) => a < b ? a : b); break;
        case "max": numerator = nums.reduce((a, b) => a > b ? a : b); break;
        case "multiply":
          check(nums.length >= 2 && nums.length <= 50, "Invalid product");
          numerator = nums.reduce((a, b) => a * b);
          divisor **= BigInt(nums.length);
          break;
        case "divide": case "percent":
          check(nums.length === 2 && nums[1] !== 0n, "Invalid denominator");
          numerator = nums[0] * (op === "percent" ? 100n : 1n);
          divisor = nums[1];
          break;
        default: throw Error("Unsupported operation");
      }
    }
    const [actual, scale] = decimal(result);
    if (precision === -1) return numerator * scale === actual * divisor;
    const factor = 10n ** BigInt(precision);
    const abs = n => n < 0n ? -n : n;
    const sign = (numerator < 0n) !== (divisor < 0n) ? -1n : 1n;
    const rounded = add(abs(numerator) * factor * 2n, abs(divisor)) / (2n * abs(divisor));
    return rounded * sign * scale === actual * factor;
  }

  function production(receipt, inventory) {
    const counts = new Map([
      ["total_sources", inventory.length],
      ["recorded_pdf_pages", 0],
      ["unavailable_count", 0],
    ]);
    const media = new Map();
    for (const row of inventory) {
      media.set(row.media_type, add(media.get(row.media_type) || 0, 1));
      if (row.media_type === "application/pdf") {
        counts.set("recorded_pdf_pages", add(counts.get("recorded_pdf_pages"), row.page_count));
      }
      if (row.status !== "ready") counts.set("unavailable_count", add(counts.get("unavailable_count"), 1));
    }
    const facts = receipt.inputs.filter(item => item.label.startsWith("bates_fact:"));
    for (const input of receipt.inputs) {
      if (input.label.startsWith("media:")) {
        const type = input.label.slice("media:".length);
        if (!media.has(type) || input.value !== String(media.get(type))) return false;
      } else if (counts.has(input.label)) {
        if (input.value !== String(counts.get(input.label))) return false;
      } else if (["bates_missing", "bates_possible"].includes(input.label)) {
        // The retained rows may cover only part of a large production. The full
        // native load-file replay belongs to the standalone Python verifier.
        const prefix = input.label === "bates_missing" ? "Missing Bates " : "Possible missing Bates ";
        const displayed = facts.filter(fact => fact.value.startsWith(prefix)).length;
        if (!/^\d+$/.test(input.value) || Number(input.value) < displayed) return false;
      } else if (!/^bates_fact:\d+$/.test(input.label) || !input.value) return false;
    }
    return receipt.result === String(inventory.length);
  }
  async function verifySpans(proof) {
    const seen = new Map();
    const coverage = {bound:[], partial:[], unsearched:[], unreadable:[]};
    for (const span of proof.spans) {
      check(await hash(encode(span.excerpt)) === span.excerpt_digest, "Passage digest changed");
      const fields = [proof.matter_id, span.document_id, span.source_version_id, span.chunk_id];
      if (span.evidence_kind === "transcript") {
        fields.unshift("case-intelligence-transcript-support-v2");
        fields.push(span.line_start ?? "", span.line_end ?? "");
      } else {
        fields.unshift("case-intelligence-support-v1");
        fields.push(span.chunk_id.startsWith("img-p") ? span.original_sha256 : span.excerpt_digest);
      }
      const parts = fields.flatMap((field, i) => i ? ["\0", String(field)] : [String(field)]);
      const token = await hash(await new Blob(parts).arrayBuffer());
      check(token.slice(0, 40) === span.support_token, "Citation token changed");
      if (!seen.has(span.document_id)) seen.set(span.document_id, new Set());
      seen.get(span.document_id).add(span.chunk_id);
    }
    for (const row of proof.inventory) {
      const key = row.document_id;
      const chunks = seen.get(key);
      if (row.status !== "ready") coverage.unreadable.push(key);
      else if (!chunks) coverage.unsearched.push(key);
      else {
        coverage.bound.push(key);
        if (chunks.size < row.units || [...chunks].some(c => !c.startsWith("chunk-")) ||
          row.media_type === "message/rfc822") coverage.partial.push(key);
      }
    }
    check(canonical(coverage) === canonical(proof.coverage), "Coverage changed");
  }
  async function proofCheck(proof, entry, matterId, originals) {
    check(proof.schema === "exculpata.proof.v1" && proof.matter_id === matterId &&
      proof.root_sha256 === entry.root_sha256 && await proofRoot(proof) === entry.root_sha256 &&
      await hash(encode(canonical(proof))) === entry.sha256, "Broken proof chain");
    for (const source of [...proof.inventory, ...proof.spans]) {
      const original = originals.get(source.document_id);
      check(original && source.source_version_id === original.source_version_id &&
        original.sha256 === source.original_sha256, "Original binding changed");
    }
    await verifySpans(proof);
    const receipts = new Map();
    const validSpan = n => Number.isInteger(n) && n >= 0 && n < proof.spans.length;
    for (const receipt of proof.receipts) {
      check(receipt.receipt_id && !receipts.has(receipt.receipt_id), "Duplicate receipt");
      for (const input of receipt.inputs) {
        if (input.receipt_id) {
          check(!input.spans.length && receipts.has(input.receipt_id) &&
            receipts.get(input.receipt_id) === input.value, "Receipt dependency changed");
        } else {
          const emptyAudit = receipt.operation === "reference_audit" && receipt.inputs[0].value === "0";
          check((emptyAudit || input.spans.length) && input.spans.every(validSpan), "Missing receipt citation");
        }
      }
      const ok = receipt.operation === "production_summary" ? production(receipt, proof.inventory) : calculation(receipt);
      check(ok, "Arithmetic mismatch");
      receipts.set(receipt.receipt_id, receipt.result);
    }
    for (const claim of proof.claims) {
      check(claim.spans.length && claim.spans.every(validSpan) &&
        claim.calculation_ids.every(id => receipts.has(id)), "Unbound finding");
    }
  }
  async function embedded({evidence, proofs}, root) {
    check(await hash(encode(canonical(evidence))) === root, "Embedded evidence list changed");
    const originals = new Map(evidence.files.filter(i => i.path.startsWith("originals/")).map(i => [i.document_id, i]));
    check(originals.size === evidence.files.filter(i => i.path.startsWith("originals/")).length,
      "Duplicate original identifier");
    const entries = evidence.files.filter(i => i.path.startsWith("proofs/"));
    check(proofs.length === entries.length && proofs.length === evidence.proof_count, "Missing proof");
    for (let i = 0; i < proofs.length; i++) await proofCheck(proofs[i], entries[i], evidence.matter_id, originals);
    for (const slide of evidence.deck) {
      if (slide.clock?.receipt) check(calculation(slide.clock.receipt), "Clock mismatch");
    }
  }
  async function folder(selected, evidence, root, report) {
    const files = new Map();
    for (const file of selected) {
      const path = file.webkitRelativePath.replace(/^[^/]*\//, "");
      check(path && files.size < 65534 && !files.has(path) && !/[\\:\p{Cc}\p{Cf}]/u.test(path)
        && path.split("/").every(k => k && k !== "." && k !== ".."), "Unsafe or duplicate file");
      files.set(path, file);
    }
    const manifest = files.get("manifest.json");
    check(manifest && manifest.size <= 250 * 1024 * 1024, "Choose the extracted binder folder");
    const bytes = await manifest.arrayBuffer();
    const text = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(bytes);
    const data = JSON.parse(text);
    const {evidence_sha256, total_files, total_bytes, ...rest} = data;
    rest.files = rest.files.filter(f => !["index.html", "proof.json"].includes(f.path));
    check(canonical(data) === text && evidence_sha256 === root &&
      canonical(rest) === canonical(evidence), "Folder manifest differs from this binder");
    check(total_files === data.files.length && files.size - 1 === total_files &&
      new Set(data.files.map(i => i.path)).size === total_files && total_files - 2 === evidence.files.length,
      "Missing, extra or duplicate file");
    let total = 0;
    for (const entry of data.files) {
      const file = files.get(entry.path);
      total = add(total, entry.bytes);
      check(add(total, manifest.size) <= 250 * 1024 * 1024, "Oversized binder");
      const ok = file && file.size === entry.bytes && await hash(await file.arrayBuffer()) === entry.sha256;
      report(entry.path, ok);
      check(ok, "Missing or altered file • {path}".replace("{path}", () => entry.path));
    }
    check(total === total_bytes, "Size mismatch");
    return {files, digest: await hash(bytes), manifest:data};
  }
  const sections = ["exhibits","calculations","chapters","gaps"];
  const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const commitment = value => hash(encode(canonical(value)));
  function object(value) {
    check(value !== null && typeof value === "object" && !Array.isArray(value), "Expected a record");
    return Object.keys(value);
  }
  function inventoryPairs(inventory) {
    const names = object(inventory);
    check(names.length === sections.length && names.every(s => sections.includes(s)), "Unexpected section");
    // Encode map keys as sorted pairs. JavaScript otherwise reorders integer-looking IDs.
    return sections.map(section => {
      const items = inventory[section];
      const keys = object(items);
      check(keys.length <= 100000, "Oversized inventory");
      return [section, keys.sort().map(key => {
        check(/^[a-zA-Z0-9_.-]{1,200}$/.test(key) && !["__proto__","prototype","constructor"].includes(key)
          && validDigest(items[key]), "Invalid inventory record");
        return [key, items[key]];
      })];
    });
  }
  async function supplementReceipt(before, after, previousRoot, root) {
    const left = inventoryPairs(before), right = inventoryPairs(after);
    const changes = Object.create(null);
    for (const section of sections) {
      const old = before[section], current = after[section];
      const a = Object.keys(old).sort(), b = Object.keys(current).sort();
      changes[section] = {
        added:b.filter(key => !Object.hasOwn(old,key)),
        removed:a.filter(key => !Object.hasOwn(current,key)),
        changed:a.filter(key => Object.hasOwn(current,key) && old[key] !== current[key])
      };
    }
    const receipt = {schema:"exculpata.binder-supplement.v1-to-v2", changes,
      previous_sha256:await commitment(left), current_sha256:await commitment(right)};
    if (previousRoot !== undefined || root !== undefined) {
      check(validDigest(previousRoot) && validDigest(root) && previousRoot !== root, "Use two independent roots");
      receipt.previous_root = previousRoot;
      receipt.root = root;
    }
    receipt.sha256 = await commitment(receipt);
    return receipt;
  }
  async function verifySupplement(receipt, before, after, previousRoot, root) {
    try {
      const expected = await supplementReceipt(before,after,previousRoot,root);
      return canonical(expected) === canonical(receipt);
    } catch { return false; }
  }
  return {embedded, folder, calculation, add, commitment, canonical, verifySupplement, supplementReceipt};
})();
