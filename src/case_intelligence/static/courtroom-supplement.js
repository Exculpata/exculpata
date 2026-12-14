// Private comparison reads both selected folders. No old viewer code is executed.
const Supplement = (() => {
  "use strict";
  const {add, canonical, commitment} = BinderIntegrity;
  const {check} = EvidenceTree;
  const byId = id => document.getElementById(id);
  const compare = byId("compare-folders"), earlier = byId("previous-folder");
  const previous = byId("previous-root"), saved = byId("saved-diff");
  const status = byId("comparison-state"), report = byId("comparison-report"), save = byId("comparison-save");
  const trusted = byId("trusted-root");
  const limit = 250 * 1024 * 1024;
  const inputRoot = input => input.value.trim().toLowerCase();
  const verifier = "verify_exculpata_proof.py";
  let generation = 0, verified = null, url;

  async function read(file, expected) {
    check(file && file.size <= limit);
    const bytes = await file.arrayBuffer();
    if (expected) check(EvidenceTree.hex(await EvidenceTree.digest(bytes)) === expected);
    const raw = new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes);
    const value = JSON.parse(raw);
    check(raw === canonical(value));
    return value;
  }
  async function verify(selected, root) {
    const items = Array.from(selected);
    const manifestFile = items.find(f => /^[^/]+\/manifest\.json$/.test(f.webkitRelativePath));
    const manifest = await read(manifestFile);
    check(manifest.schema === "exculpata-courtroom-binder-v4" && manifest.matter_id &&
      ["all","cited"].includes(manifest.scope) && /^[0-9a-f]{64}$/.test(root));
    const {evidence_sha256, total_files, total_bytes, ...evidence} = manifest;
    evidence.files = evidence.files.filter(f => !["index.html","proof.json"].includes(f.path));
    const {files} = await BinderIntegrity.folder(items,evidence,evidence_sha256,() => {});
    const {records} = await EvidenceTree.verifyFolder(files,manifest,root);
    const proofs = [], answers = new Map();
    for (const entry of evidence.files) if (entry.path.startsWith("proofs/")) {
      const value = await read(files.get(entry.path),entry.sha256);
      proofs.push(value);
      answers.set(entry.path,value);
    }
    await BinderIntegrity.embedded({evidence,proofs},evidence_sha256);
    const script = evidence.files.find(f => f.path === verifier);
    check(script);
    return {manifest,records,answers,script:script.sha256};
  }
  async function inventory({manifest,records,answers}) {
    const sections = {exhibits:{},calculations:{},chapters:{},gaps:{}};
    const labels = new Map();
    async function put(section, key, item, label) {
      const rows = sections[section];
      check(typeof key === "string" && !Object.hasOwn(rows,key) && key !== "__proto__");
      rows[key] = await commitment(item);
      labels.set(JSON.stringify([section,key]), label);
    }
    async function gaps(origin, values) {
      check(Array.isArray(values));
      const counts = new Map();
      for (const item of values) {
        const hash = await commitment([origin,item]);
        const ordinal = add(counts.get(hash) || 0,1);
        counts.set(hash,ordinal);
        const key = "gap-{sha}-{n}".replace("{sha}",hash).replace("{n}",ordinal);
        await put("gaps",key,item,typeof item === "string" ? item : origin);
      }
    }
    await gaps("solver",manifest.solver_gaps);
    const omitted = manifest.omitted_proof_count;
    check(Number.isSafeInteger(omitted) && omitted >= 0);
    if (omitted) await put("gaps","answer-omissions",omitted,"Omitted answer proofs");
    for (const [i, slide] of manifest.deck.entries()) {
      const key = "deck-{n}".replace("{n}",add(i,1));
      if (Object.hasOwn(slide,"clock")) {
        const clock = slide.clock;
        const section = clock.receipt === null ? "gaps" : "calculations";
        check(clock.receipt === null || clock.receipt.operation === "seconds_between");
        await put(section,"{key}-clock".replace("{key}",key),clock,clock.detail);
      }
      for (const [j, panel] of slide.panels.entries()) {
        const id = "{key}-panel-{n}".replace("{key}",key).replace("{n}",add(j,1));
        if (panel.fallback) await put("gaps",id,panel.fallback,panel.fallback);
      }
    }
    for (const entry of manifest.files) {
      if (entry.path.startsWith("originals/")) {
        const key = entry.document_id;
        const role = Object.hasOwn(manifest.source_roles,key) ? manifest.source_roles[key] : null;
        await put("exhibits",key,[entry,role],entry.display_name);
      }
      if (entry.path.startsWith("proofs/")) {
        const match = /^proofs\/([0-9]+)\.json$/.exec(entry.path);
        check(match);
        const prefix = "answer-{n}".replace("{n}",match[1]);
        const proof = answers.get(entry.path);
        for (const receipt of proof.receipts) {
          const key = "{source}-{id}".replace("{source}",prefix).replace("{id}",() => receipt.receipt_id);
          await put("calculations",key,receipt,receipt.operation);
        }
        await gaps(prefix,proof.gaps);
      }
    }
    for (const chapter of manifest.chapters) await put("chapters",chapter.chapter_id,chapter,chapter.witness);
    for (const row of records) {
      if (row.kind === "label_gap") {
        await put("gaps",row.id,row,"{a} – {b}".replace("{a}",() => row.first).replace("{b}",() => row.last));
      } else if (["calculation","unsat","interest","trace","calibration","affine"].includes(row.kind)) {
        await put("calculations",row.id,row,row.operation || row.model || row.kind);
      }
    }
    return {sections,labels};
  }
  function reset() {
    generation++;
    if (url) URL.revokeObjectURL(url);
    url = null;
    save.hidden = true;
    save.removeAttribute("href");
    report.replaceChildren();
    status.dataset.state = "pending";
    status.textContent = "Waiting for both folders and roots.";
    compare.disabled = !verified || !earlier.files.length || !inputRoot(previous);
  }
  function display(receipt, old, next) {
    for (const [section,changes] of Object.entries(receipt.changes)) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      const count = Object.values(changes).reduce((n, values) => add(n,values.length),0);
      summary.append(section," · ",count);
      details.append(summary);
      for (const [change,keys] of Object.entries(changes)) {
        for (const key of keys) {
          const entry = document.createElement("p");
          const ref = JSON.stringify([section,key]);
          const label = next.labels.get(ref) || old.labels.get(ref) || "";
          entry.append(change," · ",label);
          const record = document.createElement("code");
          record.textContent = key;
          entry.append(record);
          details.append(entry);
        }
      }
      report.append(details);
    }
    const digest = document.createElement("code");
    digest.append("Receipt SHA-256 ",receipt.sha256);
    report.append(digest);
    url = URL.createObjectURL(new Blob([canonical(receipt)],{type:"application/json"}));
    save.href = url;
    save.hidden = false;
  }
  compare.addEventListener("click",async () => {
    reset();
    if (compare.disabled) return;
    const current = verified, ticket = generation;
    const base = inputRoot(previous), root = inputRoot(trusted), candidate = saved.files[0];
    compare.disabled = true;
    status.textContent = "Checking both complete folders and their proof records…";
    try {
      check(root === current.root && base !== root);
      const first = await verify(earlier.files,base);
      const second = await verify(current.files.values(),root);
      check(first.manifest.matter_id === second.manifest.matter_id && first.manifest.scope === second.manifest.scope &&
        first.script === second.script);
      const old = await inventory(first), next = await inventory(second);
      const receipt = candidate ? await read(candidate) :
        await BinderIntegrity.supplementReceipt(old.sections,next.sections,base,root);
      check(await BinderIntegrity.verifySupplement(receipt,old.sections,next.sections,base,root));
      check(verified === current && base === inputRoot(previous) && root === inputRoot(trusted));
      if (ticket !== generation) return;
      display(receipt,old,next);
      status.dataset.state = "pass";
      status.textContent = candidate ? "Receipt verified against both folders." : "Both folders verified. Review the changes.";
    } catch {
      if (ticket !== generation) return;
      report.replaceChildren();
      status.dataset.state = "fail";
      status.textContent = "Comparison rejected. Check the independent roots, folders, scope and saved receipt.";
    } finally {
      if (ticket === generation) compare.disabled = false;
    }
  });
  previous.addEventListener("input",reset);
  for (const input of [saved,earlier]) input.addEventListener("change",reset);
  return {
    clear() { verified = null; reset(); },
    current(value) { verified = value; reset(); }
  };
})();
