/* Replay a pair of synthetic exports in an offline Chromium context and a trusted interpreter.
   The input folders are read-only. All faults target private temporary copies. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {tmpdir} = require("node:os");
const {join:path,resolve} = require("node:path");
const {spawnSync} = require("node:child_process");
const {chromium} = require("playwright");
const [first, base, second, root] = process.argv.slice(2);
assert.match(base,/^[0-9a-f]{64}$/);
assert.match(root,/^[0-9a-f]{64}$/);
const folder = fs.mkdtempSync(path(tmpdir(),"synthetic-supplement-"));
const older = path(folder,"first"), newer = path(folder,"second");
const receipt = path(folder,"changes.json");
const verifier = resolve(__dirname,"../tools/verify_exculpata_proof.py");
const requests = [], errors = [], cases = [];
function verify(old, key) {
  const result = spawnSync(process.env.PYTHON || "python3",
    ["-I","-S",verifier,newer,"--root",key,"--previous",older,"--previous-root",old,"--diff",receipt],
    {timeout:30000});
  if (result.error) throw result.error;
  assert([0,1].includes(result.status));
  return result.status ? "fail" : "pass";
}
async function run() {
  fs.cpSync(first,older,{recursive:true});
  fs.cpSync(second,newer,{recursive:true});
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM || "/usr/bin/chromium"});
  try {
    const context = await browser.newContext({offline:true, serviceWorkers:"block",acceptDownloads:true});
    const index = "http://localhost/index.html";
    let served = false;
    await context.route("**/*", route => {
      const req = route.request();
      if (!served && req.isNavigationRequest() && req.url() === index) {
        served = true;
        return route.fulfill({body:fs.readFileSync(path(newer,"index.html")),contentType:"text/html"});
      }
      requests.push(req.url());
      return route.abort();
    });
    const page = await context.newPage();
    page.on("pageerror",error => errors.push(error.message));
    page.setDefaultTimeout(30000);
    await page.goto(index);
    assert(served);
    try {
      await page.waitForSelector("#proof-state[data-state=pass]");
      async function current(key, expected) {
        await page.fill("#trusted-root",key);
        await page.setInputFiles("#folder",newer);
        await page.waitForSelector("#verify-btn:enabled");
        assert.equal(await page.locator("#merkle-state").getAttribute("data-state"),expected);
        assert.equal(await page.locator("#stage-body :is(iframe,audio,video,img),.is-active[data-exhibit-card]").count(),0);
        assert(await page.isHidden("#stage-raw-link"));
        if (expected === "fail") {
          assert.equal(verify(base,key),expected);
          assert(await page.isDisabled("#compare-folders"));
          assert(await page.isHidden("#comparison-save"));
        }
      }
      async function compare(label,expected,old=base,checkSaved=true) {
        assert.equal(verify(old,root),expected,label);
        await page.fill("#previous-root",old);
        await page.setInputFiles("#previous-folder",older);
        await page.setInputFiles("#saved-diff",checkSaved ? receipt : []);
        await page.click("#compare-folders");
        await page.waitForSelector("#comparison-state:is([data-state=pass],[data-state=fail])");
        const actual = await page.locator("#comparison-state").getAttribute("data-state");
        assert.equal(actual,expected,label);
        assert.equal(await page.isHidden("#comparison-save"),expected==="fail");
        if (actual === "fail") assert.equal(await page.textContent("#comparison-report"),"");
        else {
          const pending = page.waitForEvent("download");
          await page.click("#comparison-save");
          const received = await pending;
          assert.deepEqual(fs.readFileSync(await received.path()),fs.readFileSync(receipt));
        }
        cases.push(label);
      }
      await current("0".repeat(64),"fail");
      cases.push("current root");
      await current(root,"pass");
      await compare("independent calculation","pass",base,false);
      await compare("saved canonical receipt","pass");
      await compare("earlier root","fail","1".repeat(64));
      await compare("same root","fail",root);
      const past = JSON.parse(fs.readFileSync(path(older,"manifest.json")));
      const oldExhibit = past.files.find(entry => entry.path.startsWith("originals/"));
      const targets = [
        ["earlier original",path(older,oldExhibit.path)],
        ["earlier sidecar",path(older,"proof.json")],
        ["earlier manifest",path(older,"manifest.json")],
        ["earlier verifier",path(older,"verify_exculpata_proof.py")],
        ["receipt bit",receipt],
      ];
      for (const [name,target] of targets) {
        const raw = fs.readFileSync(target), changed = Buffer.from(raw);
        changed[Math.floor(changed.length/2)] ^= 1;
        fs.writeFileSync(target,changed);
        try { await compare(name,"fail"); }
        finally { fs.writeFileSync(target,raw); }
      }
      const raw = fs.readFileSync(receipt);
      fs.writeFileSync(receipt, raw.subarray(0,-1));
      await compare("receipt truncation","fail");
      fs.writeFileSync(receipt,raw);
      const other = JSON.parse(raw);
      other.changes.exhibits.added.reverse();
      fs.writeFileSync(receipt,JSON.stringify(other));
      await compare("reordered exhibits","fail");
      fs.writeFileSync(receipt,raw);
      const target = path(newer,"proof.json"), source = fs.readFileSync(target);
      fs.writeFileSync(target,source.subarray(0,-1));
      await current(root,"fail");
      cases.push("later proof truncation");
      fs.writeFileSync(target,source);
      await current(root,"pass");
      await compare("recovery","pass");
      await page.fill("#trusted-root","");
      assert(await page.isHidden("#comparison-save"));
      assert.equal(await page.textContent("#comparison-report"),"");
      assert.deepEqual(errors,[]);
      assert.deepEqual(requests,[]);
      console.log(JSON.stringify({passed:true,agreement:cases.length,cases,requests:requests.length,
        receipt:JSON.parse(raw).sha256,previous_root:base,root}));
    } catch (error) {
      console.error(errors,await page.locator("#proof-state,#folder-state,#merkle-state,#comparison-state").allTextContents());
      throw error;
    }
  } finally { await browser.close(); }
}
run().catch(error => {console.error(error);process.exitCode=1;})
  .finally(() => fs.rmSync(folder,{recursive:true,force:true}));
