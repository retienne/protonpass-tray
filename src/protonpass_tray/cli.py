"""`protonpass-tray` - the command line, and what every shell hook should call.

The exit codes are the interface; they are what lets a hook decide without parsing prose:

    0   unlocked, or the command did what was asked
    10  locked - a code is needed
    11  no lock is configured on this session (run `setup`)
    12  no Proton Pass session at all (run `protonpass-tray login`)
    13  pass-cli and the server disagree about the lock; only a fresh session clears it
    3   pass-cli said something this version does not recognise
    4   pass-cli is not installed
    2   usage

`status` is free and silent: it reads the cache and asks nothing, so a hook may call it on
every ssh connection. `status --refresh` costs two API calls AND resets the server's idle
timer - see state.py. Nothing else here is implicit, except `hold`, which resets that timer on
purpose until the session is locked - see hold.py.

The decisions themselves are in actions.py, which the tray calls too.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import traceback

from . import __version__, actions, asking, hold, login, passcli, prompt, settings, state
from .actions import (
    EXIT_LOCKED,
    EXIT_NO_LOCK,
    EXIT_NO_PASS_CLI,
    EXIT_NO_SESSION,
    EXIT_OK,
    EXIT_UNRECOGNISED,
    EXIT_USAGE,
    EXIT_WEDGED,
)

__all__ = [
    "EXIT_LOCKED",
    "EXIT_NO_LOCK",
    "EXIT_NO_PASS_CLI",
    "EXIT_NO_SESSION",
    "EXIT_WEDGED",
    "EXIT_OK",
    "EXIT_UNRECOGNISED",
    "EXIT_USAGE",
    "main",
]


#: Where a failure is written down. A tray icon and a Plasma widget can show one line, and a
#: desktop face has nowhere to print a traceback at all - so anything that goes wrong leaves a
#: record here instead of only on a screen somebody has to transcribe. It holds no secrets:
#: the code never reaches argv, and passcli.py scrubs it out of every message.
LOG_LINES_KEPT = 40


def log_path() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, "protonpass-tray", "failures.log")


def _log(message: str) -> None:
    try:
        path = log_path()
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True, mode=0o700)
        os.chmod(directory, 0o700)  # mode= applies only to a directory makedirs CREATES
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        try:
            with open(path) as fh:
                kept = fh.read().splitlines()[-(LOG_LINES_KEPT - 1) :]
        except OSError:
            kept = []
        with open(path, "w") as fh:
            fh.write("\n".join([*kept, f"{stamp}  {message}"]) + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass  # a face that cannot write its log still works


def _code(args: argparse.Namespace, reason: str, done: prompt.Done | None = None) -> str:
    """Where the lock code comes from. One place, so every subcommand offers the same ways."""
    if getattr(args, "code_file", None):
        return prompt.from_file(args.code_file)
    if getattr(args, "code_stdin", False):
        return prompt.from_stdin()
    return prompt.ask(reason, done=done)


def _report(st: state.State, as_json: bool) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "lock": st.lock,
                    "since": st.since,
                    "idle_timeout": st.idle_timeout,
                    "source": st.source,
                    "expires_in": st.expires_in(),
                    "held": st.held(),
                    "held_until": st.held_until,
                    "signing_in": st.signing_in(),
                    "hold_through_screen_lock": st.hold_through_screen_lock,
                    "description": st.describe(),
                }
            )
        )
    else:
        print(st.describe())


def _say(outcome: actions.Outcome, as_json: bool) -> int:
    """Print an outcome the way the exit code implies, and hand the code back."""
    if outcome.state is not None and not outcome.is_error:
        _report(outcome.state, as_json)
    elif outcome.message:
        print(outcome.message, file=sys.stderr if outcome.is_error else sys.stdout)
    if outcome.exit_code != EXIT_OK:
        _log(f"exit={outcome.exit_code} {outcome.message}")
    return outcome.exit_code


def cmd_status(args: argparse.Namespace) -> int:
    if args.refresh:
        outcome = actions.refresh()
        _report(outcome.state if outcome.state else actions.status(), args.json)
        return outcome.exit_code
    st = actions.status()
    _report(st, args.json)
    return actions.exit_code_for(st.status)


def cmd_lock(args: argparse.Namespace) -> int:
    return _say(actions.lock(), args.json)


def _ask_to_unlock(args: argparse.Namespace) -> str:
    """The code to unlock with, announced to the desktop faces while it is waited for."""
    if getattr(args, "code_file", None) or getattr(args, "code_stdin", False):
        return _code(args, "")  # a face handing over a code it already has: nothing waits
    began = time.time()
    with asking.Asking() as request:

        def done() -> bool:
            request.beat()
            return state.unlocked_since(began)

        return _code(args, "Proton Pass lock code", done)


def _still_locked(why: str, args: argparse.Namespace) -> int:
    outcome = actions.Outcome(EXIT_LOCKED, message=f"Still locked: {why}.", is_error=True)
    return _say(outcome, args.json)


def _wait_for_a_face(args: argparse.Namespace) -> int:
    """`unlock --wait`: for a caller with no terminal. Ask nothing here; let a desktop face say
    we are waiting, and leave it to its user to unlock. Never a hang: it needs a face that is
    running, it ends after --wait seconds, and one that went unanswered is not repeated soon.
    """
    began = time.time()
    with asking.Asking() as request:

        def done() -> bool:
            request.beat()
            return state.unlocked_since(began)

        if os.path.exists(prompt.socket_path()):
            # The Qt tray asks in a dialog of its own, and its answer is a code or a refusal.
            code = prompt.from_tray("Proton Pass lock code", timeout=args.wait, done=done)
            if code:
                return _say(actions.unlock(code), args.json)
            if done():
                raise prompt.Settled
            return _still_locked("no code was given", args)
        if not asking.listening():
            return _still_locked("no desktop face is running that could ask for the code", args)
        if asking.unanswered():
            return _still_locked("nobody answered a moment ago, so not asking again yet", args)
        print(f"Waiting up to {args.wait}s for an unlock from the desktop.", file=sys.stderr)
        while time.time() - began < args.wait:
            if done():
                raise prompt.Settled
            time.sleep(prompt.POLL_S)
    asking.went_unanswered()
    return _still_locked(f"nobody unlocked it within {args.wait}s", args)


def cmd_unlock(args: argparse.Namespace) -> int:
    if args.wait is not None and not 1 <= args.wait <= 3600:
        print("--wait must be between 1 and 3600 seconds", file=sys.stderr)
        return EXIT_USAGE
    try:
        if args.wait is not None:
            return _wait_for_a_face(args)
        code = _ask_to_unlock(args)
    except prompt.Settled:
        # Another face took the code while this one was waiting for it. Success, because the
        # caller wanted an unlocked session; said on stderr, so --json stays one object.
        print("Unlocked from elsewhere.", file=sys.stderr)
        return _say(actions.Outcome(EXIT_OK, state=actions.status()), args.json)
    return _say(actions.unlock(code), args.json)


def cmd_setup(args: argparse.Namespace) -> int:
    # Checked before asking for a code: a number pass-cli would reject is a mistake worth
    # catching while the person is still looking at the command they typed.
    if not 30 <= args.idle_timeout <= 900:
        print("--idle-timeout must be between 30 and 900 seconds", file=sys.stderr)
        return EXIT_USAGE
    code = _code(args, "Choose a lock code (a PIN is fine)")
    return _say(actions.create_lock(code, args.idle_timeout), args.json)


def cmd_set_timeout(args: argparse.Namespace) -> int:
    if not 30 <= args.seconds <= 900:
        print("the timeout must be between 30 and 900 seconds", file=sys.stderr)
        return EXIT_USAGE
    code = _code(args, "Lock code, to change the timeout")
    return _say(actions.set_timeout(code, args.seconds), args.json)


def cmd_remove_lock(args: argparse.Namespace) -> int:
    code = _code(args, "Lock code, to remove the lock")
    return _say(actions.remove_lock(code), args.json)


def cmd_hold(args: argparse.Namespace) -> int:
    if args.through_screen_lock is not None:
        settings.set_hold_through_screen_lock(args.through_screen_lock == "on")
        _log(f"hold: through a screen lock {args.through_screen_lock}")
        if not (args.stop or args.detach):
            _report(state.load(), args.json)
            return EXIT_OK
    if args.stop:
        stopped = hold.stop()
        if not args.json:
            print("No longer kept unlocked" if stopped else "Nothing was keeping it unlocked")
        else:
            _report(actions.status(), True)
        return EXIT_OK
    if args.detach:
        code = hold.detach()
        st = actions.status()
        if code is None:
            _report(st, args.json)
            return EXIT_OK
        if not args.json:
            print(st.describe(), file=sys.stderr)
        else:
            _report(st, True)
        _log(f"hold refused: exit={code}")
        return code
    return _say(hold.run(log=_log), args.json)


def cmd_login(args: argparse.Namespace) -> int:
    if args.stop:
        stopped = login.stop()
        if not args.json:
            print("Sign-in given up" if stopped else "No sign-in was waiting")
        else:
            _report(actions.status(), True)
        return EXIT_OK
    if args.detach:
        return _say(login.detach(), args.json)
    if args.in_background:
        # Inside the unit detach() started: it has just checked, and the face opens nothing -
        # the browser is opened by detach(), in the caller's graphical session.
        return _say(login.run(on_url=lambda url: None, check=False, log=_log), args.json)

    def _show(url: str) -> None:
        # In a terminal the address is worth printing: the browser may be on another screen.
        print(f"Sign in on this page; it is opening in your browser:\n{url}", flush=True)
        login.open_page(url)

    return _say(login.run(on_url=_show, log=_log), args.json)


def cmd_tray(args: argparse.Namespace) -> int:
    try:
        from .tray import run_tray
    except ImportError as exc:  # pragma: no cover - depends on the install's extras
        print(
            f"the tray needs PyQt6, which is not installed ({exc}).\n"
            "  pipx install 'protonpass-tray[tray]'   or   apt install python3-pyqt6",
            file=sys.stderr,
        )
        return EXIT_USAGE
    return run_tray(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="protonpass-tray",
        description="Lock and unlock a Proton Pass CLI session with a code, from a tray icon "
        "or from a script. Unofficial; not affiliated with Proton AG.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subs = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_: str) -> argparse.ArgumentParser:
        sub = subs.add_parser(name, help=help_)
        sub.add_argument("--json", action="store_true", help="machine-readable output")
        sub.set_defaults(func=func)
        return sub

    def add_with_code(name: str, func, help_: str) -> argparse.ArgumentParser:
        """A subcommand that needs the lock code, and so offers all three ways to give it."""
        sub = add(name, func, help_)
        source = sub.add_mutually_exclusive_group()
        source.add_argument(
            "--code-file",
            metavar="PATH",
            help="read the code from this file and delete it; it must be mode 0600 and owned "
            "by you (for a front-end that can only run a command line, where argv is public)",
        )
        source.add_argument("--code-stdin", action="store_true", help="read the code from stdin")
        sub.code_source = source
        return sub

    status = add("status", cmd_status, "say whether the session is locked (free, from cache)")
    status.add_argument(
        "--refresh",
        action="store_true",
        help="ask pass-cli instead of the cache; this resets the server's idle timer",
    )
    add("lock", cmd_lock, "lock the session now")
    unlock = add_with_code("unlock", cmd_unlock, "unlock the session, asking for the code")
    unlock.code_source.add_argument(
        "--wait",
        type=int,
        metavar="SECONDS",
        help="do not ask here: say on the desktop that a program is waiting, and wait this long "
        "for an unlock from there (for a script with no terminal)",
    )
    setup = add_with_code("setup", cmd_setup, "create the lock and set how long idle is too long")
    setup.add_argument(
        "--idle-timeout",
        type=int,
        default=600,
        metavar="SECONDS",
        help="30-900, pass-cli's own limits (default: 600)",
    )
    set_timeout = add_with_code(
        "set-timeout", cmd_set_timeout, "change how long idle is too long, keeping the code"
    )
    set_timeout.add_argument("seconds", type=int, metavar="SECONDS", help="30-900")
    add_with_code("remove-lock", cmd_remove_lock, "remove the lock entirely")
    keep = add(
        "hold",
        cmd_hold,
        "keep an unlocked session unlocked until it is locked, the screen locks (unless "
        "--through-screen-lock on) or you stop it "
        "(this resets the server's idle timer on purpose)",
    )
    how = keep.add_mutually_exclusive_group()
    how.add_argument("--detach", action="store_true", help="run in the background and return")
    how.add_argument("--stop", action="store_true", help="stop keeping it unlocked")
    keep.add_argument(
        "--through-screen-lock",
        choices=("on", "off"),
        help="remembered: whether a hold goes on while the screen is locked (default off); "
        "applies to a running hold too, and alone changes only the choice",
    )
    sign_in = add(
        "login",
        cmd_login,
        "sign in to Proton Pass through pass-cli's browser sign-in, then check the session",
    )
    how = sign_in.add_mutually_exclusive_group()
    how.add_argument("--detach", action="store_true", help="wait in the background and return")
    how.add_argument("--stop", action="store_true", help="give up a sign-in that is waiting")
    how.add_argument("--in-background", action="store_true", help=argparse.SUPPRESS)
    add("tray", cmd_tray, "run the tray icon")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _log(f"run: {args.command}")
    try:
        return args.func(args)
    except passcli.NotInstalled as exc:
        print(f"{exc}. Install the Proton Pass CLI first.", file=sys.stderr)
        _log(f"not installed: {exc}")
        return EXIT_NO_PASS_CLI
    except prompt.NoPrompt as exc:
        print(str(exc), file=sys.stderr)
        _log(f"no prompt: {exc}")
        return EXIT_USAGE
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        # A desktop face has nowhere to show a traceback, and the one that escaped before this
        # arrived in a tray icon's error line as its first line. The whole thing goes to the
        # log; the user gets a sentence.
        _log(f"crash: {traceback.format_exc()}")
        print(f"protonpass-tray failed: {exc} (see {log_path()})", file=sys.stderr)
        return EXIT_UNRECOGNISED


if __name__ == "__main__":
    raise SystemExit(main())
