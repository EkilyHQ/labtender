"""SCM service for one fixed, independently verified Labtender release.

The unprivileged dashboard can request the latest stable version. It cannot
provide paths, installer bytes, arguments or download locations to this worker.
"""
import os
from pathlib import Path
import subprocess
import threading

import release_update

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent


def install(package, target, lease, stopped):
    # Run outside app/: setup stops this service and renames app/ in preflight.
    dest = BASE / "LabtenderUpdate.exe"
    package.replace(dest)
    child = subprocess.Popen(
        [str(dest), "/S"], cwd=BASE, env=dict(os.environ, LABTENDER_UPGRADE_LEASE=lease),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    while not stopped.wait(0.5):
        if child.poll() is not None:
            # A successful installer must have stopped this service.
            raise RuntimeError("Installer exited before activation")


def run(stopped):
    os.chdir(ROOT)
    current = (ROOT / "VERSION").read_text(encoding="ascii")
    release_update.version(current)
    while not stopped.wait(10):
        try:
            (BASE / "LabtenderUpdate.exe").unlink(missing_ok=True)
        except OSError:
            continue  # setup is still running
        try:
            release_update.perform("windows", current, BASE,
                                   lambda *args: install(*args, stopped), stopped.is_set)
        except Exception:
            # The dashboard reports failure, or its one-shot lease expires.
            continue


if __name__ == "__main__":
    import servicemanager
    import win32service as scm
    from win32serviceutil import ServiceFramework

    class Updater(ServiceFramework):
        _svc_name_ = "LabtenderUpdater"
        _svc_display_name_ = "Labtender Update"
        stopped = threading.Event()

        def SvcStop(self):
            self.ReportServiceStatus(scm.SERVICE_STOP_PENDING, waitHint=42000)
            self.stopped.set()

        SvcShutdown = SvcStop

        def SvcDoRun(self):
            run(self.stopped)

    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(Updater)
    servicemanager.StartServiceCtrlDispatcher()
