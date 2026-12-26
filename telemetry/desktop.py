"""Backend for the Mac app: starts the local server and asks for admin rights the macOS way.

The app reads one JSON line (port and token) from stdout. The backend stops when its stdin closes,
so it can never outlive the app, and neither can a load.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import List, Optional

from .app import Session, make_server
from .runner import Config, TelemetryError

OSASCRIPT = ["/usr/bin/osascript", "-"]
log = logging.getLogger("thermal")


class Cancelled(TelemetryError):
    """The person closed the password dialog."""


class DesktopConfig(Config):
    """Runs powermetrics through the standard macOS administrator dialog.

    powermetrics writes to a named pipe in a private folder. When the reader goes away its next
    write fails and it exits, so no admin rights are needed to stop it.
    """
    folder: Optional[Path] = None

    def power_cmd(self) -> List[str]:
        self.folder = Path(tempfile.mkdtemp(prefix="thermal-"))
        pipe, err = self.folder / "power", self.folder / "errors"
        os.mkfifo(pipe, 0o600)
        run = " ".join(map(shlex.quote, super().power_cmd()[2:]))  # without "sudo -n"
        shell = f"( exec {run} > {shlex.quote(str(pipe))} 2> {shlex.quote(str(err))} ) > /dev/null 2>&1 &"
        text = shell.replace("\\", "\\\\").replace('"', '\\"')
        script = (f'do shell script "{text}" with prompt "Thermal Checkup needs to read the power '
                  'sensors for this test." with administrator privileges')
        r = subprocess.run(OSASCRIPT, input=script, capture_output=True, text=True)
        if r.returncode:
            log.warning("password dialog: %s", r.stderr.strip())
            if "-128" in r.stderr:
                raise Cancelled("The password request was cancelled, so the test did not start.")
            raise TelemetryError(f"macOS did not allow access to the power sensors. {r.stderr.strip()}")
        return ["/bin/cat", str(pipe)]

    def power_error(self) -> str:
        try:
            return (self.folder / "errors").read_text(errors="replace").strip() if self.folder else ""
        except OSError:
            return ""

    def cleanup(self) -> None:
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)


def serve_desktop(db: Path, machine: dict) -> int:
    db.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=str(db.parent / "app.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    log.info("started on %s", json.dumps(machine))
    session = Session(db, machine, config=DesktopConfig)
    server = make_server(session)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"port": server.server_address[1], "token": server.token}), flush=True)
    threading.Thread(target=session.warm_up, daemon=True).start()
    threading.Thread(target=session.track_battery, daemon=True).start()
    try:
        while sys.stdin.buffer.read(1024):
            pass
    except KeyboardInterrupt:
        pass
    log.info("closing")
    session.close()     # stops any load and closes the recording
    server.shutdown()
    logging.shutdown()
    sys.stdout.flush()
    os._exit(0)         # do not wait for a 3D model that is still being solved
