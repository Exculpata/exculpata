"use strict";
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const context = vm.createContext({TextEncoder, TextDecoder, crypto:crypto.webcrypto});
for (const name of ["courtroom-integrity.js","courtroom-replay.js"]) {
  vm.runInContext(fs.readFileSync(path.resolve(__dirname, "../src/case_intelligence/static", name), "utf8"),context);
}
const api = vm.runInContext("CourtroomReplay",context);
function run(records) {
  try {
    api.validate(records);
    return true;
  } catch {
    return false;
  }
}
process.stdout.write(JSON.stringify(JSON.parse(fs.readFileSync(0,"utf8")).map(run)));
