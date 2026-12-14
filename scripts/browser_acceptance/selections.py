"""File selection through native inputs, synthetic browser files and independent plan hashing."""
from browser_acceptance.runtime import Browser
import time
from pathlib import Path

def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)

def wait_until(predicate, message: str, *, seconds: float = 15.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(message)

def name_collection(driver: Browser) -> None:
    field = driver.css("[data-upload-collection-name]")
    if not field.get_attribute("value").strip():
        previous_focus = driver.switch_to.active_element
        field.send_keys("Synthetic preflight collection")
        driver.execute_script("arguments[0].focus({preventScroll:true});", previous_focus)

def select_files(input_element, files: list[Path]) -> None:
    name_collection(input_element.parent)
    input_element.send_keys("\n".join(str(path.resolve()) for path in files))

def replace_selection(driver: Browser, input_element, files: list[Path]) -> None:
    driver.execute_script("arguments[0].value = '';", input_element)
    select_files(input_element, files)

def dispatch_files(driver: Browser, picker, files, *, stamp=1700000000000):
    """Select (client name, relative path, bytes, MIME type) records in order."""
    name_collection(driver)
    driver.execute_script("""
        const [input, records, stamp] = arguments, transfer = new DataTransfer();
        records.forEach(([name, path, bytes, type], index) => {
            const file = new File([new Uint8Array(bytes)], name, {type, lastModified:stamp + index});
            Object.defineProperty(file, "webkitRelativePath", {value:path});
            transfer.items.add(file);
        });
        input.value = "";
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", {bubbles:true}));
    """, picker, [(name, path, list(body), mime) for name, path, body, mime in files], stamp)

def synthetic_selection(driver: Browser, input_element, count: int, *, long_paths=False,
                        cross_boundary_duplicate=False, file_size=1, suffix="txt", media_type="text/plain",
                        oversized_first_duplicate=False, capacity_gap=False):
    name_collection(driver)
    # Generate the large inputs in the browser so the request size is measured
    # in the native encoder and Selenium never copies their contents.
    return driver.execute_script("""
        const [input, count, long, duplicate, size, suffix, type, oversize, gap] = arguments;
        const transfer = new DataTransfer(), files = [];
        const folder = long ? "Production/" + [..."abcd"].map(x => x.repeat(180)).join("/") : "Production";
        const custom = new Map();
        if (duplicate && count > 2000) custom.set(1999, "Straße").set(2000, "STRASSE");
        if (gap) custom.set(4096, "CapacityGap").set(4097, "CAPACITYGAP");
        for (let index=0; index<count; index++) {
            const name = (custom.get(index) || "record-" + String(index).padStart(5,"0")) + "." + suffix;
            const length = oversize && index === 1999 ? 129 : gap && index === 4096 ? 2 : size;
            const file = new File(["x".repeat(length)], name, {type, lastModified:1700000000000 + index});
            const path = folder + "/" + name;
            Object.defineProperty(file, "webkitRelativePath", {value:path});
            transfer.items.add(file);
            files.push({name:file.name, relative_path:path, size:file.size, media_type:file.type});
        }
        const payload = JSON.stringify({selection_nonce:"0".repeat(32), files});
        input.value = "";
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", {bubbles:true}));
        return {count:transfer.files.length, serialized_bytes:new TextEncoder().encode(payload).byteLength};
    """, input_element, count, long_paths, cross_boundary_duplicate, file_size, suffix, media_type,
         oversized_first_duplicate, capacity_gap)

def plan_fingerprint(driver: Browser, input_element) -> str:
    fingerprint = driver.execute_async_script(
        """
        const [input, done] = arguments, limits = document.querySelector('[data-upload-form]').dataset;
        const batches = [];
        let batch = [], bytes = 0;
        for (const file of input.files) {
            if (batch.length && (batch.length >= Number(limits.maxUploadBatchItems)
                || bytes + file.size > Number(limits.maxCollectionBytes))) {
                batches.push(batch);
                batch = [];
                bytes = 0;
            }
            batch.push({name:file.name.normalize('NFC'), relative_path:(file.webkitRelativePath || file.name).normalize('NFC'),
                size:file.size, media_type:file.type.trim().toLowerCase(), last_modified:file.lastModified});
            bytes += file.size;
        }
        if (batch.length) batches.push(batch);
        const payload = new TextEncoder().encode(JSON.stringify({version:1,batches}));
        crypto.subtle.digest('SHA-256', payload).then(digest => done(
            Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2,'0')).join('')
        )).catch(error => done({error:String(error)}));
        """, input_element)
    check(isinstance(fingerprint, str) and len(fingerprint) == 64,
          'browser could not reproduce the deterministic upload-plan fingerprint')
    return fingerprint

def states(driver: Browser):
    return driver.execute_script(
        "return Array.from(document.querySelectorAll('[data-upload-preflight-items] > li'), row => row.dataset.state)")
