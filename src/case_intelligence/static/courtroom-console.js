const CourtroomConsole = (() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const {verifyFolder, verifyOpening, check} = EvidenceTree;
  const primary = byId("primary"), secondary = byId("secondary"), sync = byId("sync");
  const rootInput = byId("trusted-root"), status = byId("projection-state");
  const badge = byId("merkle-state");
  const menus = [primary,secondary];
  const choice = menu => display[menu.selectedIndex];
  const chapter = byId("chapter");
  let display = [], chapters = [], question = 0;
  let popup, channel, key, alive, timeout, ready = false, sequence = 0, root, preview;
  function controls() {
    const a = choice(primary), b = choice(secondary);
    const both = a && b && a !== b;
    const clocks = both && a.row.kind === "clip" && b.row.kind === "clip";
    byId("publish").disabled = !(ready && a);
    byId("zoom").disabled = !(ready && a?.row.bbox);
    byId("pair").disabled = !(ready && both && !clocks);
    byId("play").disabled = !(ready && clocks && sync.checked);
    sync.disabled = !clocks;
    byId("blank").disabled = !ready;
    for (const menu of menus) menu.disabled = !display.length;
    byId("launch").disabled = !popup;
  }
  function blank() {
    sequence++;
    channel?.postMessage({action:"blank"});
    status.textContent = ready ? "Display blank" : "Display offline";
  }
  function closeChannel() {
    ready = false;
    blank();
    clearInterval(alive);
    clearTimeout(timeout);
    channel?.close();
    channel = null;
    key = null;
    controls();
  }
  function reset(message, failed = false) {
    if (popup) URL.revokeObjectURL(popup);
    display = [];
    chapters = [];
    question = 0;
    root = null;
    popup = null;
    closeChannel();
    badge.dataset.state = failed ? "fail" : "pending";
    badge.replaceChildren("Locked · ", message);
    sync.checked = false;
    for (const menu of menus) menu.replaceChildren();
    byId("math").replaceChildren();
    chapter.replaceChildren();
    showQuestion();
  }
  function launch() {
    if (!popup) return;
    closeChannel();
    const name = crypto.randomUUID();
    const secret = EvidenceTree.hex(crypto.getRandomValues(new Uint8Array(32)));
    key = EvidenceTree.projectionKey(secret);
    channel = new BroadcastChannel(name);
    channel.onmessage = event => {
      switch (event.data) {
        case "ready":
          ready = true;
          clearTimeout(timeout);
          status.textContent = "Display ready · blank";
          controls();
          break;
        case "gesture": status.textContent = "Click the display to start playback"; break;
        case "shown": status.textContent = "Showing verified exhibit"; break;
        case "closed": closeChannel(); break;
        case "locked": reset("Projection rejected. Verify the folder again.", true); break;
      }
    };
    const address = new URL(popup);
    address.hash = "{name}.{root}.{key}".replace("{name}",name).replace("{root}",root).replace("{key}",secret);
    status.textContent = "Waiting for display";
    window.open(address.href, "_blank", "noopener,noreferrer,popup");
    timeout = setTimeout(() => {
      closeChannel();
      status.textContent = "No display connection. Check pop-up and local-file permissions.";
    }, 5000);
    alive = setInterval(() => {
      const current = channel;
      const beat = {action:"keepalive", nonce:Date.now()};
      key.sign(beat).then(tag => {
        if (current === channel) channel.postMessage({...beat, tag});
      }).catch(() => { if (current === channel) closeChannel(); });
    }, 1200);
  }
  async function send(action) {
    if (!ready || byId(action).disabled) return;
    blank();
    const current = sequence;
    const selected = ["pair","play"].includes(action) ? menus : [primary];
    try {
      const items = await Promise.all(selected.map(async menu => {
        const {row,path,file} = choice(menu);
        const bytes = await file.arrayBuffer();
        await verifyOpening(root,row,path,bytes);
        return {row,path,bytes};
      }));
      if (current !== sequence) return;
      const command = {action, items, nonce:current};
      const tag = await key.sign(command);
      if (current === sequence) channel.postMessage({...command, tag});
    } catch {
      if (current === sequence) reset("Selected file failed verification", true);
    }
  }
  const selectedQuestion = () => chapters[chapter.selectedIndex]?.questions[question];
  function showQuestion() {
    const q = selectedQuestion();
    chapter.disabled = !chapters.length;
    byId("admits").disabled = byId("denies").disabled = !q;
    byId("question").textContent = q?.question || (chapters.length ? "Chapter complete" : "No verified chapter selected");
    byId("question-cite").textContent = "";
    if (q) byId("question-cite").append(q.anchor.source_name, " · ", q.anchor.location);
  }
  function showAnchor() {
    const anchor = selectedQuestion()?.if_denies_or_forgets;
    if (!anchor) return;
    byId("question-cite").replaceChildren(anchor.source_name," · ",anchor.location,"\n",anchor.excerpt);
    const index = display.findIndex(({row}) => row.source === anchor.document_id &&
      (row.kind === "clip" ? row.start_ms === anchor.clip_ms?.[0] && row.end_ms === anchor.clip_ms?.[1] :
        row.page === anchor.unit_number && (!anchor.bbox || JSON.stringify(row.bbox) === JSON.stringify(anchor.bbox))));
    if (index < 0) {
      byId("question-cite").append("\nNo matching rendered interval or page. Check the original.");
      return;
    }
    primary.selectedIndex = index;
    primary.dispatchEvent(new Event("change"));
  }
  async function verify(files, manifest, evidence, show) {
    const current = sequence;
    const trusted = rootInput.value.trim().toLowerCase();
    check(/^[0-9a-f]{64}$/.test(trusted));
    const {openings, records} = await verifyFolder(files,manifest,trusted);
    const page = await files.get("jury.html").arrayBuffer();
    const viewer = evidence.files.find(f => f.path === "jury.html");
    check(EvidenceTree.hex(await EvidenceTree.digest(page)) === viewer.sha256 && current === sequence);
    const originals = new Map(evidence.files.filter(f => f.path.startsWith("originals/")).map(f => [f.document_id, f]));
    for (const {row,path} of openings) {
      const file = evidence.files.find(f => f.sha256 === row.sha256 && f.document_id === row.source &&
        (row.kind === "frame" ? f.path.startsWith("previews/") || f.path.startsWith("originals/") :
          f.path.startsWith("clips/")));
      check(file);
      const name = originals.get(row.source).display_name;
      const option = document.createElement("option");
      option.append(name, " · ");
      if (row.kind === "frame") option.append("p. ", row.page, row.bbox ? " · callout" : "");
      else option.append(row.start_ms,"–",row.end_ms," ms");
      for (const menu of menus) menu.append(option.cloneNode(true));
      display.push({row, path, file: files.get(file.path), member: file.path, name});
    }
    if (display.length > 1) secondary.selectedIndex = 1;
    for (const record of records) {
      if (!["calculation","unsat","label_gap","calibration","affine","trace","interest"].includes(record.kind)) continue;
      const details = document.createElement("details");
      const title = document.createElement("summary");
      const titles = {unsat:"Conflicting intervals", calibration:"Clock anchors", label_gap:"Provisional label gap",
        affine:"Clock drift bounds", trace:"Fund tracing", interest:"Ownership bounds"};
      title.append(record.operation || titles[record.kind], " · ", record.result || record.id);
      const body = document.createElement("pre");
      body.textContent = JSON.stringify(record, null, 2);
      details.append(title,body);
      byId("math").append(details);
    }
    for (const gap of evidence.solver_gaps) {
      const text = document.createElement("p");
      text.textContent = gap;
      byId("math").append(text);
    }
    chapters = evidence.chapters;
    for (const item of chapters) {
      const option = document.createElement("option");
      option.append(item.witness, " · ", item.topics[0], " · revision ", item.revision);
      chapter.append(option);
    }
    showQuestion();
    preview = show;
    root = trusted;
    popup = URL.createObjectURL(new Blob([page], {type:"text/html"}));
    badge.dataset.state = "pass";
    badge.replaceChildren("Root verified · ", openings.length, " presentation assets");
    controls();
    return {root:trusted,records};
  }
  byId("admits").addEventListener("click", () => {
    const next = selectedQuestion()?.if_admits;
    question = chapters[chapter.selectedIndex].questions.findIndex(q => q.step === next);
    showQuestion();
  });
  chapter.addEventListener("change", () => { question = 0; showQuestion(); });
  byId("denies").addEventListener("click", showAnchor);
  byId("launch").addEventListener("click", launch);
  byId("blank").addEventListener("click", blank);
  for (const action of ["publish","zoom","pair","play"]) byId(action).addEventListener("click", () => send(action));
  for (const menu of menus) menu.addEventListener("change", () => {
    sync.checked = false;
    controls();
    const item = choice(menu);
    if (item) preview(item.member, item.row.media_type || "image/png", item.name);
  });
  sync.addEventListener("change", controls);
  window.addEventListener("pagehide", closeChannel);
  document.addEventListener("keydown", ev => {
    if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      byId("exhibit-filter").focus();
      byId("exhibit-filter").select();
    } else if (ev.key === "Escape") blank();
  });
  function select(member) {
    const index = display.findIndex(row => row.member === member);
    primary.selectedIndex = index;
    sync.checked = false;
    controls();
  }
  return {verify,reset,select};
})();
