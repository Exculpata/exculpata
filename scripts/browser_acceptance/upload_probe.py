"""Browser-side fault injection for the synthetic upload journey only.

Use the app's real fetch except for the selected failure, and hold writes until
navigation or cancellation so the checkpoint under inspection stays observable.
"""
import json
from selenium.webdriver.support.ui import WebDriverWait
from .runtime import Browser

CONFIRM, PANEL = "[data-upload-preflight-confirm]", "[data-upload-preflight]"
FILES, ITEMS = "[data-file-input]", "[data-upload-preflight-items] > li"
STATE, COUNTS = "[data-upload-preflight-state]", "[data-upload-preflight-counts]"

class UploadProbe:
    def __init__(self, driver: Browser):
        self.driver = driver

    def observe(self, scenario, session=None, collection=None, fault=""):
        self.driver.execute_script("""
            const [scenario, session, collection, fault] = arguments;
            if (window.uploadProbe) throw new Error("Previous upload probe still active");
            const probe = window.uploadProbe = {
              send: window.fetch, events: [], bodies: [], requests: [], pending: false,
            };
            const event = (kind, fields={}) => probe.events.push({kind, ...fields});
            const reply = (data, status=200) => new Response(JSON.stringify(data), {
              status, headers: {"Content-Type":"application/json"},
            });
            const hold = signal => new Promise((_, reject) => {
              probe.pending = true;
              const abort = () => {
                probe.aborted = true;
                reject(new DOMException("Aborted", "AbortError"));
              };
              if (signal?.aborted) abort();
              else signal?.addEventListener("abort", abort, {once: true});
            });
            const send = probe.send;
            window.fetch = async (resource, options={}, ...rest) => {
              const url = String(resource), method = String(options.method || "GET").toUpperCase();
              const body = String(options.body || "");
              if (url.includes("/upload-preflight")) {
                const input = JSON.parse(body);
                probe.requests.push({bytes:new TextEncoder().encode(body).byteLength,
                                     count:input.files.length, nonce:input.selection_nonce});
                if (scenario === "offline") throw new Error("Synthetic preflight interruption");
                if (scenario === "pending" || (scenario === "second" && probe.requests.length === 2)) {
                  return hold(options.signal);
                }
                if (scenario === "missing-size") {
                  for (const file of input.files) if (file.name === "missing-size.txt") delete file.size;
                  options = {...options, body:JSON.stringify(input)};
                }
                const response = await send(resource, options, ...rest);
                if (!scenario.startsWith("alter-")) return response;
                const data = await response.json(), item = data.items[0];
                switch (scenario) {
                  case "alter-omitted-required": delete item.scan.required; break;
                  case "alter-invalid-capability": item.scan.capability = "client-ready"; break;
                  case "alter-invalid-result": item.scan.result = "clean"; break;
                  case "alter-unavailable-valid": item.scan.capability = "unavailable"; break;
                  case "alter-quota": delete data.matter_capacity; break;
                  case "alter-inconsistent":
                    data.matter_capacity = {version:2, quota_bytes:4096, used_bytes:0, total_reserved_bytes:0,
                      fresh_available_bytes:4096, checkpoint_validated:false, checkpoint_remaining_bytes:0,
                      other_reserved_bytes:0, available_bytes:4095};
                    break;
                  case "alter-attestation": delete item.path_safety_validated; break;
                  case "alter-false-valid": item.path_safety_validated = false; break;
                  case "alter-path": item.display_path = "/private/absolute/evidence.png"; break;
                  default: throw new Error("Unrecognized preflight change");
                }
                probe.altered = true;
                return new Response(JSON.stringify(data), response);
              }
              const current = session && url.includes("/upload-sessions/" + session);
              if (current && method === "GET") {
                event("status");
                if (fault === "network") throw new TypeError("Synthetic status network failure");
                if (fault === "server") return reply({message:"Synthetic status unavailable."}, 503);
                if (fault === "malformed") return reply({state:"cancelled"});
                const wrong = "e".repeat(32);
                if (fault === "wrong-session" || fault === "wrong-collection") return reply({
                  upload_session_id:fault === "wrong-session" ? "upload-session-" + wrong : session,
                  collection_id:fault === "wrong-collection" ? "source-collection-" + wrong : collection,
                  state:"cancelled",
                });
              } else if (current && url.includes("/upload-sessions/" + session + "/cancel") && method === "POST") {
                event("cancel", scenario === "changed" ? {body} : {});
                if (fault === "cancel") return reply({message:"Synthetic cancellation unavailable."}, 503);
              } else if (method === "POST" && (session ? url.endsWith("/upload-sessions") : url.includes("/upload-sessions"))) {
                event(scenario === "capacity" ? "session-post" : "create");
                probe.bodies.push(JSON.parse(body));
                if (scenario === "reject") throw new Error("Synthetic corrupt-state stop");
              }
              if (method === "PUT") {
                if (scenario === "capacity") event("put");
                return hold(options.signal);
              }
              return send(resource, options, ...rest);
            };
        """, scenario, session, collection, fault)

    def release(self):
        self.driver.execute_script("window.fetch = window.uploadProbe.send; delete window.uploadProbe;")

    def read(self, key):
        return self.driver.execute_script("return window.uploadProbe[arguments[0]];", key)

    def await_bodies(self, count=1, *, idle=False):
        def received(_):
            bodies = self.read("bodies")
            if len(bodies) > count:
                raise AssertionError(f"Expected {count} session posts, received {len(bodies)}")
            return bodies if len(bodies) == count and (not idle or self.idle()) else None

        return WebDriverWait(self.driver, 30).until(received)

    def idle(self):
        return self.driver.css("[data-upload-form]").get_attribute("aria-busy") is None

    def confirm(self):
        self.driver.execute_script("arguments[0].click();", self.driver.css(CONFIRM))

    def stored(self, key):
        return self.driver.execute_script("return localStorage.getItem(arguments[0]);", key)

    def save(self, key, value):
        self.driver.execute_script("localStorage.setItem(arguments[0], arguments[1]);", key,
                                   value if isinstance(value, str) else json.dumps(value))

    def clear(self, key):
        self.driver.execute_script("localStorage.removeItem(arguments[0]);", key)

    def await_saved(self, key, *, after=None, version=None):
        def matched(_):
            value = self.stored(key)
            if value:
                checkpoint = json.loads(value)
                if version is not None and checkpoint.get("version") != version:
                    return None
                session = checkpoint.get("session_id")
                if after is None or (session and session != after):
                    return checkpoint

        return WebDriverWait(self.driver, 30).until(matched)

    def ready(self, count, *, timeout=20, enabled=False):
        label = f"Upload {count:,} ready file" + ("s" if count != 1 else "")
        WebDriverWait(self.driver, timeout).until(
            lambda d: d.css(CONFIRM).text == label and (not enabled or d.css(CONFIRM).is_enabled()))

    def rows(self, count, *, timeout=20, label=None):
        def complete(d):
            rows = d.all_css(ITEMS)
            return (rows if len(rows) == count and d.css(PANEL).get_attribute("aria-busy") is None
                    and (not label or d.css(CONFIRM).text == label) else None)

        return WebDriverWait(self.driver, timeout).until(complete)
