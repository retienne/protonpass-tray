"""Keeping an unlocked session unlocked, on purpose - the one exception to state.py's rule.

pass-cli's lock is an idle timer between 30 and 900 seconds; there is no "never". So "stay
unlocked until I lock it" can only be had the way state.py warns against: by making calls
that reset the timer. Here that is the whole point rather than an accident, which is why it is
a separate process the user starts, that every face shows while it runs, and that stops
without being asked as soon as keeping the session open stops being what someone at the
keyboard wants:

  - the session is locked, from any face or any terminal;
  - `hold --stop`;
  - the desktop's screen locks (logind's LockedHint - a local question, not an API call),
    unless the user chose to hold through it (settings.hold_through_screen_lock, read on
    every tick, so a change applies to a hold already running);
  - the login session closes, or the runtime directory holding the hold file goes away;
  - a check finds the session locked, signed out or without a lock;
  - checks get no usable answer until the lock would have fired anyway. A check that hangs
    or says nothing readable is tried again every RETRY seconds instead, because ending on
    it locks the session a few minutes later: on 2026-12-18 one hung `pass-cli info` ended
    three holds in six hours.

Each round is `actions.refresh()` - the same two calls as "Check now" - so a timeout changed
while held is picked up, and the interval is half the timeout, at most five minutes.

The faces learn about a hold from the cache like everything else: `held_until` in state.json,
pushed forward on every round. If this process dies without cleaning up, that time passes,
the faces fall back to the ordinary countdown from the last check, and the lock fires on time.
A hold cannot strand a face on "kept open".
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import time
from dataclasses import replace
from pathlib import Path

from . import background, settings, state
from .state import Lock

#: Never wait longer than this between checks, whatever the timeout.
MAX_INTERVAL = 300
#: Nor less: pass-cli's shortest timeout is 30 s, and half of it is 15.
MIN_INTERVAL = 10
#: How often the local conditions - screen lock, stop request, session - are looked at.
TICK = 5
#: How soon a check that got no usable answer is tried again.
RETRY = 15


def _path() -> Path:
    return state.runtime_dir() / "hold.json"


def interval_for(idle_timeout: int) -> int:
    """Half the idle timeout, clamped. An unknown timeout is treated as the shortest one."""
    return max(MIN_INTERVAL, min(MAX_INTERVAL, (idle_timeout or 30) // 2))


def held_until(since: float, idle_timeout: int) -> float:
    """How long the faces may say "kept open" after a check made at `since`.

    Past the next check, so a slow round does not make the label flicker; but short of the
    server's own deadline, so a hold that died is never shown after the lock has fired.
    """
    idle = idle_timeout or 30
    interval = interval_for(idle)
    return since + interval + max(1, min(10, (idle - interval) // 2))


# --- the local conditions --------------------------------------------------------------


def _loginctl(*args: str) -> str | None:
    """loginctl's answer; "" when it ran and refused; None when there is no loginctl to ask.

    The difference matters: a box without logind must not read as "your session has ended".
    """
    try:
        done = subprocess.run(
            ["loginctl", *args], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else ""


def login_session() -> str | None:
    """The logind session this hold belongs to: the caller's, else the user's display one."""
    found = os.environ.get("XDG_SESSION_ID") or _loginctl(
        "show-user", str(os.getuid()), "-p", "Display", "--value"
    )
    return found or None


def screen_locked(session: str | None) -> bool:
    """Has the desktop locked its screen? Unknown counts as no: no logind, no hint."""
    if not session:
        return False
    return _loginctl("show-session", session, "-p", "LockedHint", "--value") == "yes"


def session_over(session: str | None) -> bool:
    """Has the login session this hold was started in ended, or begun to?"""
    if not session:
        return False
    found = _loginctl("show-session", session, "-p", "State", "--value")
    return found == "" or found == "closing"


# --- the hold file -----------------------------------------------------------------------


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False  # someone else's process now holds that number
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True  # no /proc to ask; the signal said it exists
    return b"protonpass" in cmdline


def active() -> dict | None:
    """The running hold, if there is one. A file left by a dead process is removed."""
    try:
        record = json.loads(_path().read_text())
        pid = int(record["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if _alive(pid):
        return record
    _path().unlink(missing_ok=True)
    return None


def _write(pid: int) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": pid, "since": time.time()}))
    tmp.replace(p)


def _clear_held() -> None:
    st = state.load()
    if st.held_until:
        state.save(replace(st, held_until=0.0))


def stop(*, wait: float = 3.0) -> bool:
    """End a running hold. True if there was one. Never touches the API."""
    record = active()
    if record is None:
        _clear_held()
        return False
    with contextlib.suppress(ProcessLookupError):
        os.kill(int(record["pid"]), signal.SIGTERM)
    deadline = time.monotonic() + wait
    while _path().exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    _path().unlink(missing_ok=True)
    _clear_held()
    return True


# --- the hold itself -------------------------------------------------------------------


class _Stopped(Exception):
    pass


def run(
    *,
    sleep=time.sleep,
    session: str | None = None,
    rounds: int | None = None,
    log=lambda message: None,
):
    """Hold the session open until one of the reasons in the module docstring. Blocks.

    Returns the last actions.Outcome. `log` gets one line when the hold starts and one saying
    why it ended: a hold that vanished is otherwise reconstructed from the journal, which is
    how the first one, killed with plasmashell's cgroup, had to be. `sleep` and `rounds` are
    for the tests.
    """
    from . import actions  # actions.lock() calls stop(), so the import goes this way round

    outcome = actions.refresh()
    if outcome.state is None or outcome.state.status is not Lock.UNLOCKED:
        return outcome
    running = active()
    if running is not None and int(running["pid"]) != os.getpid():
        return actions.Outcome(actions.EXIT_OK, "Already kept unlocked", state=outcome.state)

    session = session if session is not None else login_session()

    def _terminate(signum, frame):  # noqa: ARG001
        raise _Stopped

    previous = signal.signal(signal.SIGTERM, _terminate)
    _write(os.getpid())
    log(
        f"hold: started, pid {os.getpid()}, a check every "
        f"{interval_for(outcome.state.idle_timeout)} s, login session {session or 'none'}"
    )
    reason = ""
    locked_through = False  # logs once per screen lock that the hold goes on through
    good = outcome.state  # the last check that found the session unlocked
    failing = False  # the checks since `good` got no usable answer
    try:
        done = 0
        while True:
            # Only a check that found it unlocked pushes "kept open" forward. While checks
            # fail, the cache shows the failure and the deadline of the last good one stands.
            if not failing:
                state.save(
                    replace(
                        good,
                        held_until=held_until(good.since, good.idle_timeout),
                        hold_through_screen_lock=settings.hold_through_screen_lock(),
                    )
                )
            done += 1
            if rounds is not None and done >= rounds:
                reason = "rounds"
                break
            next_round = time.monotonic() + (RETRY if failing else interval_for(good.idle_timeout))
            while time.monotonic() < next_round:
                if not _path().exists():
                    reason = "hold file gone"
                    break
                if not screen_locked(session):
                    locked_through = False
                elif not settings.hold_through_screen_lock():
                    reason = "screen locked"
                    break
                elif not locked_through:
                    locked_through = True
                    log("hold: screen locked, held through it as chosen")
                if session_over(session):
                    reason = "session over"
                    break
                sleep(min(TICK, max(0.0, next_round - time.monotonic())))
            if reason:
                break
            outcome = actions.refresh()
            st = outcome.state
            if st is not None and st.status is Lock.UNKNOWN:
                if time.time() >= good.since + good.idle_timeout:
                    reason = "pass-cli not answering"
                    break
                if not failing:
                    failing = True
                    log(f"hold: no answer from a check ({st.reason}), trying again every {RETRY} s")
                continue
            if st is None or st.status is not Lock.UNLOCKED:
                reason = "no longer unlocked"
                break
            if failing:
                failing = False
                log("hold: checks answer again")
            good = st
    except (_Stopped, KeyboardInterrupt):
        reason = "stopped"
    finally:
        signal.signal(signal.SIGTERM, previous)
        try:
            mine = int(json.loads(_path().read_text())["pid"]) == os.getpid()
        except (OSError, ValueError, KeyError, TypeError):
            mine = False
        if mine:
            _path().unlink(missing_ok=True)
        _clear_held()
        log(f"hold: ended ({reason or 'error'})")
    final = state.load()
    return actions.Outcome(
        actions.exit_code_for(final.status), f"No longer kept unlocked ({reason})", state=final
    )


#: The transient user unit a hold runs in, when there is a systemd user manager: see
#: background.py for why it is not simply a child of whatever face started it.
UNIT = "protonpass-tray-hold"


def _launch_command() -> list[str]:
    return background.command(
        UNIT, "Proton Pass session kept unlocked (protonpass-tray hold)", "hold"
    )


def detach(*, wait: float = 10.0) -> int | None:
    """Start a hold in the background and return once it is running or has refused.

    Returns None when the hold is running, else an exit code saying why not. The state is
    established here first, so a locked session is refused with its own code before anything
    is started: a unit's exit status is not something to wait on. "Running" means the cache
    says "kept open" too, not only that the hold file exists: the hold writes that file
    first, and a status read in between still counted down (CI, Python 3.13, 2026-12-11).
    """
    from . import actions

    if active() is not None:
        return None
    outcome = actions.refresh()
    if outcome.state is None or outcome.state.status is not Lock.UNLOCKED:
        return outcome.exit_code
    command = _launch_command()
    child = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    direct = command[0] != "systemd-run"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if active() is not None and state.load().held():
            return None
        # systemd-run itself exits as soon as the unit is started; only a direct child's
        # exit means the hold is over.
        if direct and child.poll() is not None:
            return child.returncode
        if not direct and child.poll() not in (None, 0):
            return actions.EXIT_UNRECOGNISED
        time.sleep(0.05)
    return None if active() is not None else actions.EXIT_UNRECOGNISED
