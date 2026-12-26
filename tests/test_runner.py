import sys
import time

import psutil
import pytest

from tripet.system.process_runner import run


def test_timeout_tree(tmp_path):
    pid = tmp_path / "child.pid"
    child = "import time;time.sleep(15)"
    parent = f"import time,subprocess,sys,pathlib; p=subprocess.Popen([sys.executable,'-c',{child!r}]);pathlib.Path({str(pid)!r}).write_text(str(p.pid));time.sleep(15)"
    with pytest.raises(TimeoutError):
        run([sys.executable, "-c", parent], timeout=1.5)
    for _ in range(25):
        if not psutil.pid_exists(int(pid.read_text())):
            return
        time.sleep(0.1)
    pytest.fail("child process remained")
