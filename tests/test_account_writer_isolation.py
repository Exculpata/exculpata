"""Account child processes must not import the application or its test harness."""
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_local_account_cache_authority import _change_accounts
from tests.test_local_account_lifecycle import _concurrent_change, _long_lived_reader


@pytest.mark.parametrize("target", [_change_accounts, _concurrent_change, _long_lived_reader])
def test_spawn_imports_only_the_account_dependencies(target):
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [
            sys.executable, "-c",
            "import importlib, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "module = importlib.import_module(sys.argv[2])\n"
            "assert callable(getattr(module, sys.argv[3]))\n"
            "assert 'case_intelligence.local_accounts' in sys.modules\n"
            "assert 'case_intelligence.workbench' not in sys.modules\n"
            "assert 'fastapi.testclient' not in sys.modules\n"
            "assert 'pytest' not in sys.modules\n",
            str(root / "src"), target.__module__, target.__name__,
        ],
        cwd=root, timeout=20, check=True,
    )
