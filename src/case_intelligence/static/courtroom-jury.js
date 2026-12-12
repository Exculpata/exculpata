// This window has no file picker, navigation, deck, document paths, or
// arbitrary text messages. Accept only verified pixels and bounded clips.
(() => {
  "use strict";
  const {check, verifyOpening} = EvidenceTree;
  const screen = document.getElementById("screen");
  const [channelName, root] = location.hash.slice(1).split(".");
  if (!/^[0-9a-f-]{36}$/.test(channelName) || !/^[0-9a-f]{64}$/.test(root)) return;
  const channel = new BroadcastChannel(channelName);
  let serial = 0;
  let keepAlive = Date.now();
  function erase() {
    serial++;
    for (const player of screen.querySelectorAll("video,audio")) {
      player.pause();
      URL.revokeObjectURL(player.src);
      player.removeAttribute("src");
      player.load();
    }
    screen.replaceChildren();
    return serial;
  }
  async function picture(row, bytes, zoom) {
    const image = await createImageBitmap(new Blob([bytes], {type:"image/png"}));
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    if (zoom) check(row.bbox);
    const [x,y,x2,y2] = (row.bbox || [0,0,1,1]).map(Number);
    const left = Math.floor(x * image.width), top = Math.floor(y * image.height);
    const width = Math.ceil(x2 * image.width) - left, height = Math.ceil(y2 * image.height) - top;
    canvas.width = zoom ? width : image.width;
    canvas.height = zoom ? height : image.height;
    ctx.drawImage(image, zoom ? -left : 0, zoom ? -top : 0);
    if (row.bbox && !zoom) {
      ctx.lineWidth = Math.max(3, image.width / 360);
      ctx.strokeStyle = "darkorange";
      ctx.strokeRect(left, top, width, height);
    }
    image.close();
    return canvas;
  }
  async function panel({row, path, bytes}, action) {
    check(bytes instanceof ArrayBuffer && ["frame", "clip"].includes(row.kind));
    await verifyOpening(root, row, path, bytes);
    const figure = document.createElement("figure");
    const stamp = document.createElement("figcaption");
    stamp.append("Exhibit ", row.sha256.slice(0,12).toUpperCase());
    if (row.kind === "frame") {
      check(action !== "play");
      stamp.append(" · Page ", row.page);
      figure.append(await picture(row,bytes,action === "zoom"));
    } else {
      check(["publish","pair","play"].includes(action) && ["audio/wav","video/mp4"].includes(row.media_type));
      stamp.append(" · ", row.start_ms, "–", row.end_ms, " ms");
      const player = document.createElement(row.media_type.startsWith("video") ? "video" : "audio");
      player.controls = action !== "play";
      player.playsInline = true;
      player.src = URL.createObjectURL(new Blob([bytes], {type:row.media_type}));
      figure.append(player);
      if (row.subtitle) {
        const subtitle = document.createElement("p");
        subtitle.textContent = row.subtitle;
        figure.append(subtitle);
      }
    }
    figure.append(stamp);
    return figure;
  }
  async function play() {
    const [primary, other] = screen.querySelectorAll("audio,video");
    check(primary && other);
    const stop = () => { primary.pause(); other.pause(); };
    for (const p of [primary, other]) {
      p.addEventListener("ended", stop);
      p.addEventListener("error", stop);
      p.addEventListener("pause", stop);
    }
    primary.addEventListener("timeupdate", () => {
      if (Math.abs(other.currentTime - primary.currentTime) > 0.08) other.currentTime = primary.currentTime;
    });
    const start = async () => Promise.all([primary.play(), other.play()]);
    try {
      await start();
    } catch {
      stop();
      // A disconnected browser can require a gesture on the second display.
      screen.addEventListener("click", () => start().catch(() => {
        erase();
        channel.postMessage("locked");
      }), {once:true});
      channel.postMessage("gesture");
      return false;
    }
    return true;
  }
  channel.onmessage = async event => {
    const {action, items} = event.data || {};
    if (action === "keepalive") { keepAlive = Date.now(); return; }
    const current = erase();
    if (action === "blank") return;
    try {
      check(["publish", "zoom", "pair", "play"].includes(action));
      check(Array.isArray(items) && items.length === (["pair","play"].includes(action) ? 2 : 1));
      const panels = await Promise.all(items.map(item => panel(item,action)));
      if (serial !== current) return;
      screen.replaceChildren(...panels);
      if (action === "play" && !await play()) return;
      if (serial === current) channel.postMessage("shown");
    } catch {
      if (serial === current) {
        erase();
        channel.postMessage("locked");
      }
    }
  };
  screen.addEventListener("dblclick", () => document.documentElement.requestFullscreen());
  window.addEventListener("pagehide", () => { erase(); channel.postMessage("closed"); channel.close(); });
  setInterval(() => { if (Date.now() - keepAlive > 6000 && screen.childElementCount) erase(); }, 1000);
  channel.postMessage("ready");
})();
