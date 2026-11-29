"""Signing in to Proton Pass from a face, through pass-cli's own browser sign-in.

`pass-cli login` asks nothing on the terminal: it prints a page on account.proton.me, waits
for someone to sign in there, and exits. So the password and the second factor go to Proton's
page and never through this program - which is the only way a panel widget should ever take
part in a sign-in. What this module adds is what a face cannot do with a terminal command:

  - the address is read off pass-cli's output and the browser is opened on it;
  - the wait runs as its own unit (see background.py), so closing a popup or restarting the
    panel does not abandon a sign-in half done;
  - while it waits, the cache says so - `sign_in_url` and `sign_in_until` in state.json - so
    every face can show "finish in your browser" and open the page again;
  - when pass-cli exits, the state is checked once and recorded, so the faces move on.

pass-cli 2.7.1 never opens the browser itself in this mode, as read on 2026-11-29: it prints
"Please open the following URL in your browser to complete authentication:" and waits.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import webbrowser
from dataclasses import replace
from pathlib import Path

from . import background, passcli, state
from .state import Lock

#: How long a sign-in may wait for the browser before it is given up.
TIMEOUT = 15 * 60

UNIT = "protonpass-tray-login"

#: The page pass-cli asks to be opened. Only Proton's own account pages are accepted: this
#: address is handed to a browser, and nothing else pass-cli might print belongs there.
_URL_RE = re.compile(r"https://account\.proton\.me/\S+")


def _path() -> Path:
    return state.runtime_dir() / "login.json"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:
        return b"protonpass" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True


def active() -> dict | None:
    """The sign-in waiting for the browser, if there is one. A dead one's file is removed."""
    try:
        record = json.loads(_path().read_text())
        pid = int(record["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if _alive(pid):
        return record
    _path().unlink(missing_ok=True)
    _clear()
    return None


def _clear() -> None:
    st = state.load()
    if st.sign_in_url or st.sign_in_until:
        state.save(replace(st, sign_in_url="", sign_in_until=0.0))


def open_page(url: str) -> bool:
    """Open the sign-in page in the user's browser. False if nothing could."""
    if not _URL_RE.fullmatch(url):
        return False
    opener = shutil.which("xdg-open")
    if opener:
        with contextlib.suppress(OSError):
            subprocess.Popen(  # noqa: S603
                [opener, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
    return webbrowser.open(url)


class _Stopped(Exception):
    pass


def run(*, on_url=open_page, check: bool = True, timeout: float = TIMEOUT, log=lambda m: None):
    """Run `pass-cli login`, hand its page to `on_url`, wait for it, then check. Blocks.

    `check` establishes first that there is no session: signing in again over a live one is
    not something to do from a button. Started by detach(), which has just checked, it is
    skipped. Returns an actions.Outcome.
    """
    from . import actions

    if check:
        outcome = actions.refresh()
        if outcome.state is not None and outcome.state.status is not Lock.NO_SESSION:
            return actions.Outcome(
                outcome.exit_code, "Already signed in to Proton Pass", state=outcome.state
            )
    if not passcli.available():
        raise passcli.NotInstalled(f"{passcli.binary()} is not on PATH")

    def _terminate(signum, frame):  # noqa: ARG001
        raise _Stopped

    previous = signal.signal(signal.SIGTERM, _terminate)
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text(json.dumps({"pid": os.getpid(), "since": time.time()}))
    child = subprocess.Popen(  # noqa: S603
        [passcli.binary(), "login"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines: queue.Queue[str | None] = queue.Queue()

    def _read() -> None:
        assert child.stdout is not None
        # Closed under it once the sign-in is over; the end is the end either way.
        with contextlib.suppress(ValueError, OSError):
            for line in child.stdout:
                lines.put(line)
        lines.put(None)

    threading.Thread(target=_read, daemon=True).start()
    said: list[str] = []
    reason = ""
    url = ""
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                line = lines.get(timeout=max(0.0, min(1.0, deadline - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= deadline:
                    reason = "timed out"
                    break
                continue
            if line is None:
                break
            text = passcli._first_line(line)
            if not text:
                continue
            found = _URL_RE.search(text)
            if found and not url:
                url = found.group(0)
                state.save(
                    replace(state.load(), sign_in_url=url, sign_in_until=time.time() + timeout)
                )
                # The address is a sign-in request for this machine: not for a log.
                log("login: waiting for the browser")
                on_url(url)
            elif not found:
                said.append(text)
    except (_Stopped, KeyboardInterrupt):
        reason = "stopped"
    finally:
        signal.signal(signal.SIGTERM, previous)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
        else:
            child.wait()
        if child.stdout is not None:
            child.stdout.close()
        p.unlink(missing_ok=True)
        _clear()
    code = child.returncode
    outcome = actions.refresh()
    if outcome.state is not None and outcome.state.status is not Lock.NO_SESSION:
        log("login: signed in")
        return outcome
    # Not signed in. pass-cli's last line is the most specific thing anyone knows; the
    # "Waiting for authentication" line is only what it said while it was still fine.
    last = next((line for line in reversed(said) if not line.lower().startswith("waiting for")), "")
    reason = reason or last or f"pass-cli login exited {code}"
    log(f"login: ended ({reason})")
    return actions.Outcome(
        actions.EXIT_NO_SESSION,
        f"Not signed in: {reason}",
        is_error=True,
        state=outcome.state,
    )


def stop(*, wait: float = 5.0) -> bool:
    """Give up a sign-in that is waiting for the browser. True if there was one."""
    record = active()
    if record is None:
        return False
    with contextlib.suppress(ProcessLookupError):
        os.kill(int(record["pid"]), signal.SIGTERM)
    deadline = time.monotonic() + wait
    while _path().exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    _path().unlink(missing_ok=True)
    _clear()
    return True


def _launch_command() -> list[str]:
    return background.command(
        UNIT,
        "Proton Pass sign-in waiting for the browser (protonpass-tray login)",
        "login",
        "--in-background",
    )


def detach(*, wait: float = 20.0, on_url=open_page):
    """Start a sign-in in the background, open its page, and return. An actions.Outcome.

    A sign-in already waiting has its page opened again instead: that is what pressing the
    button a second time means, and two pass-cli logins racing for one session is not.
    """
    from . import actions

    if active() is not None and (url := state.load().sign_in_url):
        on_url(url)
        return actions.Outcome(actions.EXIT_OK, state.load().describe(), state=state.load())
    outcome = actions.refresh()
    if outcome.state is not None and outcome.state.status is not Lock.NO_SESSION:
        return actions.Outcome(
            outcome.exit_code, "Already signed in to Proton Pass", state=outcome.state
        )
    command = _launch_command()
    child = subprocess.Popen(  # noqa: S603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    direct = command[0] != "systemd-run"
    deadline = time.monotonic() + wait
    seen = False
    while time.monotonic() < deadline:
        st = state.load()
        if st.signing_in():
            on_url(st.sign_in_url)
            return actions.Outcome(actions.EXIT_OK, st.describe(), state=st)
        # Ended before it asked for the browser: a direct child that exited, a systemd-run
        # that failed, or a sign-in seen running and gone. What it said is in the log.
        running = active() is not None
        seen = seen or running
        if (seen and not running) or (direct and child.poll() is not None):
            break
        if not direct and child.poll() not in (None, 0):
            break
        time.sleep(0.05)
    st = state.load()
    if st.status is not Lock.NO_SESSION:
        return actions.Outcome(actions.exit_code_for(st.status), st.describe(), state=st)
    return actions.Outcome(
        actions.EXIT_NO_SESSION,
        "pass-cli login did not give a page to sign in on. Run: pass-cli login",
        is_error=True,
        state=st,
    )
