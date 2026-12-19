"""Reusable core exports for the scoped native CLI worker, with no project constants."""
import time
import zipfile

from gccp_foundation.storage import Ledger
from gccp_foundation.execution.session import SessionManager
from gccp_foundation.adapters.native_windows.desktop import WindowsDesktop
from gccp_foundation.execution.profiles import RuntimeProfile, file_sha256
from gccp_foundation.storage.locks import execution_lock
from gccp_foundation.domain.json_values import digest
from gccp_foundation.domain.models import SnapshotRef


class Cancellation:
    def is_cancelled(self):
        return False


def snap(model):
    value = digest(dict(headers=model["headers"], rows=model["rows"]))
    return SnapshotRef("budget." + value[:24], value)


GBQ_HEADERS = '编码 类别 名称 专业 单位 工程量表达式 工程量 单价 合价 综合单价 综合合价 取费专业 汇总类别 弃土渣土运输和消纳子目 备注'.split()


def table(capture, label):
    candidates = [t for t in capture['tables']
                  if (len(t['headers']) > 4 and t['headers'][4] == label)
                  or (label == '工程量表达式' and t['headers'] == GBQ_HEADERS)]
    if len(candidates) != 1 or not candidates[0]['complete']:
        raise ValueError('Complete unique business model required: ' + label)
    return candidates[0]


def rows(model):
    return {r['row_path_session_only']: r for r in model['rows']}


def project_window_prefix(path):
    from pathlib import Path
    path = Path(path).resolve()
    return f"{path.stem} - {path.parent.as_posix()} - "


def wait_for_saved_workcopy(path, before_sha256, *, timeout=300, poll_interval=4, early_detection=False):
    """Wait for a changed, stable GPB7 without sending any application requests."""
    deadline = time.monotonic() + timeout
    previous = None
    delay = min(0.25, poll_interval) if early_detection else poll_interval
    while time.monotonic() < deadline:
        try:
            current = file_sha256(path)
            if current != before_sha256 and current == previous:
                with zipfile.ZipFile(path) as archive:
                    complete = archive.testzip() is None
                if complete and file_sha256(path) == current:
                    return current
            previous = current
            if current != before_sha256:
                # Keep the full stabilization interval between changed-file observations.
                delay = poll_interval
        except (OSError, zipfile.BadZipFile, EOFError):
            previous = None
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(delay * 2, poll_interval)
    raise TimeoutError("Native Save has no stable file evidence; inspect the existing attempt without replay")
