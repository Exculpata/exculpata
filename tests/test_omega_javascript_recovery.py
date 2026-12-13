"""Exercise the actual browser status handlers with deterministic transport faults."""
from functools import cache
from pathlib import Path
import subprocess

import pytest
from tree_sitter import Language, Parser
import tree_sitter_javascript

STATIC = Path(__file__).resolve().parents[1] / "src/case_intelligence/static"


@cache
def declarations():
    parser = Parser(Language(tree_sitter_javascript.language()))
    found = {}
    for path in STATIC.glob("*.js"):
        pending = [parser.parse(path.read_bytes()).root_node]
        while pending:
            node = pending.pop()
            if node.type == "variable_declarator":
                name = node.child_by_field_name("name").text.decode()
                if name in {"createAssistantStatusReader", "renderUpload", "formatBytes",
                            "assistantStatusReader", "pollAssistant", "closeAssistantStream",
                            "assistantStreamFailed", "assistantEventStream"}:
                    assert name not in found
                    found[name] = node.parent.text.decode()
            pending.extend(node.named_children)
    return found


def run(body):
    script = '"use strict";const assert=require("node:assert/strict");\n' + body
    result = subprocess.run(["node", "-e", script], timeout=15, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[:2000]


@pytest.mark.parametrize("index,received,expected", [(0, 50, 10), (1, 150, 50), (2, 200, 100)])
def test_progress_has_a_denominator_for_all_confirmed_batches(index, received, expected):
    run(r"""
const uploadBatches=[[{size:90},{size:10}],[{size:200}],[{size:200}]];
const uploadProgress={},uploadProgressBar={style:{}},uploadBytes={};
const uploadCount=null,uploadTitle=null,uploadStatus=null,uploadErrors=null,uploadCancel=null,uploadReview=null;
let activeUpload;
""" + declarations()["formatBytes"] + "\n" + declarations()["renderUpload"] + f"""
const activeUploadBatchIndex={index};
renderUpload({{state:"uploading",received_bytes:{received}}});
assert.equal(uploadProgressBar.style.width,"{expected}%");
assert.equal(uploadBytes.textContent,"{expected * 5} B of 500 B");
""")


def test_upload_confirmation_does_not_create_a_global():
    sources = "\n".join(path.read_text() for path in STATIC.glob("*.js"))
    assert "collectionNameEdited =" not in sources


def poll(body):
    reader = "\n".join(declarations()[key] for key in (
        "createAssistantStatusReader", "assistantStatusReader", "assistantEventStream",
        "assistantStreamFailed", "closeAssistantStream", "pollAssistant",
    ) if key in declarations())
    run(r"""
const url="/matters/m-01/answer-jobs/answer-job-123";
const status={dataset:{state:"queued", statusUrl:url}};
let assistantDock={dataset:{statusRoot:"/matters/m-01/answer-jobs/"},querySelector:()=>status}, assistantEpoch=1, assistantPollTimer=0, refreshes=0, reads=0;
const assistantHistoryFailure="History unavailable",streamEvents=[],timers=new Map(),rendered=[];
const window={location:new URL("https://synthetic.invalid/matters/m-01/sources"),
  setTimeout:f=>{const key=timers.size+1;timers.set(key,f);return key;},
  clearTimeout:key=>timers.delete(key),
  EventSource:class {
    constructor(path){this.path=String(path);streamEvents.push(this);}
    addEventListener(type,fn){assert.equal(type,'status');this.status=fn;}
    close(){this.closed=true;}
  },
};
const ownsAssistantOperation=op=>op.epoch===assistantEpoch && op.dock===assistantDock;
const renderAssistantJob=job=>{rendered.push(job.state);status.dataset.state=job.state;status.dataset.statusUrl=job.status_url;};
const refreshAssistant=async ()=>{refreshes++;};
const fetch=async path=>{assert.equal(path,url);reads++;return {state:"succeeded",status_url:url};};
const assistantJson=async response=>response;
const event=(state,status_url=url)=>({data:JSON.stringify({state,status_url})});
""" + reader + "\n(async()=>{\n" + body + "\n})().catch(e=>{console.error(e);process.exitCode=1;});")


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled"])
def test_accepted_terminal_answer_owns_refresh_without_restarting_the_old_stream(state):
    poll(f"""
status.dataset.statusUrl="";
await pollAssistant({{state:"{state}",status_url:url}});
assert.deepEqual(rendered,["{state}"]);
assert.equal(refreshes,1);
assert.equal(streamEvents.length+timers.size+reads,0);
""")


def test_event_stream_preserves_ownership_until_terminal_then_closes_once():
    poll(r"""
await pollAssistant();
const [s]=streamEvents;
assert.equal(streamEvents.length,1);
assert.equal(new URL(s.path,window.location).href,"https://synthetic.invalid"+url+"/events");
await s.status(event("running"));
await s.status(event("cancelled"));
await s.status(event("succeeded"));
s.onerror();
assert.deepEqual(rendered,["running","cancelled"]);
assert.equal(s.closed,true);
assert.equal(refreshes,1);
assert.equal(reads+timers.size,0);
""")


@pytest.mark.parametrize("kind", ["wrong-job", "malformed", "offline", "constructor"])
def test_event_failure_resumes_one_authorized_status_read(kind):
    poll(r"""
const fault='""" + kind + r"""';
if(fault==='constructor')window.EventSource=class {constructor(){throw Error("unavailable")}};
await pollAssistant();
const [s]=streamEvents;
if(fault==='wrong-job')await s.status(event('failed', url+'-other'));
if(fault==='malformed')await s.status({data:"["});
if(s){s.onerror();s.onerror();assert.equal(s.closed,true);}
assert.ok(timers.size+reads===1);
if(timers.size)await [...timers.values()][0]();
assert.deepEqual(rendered,["succeeded"]);
assert.equal(reads,1);
assert.equal(refreshes,1);
assert.equal(timers.size,0);
""")


@pytest.mark.parametrize("kind", ["epoch", "replacement", "pagehide"])
def test_stale_stream_can_neither_render_nor_reschedule(kind):
    poll(r"""
await pollAssistant();
const [s]=streamEvents;
""" + {"epoch": "assistantEpoch++;", "replacement": "assistantDock=null;",
       "pagehide": "closeAssistantStream();"}[kind] + r"""
await s.status(event('running'));
s.onerror();
assert.equal(s.closed,true);
assert.equal(reads+timers.size+rendered.length+refreshes,0);
""")


@pytest.mark.parametrize("value", [
    "//synthetic.invalid/other", "/matters/m-01/answer-jobs/../other",
    "/matters/other/answer-jobs/job", "/matters/m-01/answer-jobs/job?return=elsewhere",
    "/matters/m-01/answer-jobs/job%2fevents", "/matters/m-01/answer-jobs/job#fragment",
])
def test_invalid_or_cross_matter_status_never_starts_a_request(value):
    poll(f"""
status.dataset.statusUrl={value!r};
await pollAssistant();
assert.equal(streamEvents.length+timers.size+reads+refreshes,0);
""")


def test_cancellation_is_bound_to_the_same_status_and_matter():
    poll(r"""
assert.equal(assistantStatusReader.canCancel(url,url+"/cancel"),true);
for(const target of [url+"2/cancel",url+"/cancel?redirect",url+"/cancel#other",
                     "https://foreign.invalid/cancel","/matters/m-02/answer-jobs/answer-job-123/cancel"]) {
  assert.equal(assistantStatusReader.canCancel(url,target),false);
}
const other=createAssistantStatusReader("/matters/m-02/answer-jobs/");
assert.equal(other.valid("/matters/m-02/answer-jobs/answer-job-123"),false);
assert.equal(createAssistantStatusReader(undefined).valid(url),false);
assert.equal(assistantStatusReader.valid("/matters/m-01/other/answer-job-123"),false);
""")
