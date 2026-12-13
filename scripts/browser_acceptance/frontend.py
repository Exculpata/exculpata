"""Serve one coherent committed workbench revision in a synthetic harness."""
from pathlib import Path
import subprocess

from starlette.responses import Response

from tests.workbench_assets import WORKBENCH_SCRIPTS as SCRIPTS


ROOT = Path(__file__).resolve().parents[2]
STATIC = "src/case_intelligence/static/"


def committed_frontend(app, revision):
    if not revision:
        return app

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, timeout=15)

    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()
    names = set(git("ls-tree", "--name-only", commit + ":" + STATIC.rstrip("/")).decode().splitlines())
    selected = names.intersection(SCRIPTS)
    if selected != {SCRIPTS[0]} and selected != set(SCRIPTS):
        raise ValueError("Incomplete workbench script set in the requested revision.")
    # Pre-split revisions implement all actions in the entry script. Never
    # activate today's handlers on top of the old listeners.
    scripts = {
        "/static/" + name: git("show", commit + ":" + STATIC + name) if name in selected else b""
        for name in SCRIPTS
    }

    async def serve(scope, receive, send):
        if scope["type"] == "http" and scope["path"] in scripts:
            response = Response(scripts[scope["path"]], media_type="application/javascript",
                                headers={"Cache-Control": "no-store"})
            await response(scope, receive, send)
        else:
            await app(scope, receive, send)

    return serve
