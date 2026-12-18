"""`hold`: the one thing allowed to keep the idle timer from firing, and every way it ends."""

import json
import os
import time
import unittest
from unittest import mock

from common import ROOT, Harness


class Timing(unittest.TestCase):
    def setUp(self):
        from protonpass_tray import hold

        self.hold = hold

    def test_a_round_comes_well_before_the_lock_would_fire(self):
        for idle in range(30, 901):
            self.assertLessEqual(self.hold.interval_for(idle), idle // 2, idle)

    def test_a_dead_hold_is_never_shown_after_the_lock_has_fired(self):
        # held_until is the faces' only evidence of a hold. If it outlived the server's own
        # deadline, a hold that died would show "kept open" on a session already locked.
        for idle in range(30, 901):
            until = self.hold.held_until(1000.0, idle)
            self.assertLess(until, 1000.0 + idle, idle)
            self.assertGreater(until, 1000.0 + self.hold.interval_for(idle), idle)

    def test_an_unknown_timeout_is_treated_as_the_shortest(self):
        self.assertEqual(self.hold.interval_for(0), 15)


class TheCacheCarriesIt(Harness):
    def test_while_held_there_is_no_countdown_and_it_says_so(self):
        st = self.state.State(
            lock="unlocked", since=time.time(), idle_timeout=600, held_until=time.time() + 100
        )
        self.assertTrue(st.held())
        self.assertIsNone(st.expires_in())
        self.assertIn("kept open", st.describe())

    def test_a_lapsed_hold_falls_back_to_the_countdown(self):
        st = self.state.State(
            lock="unlocked", since=time.time(), idle_timeout=600, held_until=time.time() - 1
        )
        self.assertFalse(st.held())
        self.assertIsNotNone(st.expires_in())

    def test_a_check_from_another_face_keeps_the_hold_and_a_lock_ends_it(self):
        Lock = self.state.Lock
        self.state.save(
            self.state.State(
                lock="unlocked", since=time.time(), idle_timeout=600, held_until=time.time() + 100
            )
        )
        self.assertTrue(self.state.record(Lock.UNLOCKED, source="check").held())
        self.assertEqual(self.state.record(Lock.LOCKED, source="lock").held_until, 0.0)

    def test_json_says_whether_it_is_held(self):
        self.state.save(
            self.state.State(
                lock="unlocked", since=time.time(), idle_timeout=600, held_until=time.time() + 100
            )
        )
        self.run_cli("status", "--json")
        report = json.loads(self.out)
        self.assertTrue(report["held"])
        self.assertIsNone(report["expires_in"])


class TheHold(Harness):
    def setUp(self):
        super().setUp()
        from protonpass_tray import hold

        self.hold = hold
        self.set_stub(has_lock=True, locked=False, idle_timeout=600)
        # Fast rounds, and no logind: these tests are about the API side.
        fast = mock.patch.object(hold, "interval_for", lambda idle: 0.2)
        fast.start()
        self.addCleanup(fast.stop)

    def probes(self):
        return [c for c in self.stub_calls() if "vault list" in c]

    def test_it_refuses_a_locked_session_and_holds_nothing(self):
        self.set_stub(has_lock=True, locked=True, idle_timeout=600)
        outcome = self.hold.run(session="")
        self.assertEqual(outcome.exit_code, 10)
        self.assertIsNone(self.hold.active())

    def test_each_round_is_one_check_and_it_cleans_up(self):
        seen = []
        outcome = self.hold.run(
            session="",
            rounds=3,
            sleep=lambda s: (seen.append(self.state.load().held()), time.sleep(s)),
        )
        self.assertTrue(seen and all(seen), "the faces must see the hold while it runs")
        self.assertEqual(len(self.probes()), 3)
        self.assertIsNone(self.hold.active())
        self.assertFalse(self.state.load().held())
        self.assertEqual(outcome.exit_code, 0)

    def test_the_screen_locking_ends_it_without_asking_the_api(self):
        with mock.patch.object(self.hold, "screen_locked", lambda session: True):
            outcome = self.hold.run(session="4")
        self.assertIn("screen locked", outcome.message)
        self.assertEqual(len(self.probes()), 1, "only the check that started it")
        self.assertFalse(self.state.load().held())

    def test_chosen_it_goes_on_through_a_screen_lock_and_says_so_once(self):
        from protonpass_tray import settings

        settings.set_hold_through_screen_lock(True)
        lines = []
        with (
            mock.patch.object(self.hold, "screen_locked", lambda session: True),
            mock.patch.object(self.hold, "session_over", lambda session: False),
        ):
            outcome = self.hold.run(session="4", rounds=3, log=lines.append)
        self.assertIn("rounds", outcome.message)
        self.assertEqual(len(self.probes()), 3)
        self.assertEqual(sum("held through it" in line for line in lines), 1, lines)

    def test_unchoosing_it_ends_a_hold_that_is_going_on_through_a_lock(self):
        from protonpass_tray import settings

        settings.set_hold_through_screen_lock(True)

        def change_my_mind(seconds):
            settings.set_hold_through_screen_lock(False)
            time.sleep(seconds)

        with (
            mock.patch.object(self.hold, "screen_locked", lambda session: True),
            mock.patch.object(self.hold, "session_over", lambda session: False),
        ):
            outcome = self.hold.run(session="4", sleep=change_my_mind)
        self.assertIn("screen locked", outcome.message)

    def test_the_login_session_ending_ends_it(self):
        with mock.patch.object(self.hold, "session_over", lambda session: True):
            outcome = self.hold.run(session="4")
        self.assertIn("session over", outcome.message)

    def test_a_round_that_finds_it_locked_ends_it(self):
        def lock_it_elsewhere(seconds):
            self.set_stub(has_lock=True, locked=True, idle_timeout=600)
            time.sleep(seconds)

        outcome = self.hold.run(session="", sleep=lock_it_elsewhere)
        self.assertEqual(outcome.exit_code, 10)
        self.assertEqual(self.state.load().status, self.state.Lock.LOCKED)
        self.assertIsNone(self.hold.active())

    def test_a_check_that_hangs_is_tried_again_and_the_hold_goes_on(self):
        from protonpass_tray import passcli

        real = passcli.info
        calls = []

        def hang_once(**kwargs):
            calls.append(1)
            if len(calls) == 2:  # the first round after the one that started it
                return passcli.Info(passcli.Verdict.TIMEOUT, None, 0, "")
            return real(**kwargs)

        lines = []
        with (
            mock.patch.object(passcli, "info", hang_once),
            mock.patch.object(self.hold, "RETRY", 0.2),
        ):
            outcome = self.hold.run(session="", rounds=4, log=lines.append)
        self.assertIn("rounds", outcome.message)
        self.assertEqual(sum("no answer" in line for line in lines), 1, lines)
        self.assertEqual(sum("answer again" in line for line in lines), 1, lines)

    def test_checks_that_never_answer_end_it_once_the_lock_would_have_fired(self):
        from protonpass_tray import passcli

        self.set_stub(has_lock=True, locked=False, idle_timeout=1)
        real = passcli.info
        calls = []

        def hang_after_the_first(**kwargs):
            calls.append(1)
            if len(calls) > 1:
                return passcli.Info(passcli.Verdict.TIMEOUT, None, 0, "")
            return real(**kwargs)

        with (
            mock.patch.object(passcli, "info", hang_after_the_first),
            mock.patch.object(self.hold, "RETRY", 0.2),
        ):
            outcome = self.hold.run(session="")
        self.assertIn("pass-cli not answering", outcome.message)
        self.assertIsNone(self.hold.active())
        self.assertEqual(self.state.load().status, self.state.Lock.UNKNOWN)

    def test_no_logind_is_not_an_ended_session(self):
        with mock.patch.object(self.hold.subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(self.hold.session_over("4"))
            self.assertFalse(self.hold.screen_locked("4"))
            with mock.patch.dict(os.environ, {"XDG_SESSION_ID": ""}):
                self.assertIsNone(self.hold.login_session())

    def test_it_says_when_it_started_and_why_it_ended(self):
        lines = []
        with mock.patch.object(self.hold, "screen_locked", lambda session: True):
            self.hold.run(session="4", log=lines.append)
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("started", lines[0])
        self.assertIn("ended (screen locked)", lines[1])

    def test_detach_on_a_locked_session_starts_no_process_at_all(self):
        self.set_stub(has_lock=True, locked=True, idle_timeout=600)
        # Patched where the hold is started, not subprocess.Popen: refresh() runs pass-cli
        # through that same module, and a mock there would stand in for the stub too.
        with mock.patch.object(self.hold, "_launch_command") as launch:
            self.assertEqual(self.hold.detach(), 10)
        launch.assert_not_called()

    def test_a_file_left_by_a_dead_process_is_not_a_hold(self):
        self.state.runtime_dir().mkdir(parents=True, exist_ok=True)
        (self.state.runtime_dir() / "hold.json").write_text(json.dumps({"pid": 2**22 + 7}))
        self.assertIsNone(self.hold.active())
        self.assertFalse((self.state.runtime_dir() / "hold.json").exists())


class OutsideThePanel(unittest.TestCase):
    """Started from plasmashell, a hold must not die with plasmashell's cgroup."""

    def setUp(self):
        from protonpass_tray import hold

        self.hold = hold

    def test_with_a_user_manager_it_is_a_unit_of_its_own(self):
        env = {"PATH": "/opt/bin:/usr/bin", "XDG_SESSION_ID": "4"}
        with (
            mock.patch.object(self.hold.background, "use_systemd", lambda: True),
            mock.patch.dict(os.environ, env),
        ):
            command = self.hold._launch_command()
        self.assertEqual(command[:2], ["systemd-run", "--user"])
        self.assertIn(f"--unit={self.hold.UNIT}", command)
        self.assertIn("--collect", command)
        # A unit does not inherit the caller's environment: where pass-cli is, and the
        # session whose screen lock ends the hold, have to be handed over.
        self.assertIn("--setenv=PATH=/opt/bin:/usr/bin", command)
        self.assertIn("--setenv=XDG_SESSION_ID=4", command)
        self.assertEqual(command[-3:], ["-m", "protonpass_tray", "hold"])

    def test_without_one_it_is_a_process_in_a_new_session(self):
        with mock.patch.object(self.hold.background, "use_systemd", lambda: False):
            command = self.hold._launch_command()
        self.assertEqual(command[1:], ["-m", "protonpass_tray", "hold"])


class InTheBackground(Harness):
    """The real thing: a detached process, ended by --stop and by a lock."""

    def setUp(self):
        super().setUp()
        from protonpass_tray import hold

        self.hold = hold
        self.set_stub(has_lock=True, locked=False, idle_timeout=600)
        # The child is a fresh interpreter: it needs the sources and no real logind session.
        for key, value in {"PYTHONPATH": str(ROOT / "src"), "XDG_SESSION_ID": ""}.items():
            self._saved.setdefault(key, os.environ.get(key))
            os.environ[key] = value
        self.addCleanup(self._kill_leftover)

    def _kill_leftover(self):
        record = self.hold.active()
        if record:
            os.kill(int(record["pid"]), 9)

    def test_detach_then_stop(self):
        self.assertEqual(self.run_cli("hold", "--detach"), 0)
        self.assertIn("kept open", self.out)
        pid = int(self.hold.active()["pid"])
        self.assertEqual(self.run_cli("hold", "--stop"), 0)
        self.assertIsNone(self.hold.active())
        self.assertFalse(self.state.load().held())
        self._gone(pid)

    def test_locking_ends_the_hold(self):
        self.assertEqual(self.run_cli("hold", "--detach"), 0)
        pid = int(self.hold.active()["pid"])
        self.assertEqual(self.run_cli("lock"), 0)
        self.assertIsNone(self.hold.active())
        self.assertEqual(self.state.load().status, self.state.Lock.LOCKED)
        self._gone(pid)

    def test_detach_on_a_locked_session_says_so_and_starts_nothing(self):
        self.set_stub(has_lock=True, locked=True, idle_timeout=600)
        self.assertEqual(self.run_cli("hold", "--detach"), 10)
        self.assertIsNone(self.hold.active())

    def test_the_choice_is_remembered_shown_and_asks_nothing(self):
        self.assertEqual(self.run_cli("hold", "--through-screen-lock", "on", "--json"), 0)
        self.assertIs(json.loads(self.out)["hold_through_screen_lock"], True)
        self.assertEqual(self.stub_calls(), [], "a choice is not an API call")
        self.assertEqual(self.run_cli("status", "--refresh"), 0)
        self.assertTrue(self.state.load().hold_through_screen_lock, "a check keeps it")
        self.assertEqual(self.run_cli("hold", "--through-screen-lock", "off"), 0)
        self.assertFalse(self.state.load().hold_through_screen_lock)

    def test_a_second_detach_does_not_start_a_second_hold(self):
        self.run_cli("hold", "--detach")
        first = self.hold.active()["pid"]
        self.assertEqual(self.run_cli("hold", "--detach"), 0)
        self.assertEqual(self.hold.active()["pid"], first)

    def _gone(self, pid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            # A child of this test process lingers as a zombie until reaped.
            try:
                if os.waitpid(pid, os.WNOHANG)[0] == pid:
                    return
            except ChildProcessError:
                return
            time.sleep(0.05)
        self.fail(f"hold process {pid} still running")


if __name__ == "__main__":
    unittest.main()
