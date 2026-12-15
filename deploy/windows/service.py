"""Run Labtender in session 0 under LocalService, with a per-service data ACL."""
import os
from pathlib import Path
import sys
import threading
import time

import servicemanager
import win32service as scm
from win32serviceutil import ServiceFramework

ROOT = Path(__file__).resolve().parent
DATA = ROOT.parent / "data"


class Dashboard(ServiceFramework):
    _svc_name_ = "Labtender"
    _svc_display_name_ = "Labtender"
    server = None
    stopping = False

    def SvcStop(self):
        self.stopping = True
        self.ReportServiceStatus(scm.SERVICE_STOP_PENDING, waitHint=30000)
        if self.server:
            self.server.should_exit = True

    SvcShutdown = SvcStop

    def attached(self, server):
        self.server = server
        if self.stopping:
            server.should_exit = True

    def SvcRun(self):
        self.ReportServiceStatus(scm.SERVICE_START_PENDING, waitHint=60000)
        os.chdir(ROOT)
        os.environ["LABTENDER_DATA"] = str(DATA)
        os.environ["LABTENDER_DEMO"] = "0"
        os.environ["LABTENDER_PORT"] = "8080"
        os.environ["LABTENDER_ADMIN_PORT"] = "8081"
        # Session 0 lacks a console. Do not persist HTTP or printer logs.
        sys.stdin = open(os.devnull, "r")
        sys.stdout = sys.stderr = open(os.devnull, "w")
        try:
            import serve
            worker = threading.Thread(target=serve.main, args=(self.attached,), daemon=True)
            worker.start()
            deadline = time.monotonic() + 50
            while worker.is_alive() and not self.stopping:
                if self.server and self.server.started:
                    self.ReportServiceStatus(scm.SERVICE_RUNNING)
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError()
                worker.join(.2)
            worker.join()
            if not self.stopping:
                raise RuntimeError("dashboard exited")
        except BaseException as exc:
            (DATA / "startup-error.txt").write_text(
                time.strftime("%Y-%m-%d %H:%M:%S ") + type(exc).__name__ + "\n", encoding="ascii")
            raise


if __name__ == "__main__":
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(Dashboard)
    servicemanager.StartServiceCtrlDispatcher()
