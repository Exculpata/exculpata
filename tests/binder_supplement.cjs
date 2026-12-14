"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const scripts = path.resolve(__dirname, "../src/case_intelligence/static");
const script = name => fs.readFileSync(path.resolve(scripts, name), "utf8");
const context = vm.createContext({TextEncoder, TextDecoder, crypto:crypto.webcrypto});
vm.runInContext(script("courtroom-integrity.js"), context);
const api = vm.runInContext("BinderIntegrity", context);
const hash = s => crypto.createHash("sha256").update(s).digest("hex");
const before = {exhibits:{}, calculations:{calc:hash("3")}, chapters:{arrival:hash("gate")}, gaps:{gap:hash("hole")}};
const after = structuredClone(before);
after.chapters.arrival = hash("update");
delete after.gaps.gap;
for (const id of ["2","1","10","Z","z"]) after.exhibits[id] = hash(id);
async function run() {
  const old = hash("earlier"), current = hash("later");
  const receipt = await api.supplementReceipt(before,after,old,current);
  assert(await api.verifySupplement(receipt,before,after,old,current));
  assert.equal(await api.verifySupplement(receipt,after,before,old,current),false);
  assert.equal(await api.verifySupplement(receipt,before,after,current,old),false);
  assert.equal(await api.verifySupplement(receipt,before,after),false);
  assert.equal(await api.verifySupplement({...receipt,extra:true},before,after,old,current),false);
  for (const text of ["../a","bad\n","__proto__","","constructor","A".repeat(201)]) {
    const input = {...before, exhibits:{[text]:hash("invalid")}};
    await assert.rejects(api.supplementReceipt(input,after,old,current));
  }
  const malformed = {...after,exhibits:{ok:"0".repeat(64).padEnd(65,"\n")}};
  await assert.rejects(api.supplementReceipt(before,malformed,old,current));
  const forged = structuredClone(receipt);
  forged.changes.exhibits.added.reverse();
  assert.equal(await api.verifySupplement(forged,before,after,old,current),false);
  process.stdout.write(JSON.stringify({before, after, receipt}));
}
run().catch(error => {console.error(error);process.exitCode=1;});
