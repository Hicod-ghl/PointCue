"""Keep the desktop app available after a crash, never after a normal exit."""

from collections import deque
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep, time

import win32api
import win32con
import win32event
import win32job
import win32process
import win32security
import win32ts
import winerror


def report(message):
    # Only lifecycle metadata. Do not log arguments, recordings or transcripts.
    try:
        path = Path(os.environ["LOCALAPPDATA"]) / "PointCue" / "lifecycle.log"
        path.parent.mkdir(exist_ok=True)
        if path.exists() and path.stat().st_size > 128 * 1024:
            path.replace(path.with_suffix(".old"))
        with path.open("a", encoding="utf-8") as log:
            print(datetime.now().isoformat(timespec="seconds"), message, file=log)
    except (OSError, KeyError):
        pass


class Session:
    """One running session per interactive desktop. An absent marker means stay off."""

    def __init__(self, folder=None):
        folder = folder or Path(os.environ["LOCALAPPDATA"]) / "PointCue"
        desktop = win32ts.ProcessIdToSessionId(os.getpid())
        self.path = folder / f"active-{desktop}.json"
        with closing(win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
            auth = win32security.GetTokenInformation(token, win32security.TokenStatistics)["AuthenticationId"]
        # Session numbers and authentication IDs may be reused after a reboot.
        self.login = f"{auth}-{win32security.LsaGetLogonSessionData(auth)['LogonTime'].isoformat()}"
        self.attempts = []

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("login") == self.login:
                return data
        except (OSError, ValueError):
            pass
        return {}

    def mark(self, pid, created):
        self.path.parent.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(login=self.login, pid=pid, created=created,
                                       supervisor=os.getpid(), attempts=self.attempts)), encoding="utf-8")
        tmp.replace(self.path)

    def clear(self):
        self.path.unlink(missing_ok=True)

    def allow_recovery(self, previous, now):
        self.attempts = [t for t in previous.get("attempts", []) if 0 <= now - t < 600]
        if len(self.attempts) >= 3:
            self.clear()
            report("automatic recovery stopped after 3 attempts in 10 minutes")
            return False
        self.attempts.append(now)
        return True


def track_ui(app):
    from PySide6.QtCore import QTimer
    try:
        session = Session()
    except (KeyError, OSError, win32api.error):
        return
    pid = os.getpid()

    def update(stopping=False):
        if session.read().get("pid") != pid:
            return
        try:
            if stopping:
                report(f"ui quit pid={pid}")
                session.clear()
            else:
                os.utime(session.path)
        except OSError:
            pass

    timer = QTimer(app, interval=20000)
    timer.timeout.connect(update)
    timer.start()
    app.aboutToQuit.connect(lambda: update(True))
    report(f"ui ready pid={pid}")


def created_at(handle):
    return win32process.GetProcessTimes(handle)["CreationTime"].isoformat()


def existing_child(previous):
    # If only the supervisor stopped, watch the same UI, including any live recording.
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_INFORMATION,
                                      False, previous["pid"])
    except win32api.error as exc:
        if exc.winerror == winerror.ERROR_INVALID_PARAMETER:
            return None
        raise
    if created_at(handle) == previous["created"]:
        return handle
    handle.Close()
    return None


def supervise(command, session=None, attached=None):
    retries = deque()
    while True:
        if attached is not None:
            with closing(attached) as handle:
                attached = None
                pid = win32process.GetProcessId(handle)
                report(f"reattached pid={pid}")
                win32event.WaitForSingleObject(handle, win32event.INFINITE)
                code = win32process.GetExitCodeProcess(handle)
        else:
            child = subprocess.Popen(command)
            pid = child.pid
            report(f"started pid={pid}")
            if session:
                try:
                    with closing(win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION, False, pid)) as handle:
                        session.mark(pid, created_at(handle))
                except (OSError, win32api.error) as exc:
                    report(f"cannot write session marker error={exc.winerror}")
            code = child.wait()
        report(f"exited pid={pid} code=0x{code & 0xffffffff:08X}")
        if code == 0:
            return 0
        now = monotonic()
        while retries and now - retries[0] >= 300:
            retries.popleft()
        if len(retries) >= 3:
            report("stopped after repeated failures")
            return 1
        retries.append(now)
        sleep(2)


def run(session, command, recover):
    previous = session.read()
    if recover and not previous:
        return 0
    if previous:
        seen = datetime.fromtimestamp(session.path.stat().st_mtime).isoformat(timespec="seconds")
        report(f"interrupted supervisor={previous['supervisor']} pid={previous['pid']} last_ui={seen}")
        if recover and not session.allow_recovery(previous, time()):
            return 0
    try:
        flags = win32job.QueryInformationJobObject(None, win32job.JobObjectExtendedLimitInformation)[
            "BasicLimitInformation"]["LimitFlags"]
    except win32api.error:
        flags = 0
    report(f"supervisor={os.getpid()} parent={os.getppid()} recovery={recover} job_flags={flags:#x}")
    attached = existing_child(previous) if previous else None
    if attached:
        session.mark(previous["pid"], previous["created"])
    result = supervise(command, session, attached)
    session.clear()
    report(f"supervisor stopped code={result}")
    return result


def main():
    lock = win32event.CreateMutex(None, False, r"Local\PointCue.Desktop.Supervisor")
    try:
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return 0
        recover = sys.argv[1:] == ["--recover"]
        entry = Path(__file__).resolve().with_name("launch.pyw")
        if recover:
            root = Path(sys.executable).parent
            os.environ["PATH"] = os.pathsep.join([str(root), str(root / "Library/bin"),
                                                 str(root / "Scripts"), os.environ["PATH"]])
            os.environ["PYTHONUTF8"] = "1"
        args = [] if recover else sys.argv[1:]
        return run(Session(), [sys.executable, "-B", str(entry), *args], recover)
    except Exception as exc:
        report(f"supervisor failed type={type(exc).__name__} error={getattr(exc, 'winerror', None)}")
        raise
    finally:
        lock.Close()


if __name__ == "__main__":
    raise SystemExit(main())
