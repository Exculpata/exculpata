/* Drive the extracted synthetic loopback binder with no live server. */
"use strict";
const fs = require("node:fs");
const { join: path } = require("node:path");
const { tmpdir } = require("node:os");
const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { chromium } = require("playwright");
const [folder, root] = process.argv.slice(2);
assert.match(root, /^[0-9a-f]{64}$/);
const tmp = fs.mkdtempSync(path(tmpdir(),"synthetic-courtroom-"));
const copy = path(tmp,"binder");
fs.cpSync(folder, copy, {recursive:true});
const verify = () => spawnSync(process.env.PYTHON || "python3",
    ["-I","-S","tools/verify_exculpata_proof.py",copy,"--root",root],{timeout:30000}).status;
const read = file => fs.readFileSync(path(copy,file));
const manifest = JSON.parse(read("manifest.json"));
const exhibit = manifest.files.find(f => f.path.startsWith("originals/") && f.media_type==="application/pdf");
const receipt = manifest.files.find(f => f.path.startsWith("proofs/"));
assert(exhibit && receipt && JSON.parse(read(receipt.path)).receipts.length);
const marker = "Private counsel text 772954";
async function run() {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM || "/usr/bin/chromium"});
  try {
    const context = await browser.newContext({offline:true, serviceWorkers:"block"});
    const requests = [], errors = [];
    const url = "http://localhost/index.html";
    await context.route("**/*", route => {
      const destination = route.request().url();
      if (destination === url) return route.fulfill({body:read("index.html"), contentType:"text/html"});
      requests.push(destination);
      return route.abort();
    });
    const page = await context.newPage();
    context.on("page", window => window.on("pageerror", e => errors.push(e.message)));
    page.on("pageerror", e => errors.push(e.message));
    page.setDefaultTimeout(30000);
    await page.goto(url);
    try {
      await page.waitForSelector("#proof-state[data-state=pass]");
      assert.equal(verify(),0);
      const pick = async (key, expected) => {
        await page.fill("#trusted-root",key);
        await page.setInputFiles("#folder",copy);
        await page.waitForFunction(value => document.querySelector("#merkle-state").dataset.state === value,expected);
        assert.equal(await page.isDisabled("#launch"),expected!=="pass");
      };
      await pick("0".repeat(64),"fail");
      await pick(root,"pass");
      await page.fill("#notes", marker);
      const popup = page.waitForEvent("popup");
      await page.click("#launch");
      const jury = await popup;
      await page.waitForSelector("#publish:enabled");
      const frame = await page.locator("#primary option").allTextContents();
      await page.selectOption("#primary",{index:frame.findIndex(t => t.includes("callout"))});
      await page.click("#publish");
      await jury.waitForSelector("canvas");
      const width = await jury.locator("canvas").evaluate(node => node.width);
      await page.click("#zoom");
      await jury.waitForFunction(full => document.querySelector("canvas")?.width < full,width);
      await page.selectOption("#secondary",{index:frame.findIndex(t => t.includes(" ms"))});
      await page.click("#pair");
      await jury.waitForSelector("video");
      assert.equal(await jury.locator("canvas").count(),1);
      assert.equal(await jury.locator("video").count(),1);
      assert.equal(await jury.locator("figcaption").count(),2);
      assert(!((await jury.content()).includes(marker)));
      assert.equal(await jury.locator("textarea,a,iframe,object,input").count(),0);
      assert.equal(await jury.evaluate(() => window.opener),null);
      assert(!((await jury.content()).includes(manifest.matter_name)));
      await page.click("#blank");
      await jury.waitForSelector("canvas",{state:"detached"});
      console.log("Verified independent root, isolated pop-up, PNG callout, paired video, blanking and private sentinel exclusion.");
      for (const target of [exhibit,receipt]) {
        const file = path(copy,target.path);
        const bytes = fs.readFileSync(file);
        const index = target === receipt ? bytes.indexOf('"result":"') - (-10) : bytes.length - 1;
        assert(index > 10);
        bytes[index] ^= 1;
        fs.writeFileSync(file,bytes);
        assert.equal(verify(),1);
        await pick(root,"fail");
        assert(await page.isDisabled("#publish"));
        bytes[index] ^= 1;
        fs.writeFileSync(file,bytes);
        assert.equal(verify(),0);
        await pick(root,"pass");
      }
      assert.deepEqual(errors,[]);
      assert.deepEqual(requests,[]);
      console.log("Rejected independent one-bit changes to an original and a receipt in Python and WebCrypto. No network traffic.");
    } catch(e) {
      console.error(errors,await page.locator("#proof-state,#folder-state,#merkle-state,#projection-state").allTextContents());
      throw e;
    }
  } finally {
    await browser.close();
  }
}
run().finally(() => fs.rmSync(tmp,{recursive:true,force:true}));
