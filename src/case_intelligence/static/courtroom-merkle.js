// Shared by the private console and the isolated projection. Every projected
// item is independently authenticated in the receiving window.
const EvidenceTree = (() => {
  "use strict";
  const depth = 128;
  const keyBytes = depth / 8;
  const encode = text => new TextEncoder().encode(text);
  const check = value => { if (!value) throw Error("Evidence commitment mismatch"); };
  const canonical = value => JSON.stringify(value, (_, item) => {
    if (item && typeof item === "object" && !Array.isArray(item)) {
      return Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]]));
    }
    check(typeof item !== "number" || Number.isSafeInteger(item));
    return item;
  });
  const hex = bytes => {
    const digits = "0123456789abcdef";
    const codes = [];
    for (const byte of bytes) codes.push(digits.charCodeAt(byte >> 4), digits.charCodeAt(byte & 15));
    return String.fromCharCode(...codes);
  };
  const binary = hash => {
    check(typeof hash === "string" && /^[0-9a-f]{64}$/.test(hash));
    return new Uint8Array(hash.match(/../g).map(value => parseInt(value,16)));
  };
  const digest = async bytes => new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  function prefixed(prefix, ...buffers) {
    const bytes = new Uint8Array(1 - buffers.reduce((total, b) => total - b.byteLength, 0));
    bytes[0] = prefix;
    let pos = 1;
    for (const b of buffers) {
      bytes.set(b, pos);
      pos -= -b.byteLength;
    }
    return digest(bytes);
  }
  async function key(id) {
    const raw = await prefixed(2, encode(id));
    return raw.slice(0,keyBytes).reduce((n, byte) => (n << 8n) | BigInt(byte), 0n);
  }
  function mask(seed, h, pos) {
    const index = new Uint8Array(keyBytes);
    for (let i = index.length - 1; i >= 0; i--) {
      index[i] = Number(pos & 255n);
      pos >>= 8n;
    }
    return prefixed(3, seed, Uint8Array.of(h), index);
  }
  const parent = (l, r) => prefixed(1, l, r);
  const leaf = row => prefixed(0, encode(canonical(row)));
  function checkFrame(row) {
    check(Number.isSafeInteger(row.page) && row.page >= 1);
    if (row.bbox === null) return;
    check(Array.isArray(row.bbox) && row.bbox.length === 4 && row.bbox.every(
      n => typeof n === "string" && n.length <= 256 && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(n)));
    const [x, y, right, bottom] = row.bbox.map(Number);
    check(0 <= x && x < right && right <= 1 && 0 <= y && y < bottom && bottom <= 1);
  }
  async function verifyOpening(root, row, path, bytes) {
    if (row.kind === "frame") checkFrame(row);
    check(Array.isArray(path) && path.length === depth && hex(await digest(bytes)) === row.sha256);
    let node = await leaf(row);
    let pos = await key(row.id);
    for (const neighbour of path) {
      const sibling = binary(neighbour);
      node = await ((pos & 1n) ? parent(sibling,node) : parent(node,sibling));
      pos >>= 1n;
    }
    check(hex(node) === root);
  }
  async function verifyFolder(files, manifest, root) {
    const sidecar = manifest.files.at(-1);
    check(sidecar.path === "proof.json" && Object.keys(sidecar).length === 3);
    const raw = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(await files.get("proof.json").arrayBuffer());
    const proof = JSON.parse(raw);
    check(canonical(proof) === raw && Object.keys(proof).length === 4 &&
      proof.schema === "exculpata.proof.v2" && root === proof.root_sha256);
    check(proof.records.length <= 100000 && proof.records.every((row, i) =>
      typeof row.id === "string" && /^[a-zA-Z0-9_.-]{1,200}$/.test(row.id) && (!i || proof.records[i - 1].id < row.id)));
    const {total_files, total_bytes, ...core} = manifest;
    core.files = core.files.filter(entry => entry.path !== "proof.json");
    const sealed = proof.records.filter(r => r.kind === "private");
    check(sealed.length === 1 && sealed[0].id === "binder" &&
      sealed[0].sha256 === hex(await digest(encode(canonical(core)))));
    const seed = binary(proof.seed);
    const entries = await Promise.all(proof.records.map(async row => [await key(row.id), await leaf(row)]));
    let level = new Map(entries);
    check(level.size === entries.length);
    const display = proof.records.filter(r => ["frame", "clip"].includes(r.kind));
    for (const row of display) if (row.kind === "frame") checkFrame(row);
    const openings = await Promise.all(display.map(async row => ({row, pos: await key(row.id), path: []})));
    for (let h=0; h<depth; h++) {
      const node = pos => level.get(pos) || mask(seed,h,pos);
      await Promise.all(openings.map(async item => {
        item.path.push(hex(await node(item.pos ^ 1n)));
        item.pos >>= 1n;
      }));
      const parents = new Set(Array.from(level.keys(), pos => pos >> 1n));
      level = new Map(await Promise.all(Array.from(parents, async pos => {
        const [l, r] = await Promise.all([node(pos << 1n), node((pos << 1n) | 1n)]);
        return [pos, await parent(l,r)];
      })));
    }
    check(hex(level.get(0n)) === root);
    CourtroomReplay.validate(proof.records, manifest);
    return {openings, records: proof.records};
  }
  // The Merkle path authenticates the asset. A separate per-launch key
  // authenticates which assets to show, how to show them and in what order.
  function projectionKey(secret) {
    const key = crypto.subtle.importKey("raw", binary(secret), {name:"HMAC", hash:"SHA-256"},
      false, ["sign", "verify"]);
    const command = ({action, nonce, items = []}) => encode(canonical([
      action, nonce, items.map(({row}) => row.id)
    ]));
    return {
      sign: async data => crypto.subtle.sign("HMAC", await key, command(data)),
      verify: async data => crypto.subtle.verify("HMAC", await key, data.tag, command(data))
    };
  }
  return {verifyFolder, verifyOpening, digest, hex, check, projectionKey};
})();
