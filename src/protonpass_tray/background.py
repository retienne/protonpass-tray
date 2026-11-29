"""Starting a long-running engine command so that nothing that started it can take it down.

A process started from plasmashell lives in plasmashell's cgroup, and that unit stops with
KillMode=control-group: restarting or crashing the panel killed the first hold ever run, a
new session id notwithstanding. A transient user unit of its own is outside that group. Where
there is no user manager - a container, an ssh session on some boxes - a new session is the
best there is.
"""

from __future__ import annotations

import os
import shutil
import sys

from . import state

#: What a unit needs from the caller's environment, which it does not inherit: where pass-cli
#: is, the login session to watch, and - from a checkout - where the package is.
PASSED_ON = ("PATH", "PROTONPASS_TRAY_PASS_CLI", "XDG_SESSION_ID", "PYTHONPATH")


def use_systemd() -> bool:
    """Is there a systemd user manager to hand the command to?"""
    if shutil.which("systemd-run") is None:
        return False
    return (state.runtime_dir().parent / "systemd" / "private").exists()


def command(unit: str, description: str, *args: str, environ=None) -> list[str]:
    """`protonpass-tray <args>` as a transient unit named `unit`, or as a plain process.

    One unit name per job, so there can only ever be one of each, and `systemctl --user stop
    <unit>` ends it as the job's own --stop does.
    """
    environ = os.environ if environ is None else environ
    engine = [sys.executable, "-m", "protonpass_tray", *args]
    if not use_systemd():
        return engine
    setenv = [f"--setenv={key}={environ[key]}" for key in PASSED_ON if key in environ]
    return [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--unit={unit}",
        f"--description={description}",
        *setenv,
        "--",
        *engine,
    ]
