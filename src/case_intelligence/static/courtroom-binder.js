(() => {
  const {add} = BinderIntegrity;
  const verifiedURLs = new Map();
  function separated(items, separator) {
    return items.filter(Boolean).flatMap((value, i) => i ? [separator, value] : [value]);
  }
  const input = document.getElementById("exhibit-filter");
  if (input) {
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      document.querySelectorAll("[data-filter-item]").forEach((el) => {
        const label = el.textContent.toLowerCase();
        let next = -1;
        el.hidden = !Array.from(q).every(c => {
          next = label.indexOf(c, add(next,1));
          return next >= 0;
        });
      });
    });
  }
  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      document.querySelectorAll("[data-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll("[data-dossier-cat]").forEach((card) => {
        card.hidden = Boolean(tab !== "all" && card.getAttribute("data-dossier-cat") !== tab);
      });
    });
  });
  const stageBody = document.getElementById("stage-body");
  const stageTitle = document.getElementById("stage-title");
  const rawLink = document.getElementById("stage-raw-link");
  const zOut = document.getElementById("zoom-out-btn");
  const zReset = document.getElementById("zoom-reset-btn");
  const zIn = document.getElementById("zoom-in-btn");
  let zoom = 1;
  let activeImg = null;
  function setZoom(next) {
    zoom = Math.max(0.5, Math.min(3, next));
    if (activeImg) activeImg.style.scale = String(zoom);
    if (zReset) zReset.replaceChildren(Math.round(zoom * 100), "%");
  }
  if (zOut) zOut.addEventListener("click", () => setZoom(zoom - 0.25));
  if (zReset) zReset.addEventListener("click", () => setZoom(1));
  if (zIn) zIn.addEventListener("click", () => setZoom(add(zoom, 0.25)));
  function openOnStage(src, type, title) {
    if (!stageBody || !src) return;
    stageBody.replaceChildren();
    if (!verifiedURLs.has(src)) {
      stageBody.textContent = "Choose the extracted folder to load local files.";
      return;
    }
    const path = src;
    src = verifiedURLs.get(path);
    activeImg = null;
    if (stageTitle) stageTitle.textContent = title || src;
    if (rawLink) { rawLink.href = src; rawLink.download = path.split("/").pop(); rawLink.hidden = false; }
    const isImg = type.startsWith("image/");
    if (zOut) zOut.hidden = !isImg;
    if (zReset) zReset.hidden = !isImg;
    if (zIn) zIn.hidden = !isImg;
    if (isImg) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = title || "Exhibit image";
      activeImg = img;
      setZoom(1);
      stageBody.appendChild(img);
    } else if (type.startsWith("audio/")) {
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "metadata";
      audio.src = src;
      stageBody.appendChild(audio);
    } else if (type.startsWith("video/")) {
      const video = document.createElement("video");
      video.controls = true;
      video.preload = "metadata";
      video.src = src;
      stageBody.appendChild(video);
    } else if (type.includes("pdf") || type.startsWith("text/") || type.includes("json")) {
      const frame = document.createElement("iframe");
      frame.setAttribute("sandbox", "");
      frame.src = src;
      frame.title = title || "Exhibit preview";
      stageBody.appendChild(frame);
    } else {
      const msg = document.createElement("p");
      msg.className = "stage-empty";
      msg.append("Binary file (", type, "). Use Download file above to save a copy.");
      stageBody.appendChild(msg);
    }
  }
  document.addEventListener("click", (ev) => {
    const trigger = ev.target && ev.target.closest ? ev.target.closest("[data-stage-src]") : null;
    if (!trigger) return;
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    ev.preventDefault();
    const card = trigger.closest("[data-exhibit-card]");
    document.querySelectorAll("[data-exhibit-card]").forEach((c) => c.classList.remove("is-active"));
    if (card) {
      currentIdx = cards.indexOf(card);
      card.classList.add("is-active");
    }
    CourtroomConsole.select(trigger.getAttribute("data-stage-src"));
    openOnStage(
      trigger.getAttribute("data-stage-src"),
      trigger.getAttribute("data-stage-type") || "",
      trigger.getAttribute("data-stage-title") || "",
    );
  });
  const cards = Array.from(document.querySelectorAll("[data-exhibit-card]"));
  let currentIdx = -1, generation = 0;
  function selectExhibit(idx) {
    if (!cards.length) return;
    currentIdx = idx % cards.length;
    const card = cards[currentIdx];
    const btn = card.querySelector("[data-stage-src]");
    if (btn) btn.click();
  }
  const prevBtn = document.getElementById("prev-exhibit-btn");
  const nextBtn = document.getElementById("next-exhibit-btn");
  if (prevBtn) prevBtn.addEventListener("click", () => selectExhibit(currentIdx <= 0 ? cards.length - 1 : currentIdx - 1));
  if (nextBtn) nextBtn.addEventListener("click", () => selectExhibit(add(currentIdx, 1)));
  document.addEventListener("keydown", (ev) => {
    const tag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : "";
    if (document.getElementById("deck").open || tag === "input" || tag === "textarea") return;
    if (ev.key === "j") selectExhibit(add(currentIdx, 1));
    else if (ev.key === "k") selectExhibit(currentIdx <= 0 ? cards.length - 1 : currentIdx - 1);
  });
  const printBtn = document.getElementById("print-btn");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
  const byId = id => document.getElementById(id);
  const status = (target, label, state) => {
    target.replaceChildren(...label);
    target.dataset.state = state;
  };
  const create = (tag, ...text) => {
    const node = document.createElement(tag);
    node.append(...text);
    return node;
  };
  const proofState = byId("proof-state");
  const folderState = byId("folder-state");
  const present = byId("present-btn");
  const pick = byId("verify-btn");
  const picker = byId("folder");
  const root = document.querySelector('meta[name="evidence-sha256"]').content;
  const deck = byId("deck");
  const content = byId("deck-panels");
  const badges = new Map([...document.querySelectorAll("[data-member]")].map(el => [el.dataset.member, el]));
  let page = 0;
  let payload;
  let members;
  let originals;
  let slides;

  function renderPanel(p) {
    const panel = create("article");
    const original = originals.get(p.document_id);
    const asset = members.get(p.path);
    const url = verifiedURLs.get(p.path);
    panel.append(create("h3", ...separated([original.display_name, p.location], " · ")));
    const body = create("div");
    body.className = "panel-media";
    if (p.media_type === "image/png") {
      const image = create("img");
      image.alt = p.excerpt || original.display_name;
      if (p.bbox) {
        const canvas = create("canvas");
        canvas.setAttribute("aria-label", "Cited passage crop");
        image.onload = () => {
          const [x, y, right, bottom] = p.bbox.map(Number);
          const left = Math.floor(image.naturalWidth * x);
          const top = Math.floor(image.naturalHeight * y);
          canvas.width = Math.ceil(image.naturalWidth * right) - left;
          canvas.height = Math.ceil(image.naturalHeight * bottom) - top;
          canvas.getContext("2d").drawImage(image, -left, -top);
        };
        const toggle = create("button", "Show page");
        toggle.className = "btn";
        toggle.addEventListener("click", () => {
          canvas.hidden = !canvas.hidden;
          image.hidden = !image.hidden;
          toggle.textContent = canvas.hidden ? "Show crop" : "Show page";
        });
        image.hidden = true;
        body.append(canvas);
        panel.firstChild.append(toggle);
      }
      image.src = url;
      body.append(image);
    } else if (/^(audio|video)\//.test(p.media_type) && p.start_ms !== undefined) {
      const player = create(p.media_type.split("/")[0]);
      player.controls = true;
      player.src = url;
      const zero = p.trimmed ? p.start_ms : 0;
      const label = create("output");
      const update = () => {
        const current = add(zero, Math.round(player.currentTime * 1000));
        label.replaceChildren(current, " ms · source interval ", p.start_ms, "–", p.end_ms, " ms");
        if (!p.trimmed && current >= p.end_ms) player.pause();
        if (p.excerpt) panel.classList.toggle("speaking", current >= p.start_ms && current < p.end_ms);
      };
      player.addEventListener("loadedmetadata", () => {
        if (!p.trimmed) player.currentTime = p.start_ms / 1000;
        update();
      });
      player.addEventListener("timeupdate", update);
      player.addEventListener("play", () => {
        if (!p.trimmed && (player.currentTime * 1000 < p.start_ms || player.currentTime * 1000 >= p.end_ms)) {
          player.currentTime = p.start_ms / 1000;
        }
      });
      body.append(player, label);
    }
    panel.append(body);
    if (p.excerpt) panel.append(create("blockquote", p.excerpt));
    if (p.fallback) panel.append(create("p", p.fallback));
    const footer = create("footer");
    footer.append(create("strong", original.bates || "Bates unavailable", " · Version ", original.source_version_id));
    footer.append(create("code", "Original SHA-256 ", original.sha256));
    if (asset !== original) footer.append(create("code", "Derivative SHA-256 ", asset.sha256));
    panel.append(footer);
    return panel;
  }
  function draw(next) {
    page = next < 0 ? slides.length - 1 : next % slides.length;
    const slide = slides[page];
    const heading = [slide.title, slide.date_label, slide.status.replaceAll("_", " ")];
    byId("deck-title").replaceChildren(...separated(heading, " · "));
    byId("deck-position").replaceChildren(add(page, 1), " / ", slides.length);
    byId("deck-clock").textContent = slide.clock?.detail || "";
    content.querySelectorAll("audio,video").forEach(el => el.pause());
    content.replaceChildren(...slide.panels.map(renderPanel));
    content.scrollTop = 0;
  }
  present.addEventListener("click", () => {
    if (present.disabled) return;
    document.querySelectorAll("audio,video").forEach(el => el.pause());
    draw(0);
    deck.showModal();
    // A dialog itself is not allowed to request fullscreen.
    if (document.fullscreenEnabled) document.documentElement.requestFullscreen().catch(() => deck.focus());
  });
  byId("deck-back").addEventListener("click", () => draw(page - 1));
  byId("deck-forward").addEventListener("click", () => draw(add(page, 1)));
  byId("deck-close").addEventListener("click", () => deck.close());
  deck.addEventListener("close", () => {
    content.querySelectorAll("audio,video").forEach(el => el.pause());
    content.replaceChildren();
    if (document.fullscreenElement) document.exitFullscreen();
  });
  deck.addEventListener("keydown", ev => {
    if (["VIDEO", "AUDIO"].includes(ev.target.tagName)) return;
    if (["ArrowRight", "j", "PageDown"].includes(ev.key)) draw(add(page, 1));
    if (["ArrowLeft", "k", "PageUp"].includes(ev.key)) draw(page - 1);
  });

  pick.disabled = true;
  pick.addEventListener("click", () => { picker.value = ""; picker.click(); });
  function clearFiles() {
    generation++;
    Supplement.clear();
    currentIdx = -1;
    activeImg = null;
    stageTitle.textContent = "Select an exhibit, clip, or report to preview offline";
    for (const card of cards) card.classList.remove("is-active");
    present.disabled = true;
    if (deck.open) deck.close();
    for (const url of verifiedURLs.values()) URL.revokeObjectURL(url);
    verifiedURLs.clear();
    for (const link of document.querySelectorAll("[data-original]")) {
      link.removeAttribute("href");
      link.hidden = true;
    }
    document.querySelectorAll("audio,video").forEach(el => {
      el.pause();
      el.removeAttribute("src");
      el.load();
    });
    stageBody.replaceChildren();
    content.replaceChildren();
    rawLink.removeAttribute("href");
    rawLink.hidden = true;
    byId("root-hash").textContent = "";
    badges.forEach(badge => status(badge, ["Unchecked"], "pending"));
  }
  byId("trusted-root").addEventListener("input", () => {
    clearFiles();
    status(folderState, ["Files unchecked"], "pending");
    CourtroomConsole.reset("Verify the folder with the independent Merkle root");
  });
  picker.addEventListener("change", async () => {
    if (pick.disabled || !picker.files.length) return;
    CourtroomConsole.reset("Checking authenticated snapshot");
    clearFiles();
    const ticket = generation;
    pick.disabled = true;
    status(folderState, ["Checking folder…"], "pending");
    try {
      const {files, digest, manifest} = await BinderIntegrity.folder(picker.files, payload.evidence, root, (path, ok) => {
        if (ticket === generation && badges.has(path)) status(badges.get(path), [ok ? "Pass" : "Fail"], ok ? "pass" : "fail");
      });
      if (ticket !== generation) return;
      const verified = await CourtroomConsole.verify(files, manifest, payload.evidence, openOnStage);
      if (ticket !== generation) return;
      Supplement.current({...verified,files,manifest});
      for (const [path, file] of files) {
        if (members.has(path)) verifiedURLs.set(path, URL.createObjectURL(file));
      }
      for (const link of document.querySelectorAll("[data-original]")) {
        const url = verifiedURLs.get(link.dataset.original);
        if (!url) continue;
        link.href = url;
        link.download = link.dataset.original.split("/").pop();
        link.hidden = false;
      }
      status(folderState, ["Pass · ", files.size - 1, " files match the manifest"], "pass");
      byId("root-hash").replaceChildren("Manifest SHA-256 ", digest);
      loadPlayers();
      stageBody.textContent = "Choose a verified exhibit, clip or report to preview it.";
      present.disabled = !slides.length;
      if (slides.length) present.title = "Open the verified comparison and timeline deck.";
    } catch (error) {
      if (ticket !== generation) return;
      clearFiles();
      CourtroomConsole.reset(error.message, true);
      status(folderState, ["Failed · ", error.message], "fail");
    } finally {
      pick.disabled = false;
    }
  });
  async function checkEmbedded() {
    try {
      const bytes = Uint8Array.from(atob(byId("binder-data").textContent), c => c.charCodeAt(0));
      payload = JSON.parse(new TextDecoder("utf-8", {fatal:true}).decode(bytes));
      await BinderIntegrity.embedded(payload, root);
      members = new Map(payload.evidence.files.map(item => [item.path, item]));
      originals = new Map(payload.evidence.files.filter(i => i.path.startsWith("originals/")).map(i => [i.document_id, i]));
      slides = payload.evidence.deck;
      for (const proof of payload.proofs) {
        const list = byId("proof-list");
        list.append(create("code", "Root ", proof.root_sha256));
        for (const claim of proof.claims) list.append(create("p", claim.text));
        for (const receipt of proof.receipts) {
          const terms = receipt.inputs.map(i => i.receipt_id || i.value);
          list.append(create("code", receipt.receipt_id, " · ", receipt.operation, "(",
            ...separated(terms, ", "), ") = ", receipt.result, " ", receipt.unit));
        }
        for (const gap of proof.gaps) list.append(create("p", gap));
      }
      byId("proof-list").hidden = !payload.proofs.length;
      status(proofState, ["Pass · Evidence list and ", payload.proofs.length, " embedded proof(s)"], "pass");
      if (slides.length) present.title = "Verify the folder before presenting.";
      else present.title = "Save a comparison, cited timeline entry or clip to create slides.";
      pick.disabled = false;
    } catch (error) {
      status(proofState, ["Failed · ", error.message], "fail");
    }
  }
  function loadPlayers() {
    document.querySelectorAll("[data-media-src]").forEach(player => {
      const url = verifiedURLs.get(player.dataset.mediaSrc);
      if (url) player.src = url;
    });
  }
  checkEmbedded();
})();
