"""`login`: pass-cli's browser sign-in, started from a face, with the password never near us."""

import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from common import ROOT, Harness

STUB_PAGE = "https://account.proton.me/desktop/login?app=pass#payload=stub"


class SigningIn(Harness):
    def setUp(self):
        super().setUp()
        from protonpass_tray import login

        self.login = login
        self.set_stub(signed_out=True)
        self.browser = Path(str(self.state_file) + ".browser")

    def finish_in_the_browser(self, how="ok", after=0.3):
        def later():
            time.sleep(after)
            self.browser.write_text(how)

        threading.Thread(target=later, daemon=True).start()

    def test_the_page_is_opened_and_the_state_checked_after(self):
        seen = []

        def on_url(url):
            st = self.state.load()
            seen.append((url, st.signing_in(), st.describe()))
            self.finish_in_the_browser()

        lines = []
        outcome = self.login.run(on_url=on_url, log=lines.append)
        self.assertEqual(seen, [(STUB_PAGE, True, "Signing in - finish in your browser")])
        # Signed in, and the new session has no lock yet: what the faces offer next.
        self.assertEqual(outcome.state.status, self.state.Lock.NO_LOCK)
        self.assertFalse(self.state.load().sign_in_url)
        self.assertIsNone(self.login.active())
        self.assertNotIn("payload", " ".join(lines), "the address is not for a log")

    def test_a_failed_sign_in_says_what_pass_cli_said(self):
        outcome = self.login.run(on_url=lambda url: self.finish_in_the_browser("fail"))
        self.assertEqual(outcome.exit_code, 12)
        self.assertIn("Error in web login flow", outcome.message)
        self.assertEqual(self.state.load().status, self.state.Lock.NO_SESSION)
        self.assertFalse(self.state.load().signing_in())

    def test_a_signed_in_session_is_not_signed_in_again(self):
        self.set_stub(has_lock=True, locked=False, idle_timeout=600)
        outcome = self.login.run(on_url=self.fail)
        self.assertIn("Already signed in", outcome.message)
        self.assertNotIn("login", self.stub_calls())

    def test_it_gives_up_after_the_timeout(self):
        outcome = self.login.run(on_url=lambda url: None, timeout=0.5)
        self.assertIn("timed out", outcome.message)
        self.assertIsNone(self.login.active())

    def test_only_proton_account_pages_go_to_the_browser(self):
        with mock.patch.object(self.login.subprocess, "Popen") as popen:
            self.assertFalse(self.login.open_page("https://example.com/account.proton.me/x"))
            self.assertFalse(self.login.open_page("file:///etc/passwd"))
        popen.assert_not_called()

    def test_any_state_but_no_session_ends_what_the_faces_show(self):
        st = self.state.State(
            lock="no-session", sign_in_url=STUB_PAGE, sign_in_until=time.time() + 60
        )
        self.state.save(st)
        self.assertTrue(self.state.record(self.state.Lock.NO_SESSION, source="t").signing_in())
        self.assertFalse(self.state.record(self.state.Lock.LOCKED, source="t").sign_in_url)


class InTheBackground(Harness):
    """The real thing: detached as a face starts it, its page opened, given up by --stop."""

    def setUp(self):
        super().setUp()
        from protonpass_tray import login

        self.login = login
        self.set_stub(signed_out=True)
        for key, value in {"PYTHONPATH": str(ROOT / "src"), "XDG_SESSION_ID": ""}.items():
            self._saved.setdefault(key, os.environ.get(key))
            os.environ[key] = value
        self.addCleanup(self._kill_leftover)

    def _kill_leftover(self):
        record = self.login.active()
        if record:
            os.kill(int(record["pid"]), 9)

    def test_detach_opens_the_page_and_stop_gives_it_up(self):
        opened = []
        outcome = self.login.detach(on_url=opened.append)
        self.assertEqual(outcome.exit_code, 0, outcome.message)
        self.assertEqual(opened, [STUB_PAGE])
        # Pressed again: the same page, not a second sign-in.
        self.login.detach(on_url=opened.append)
        self.assertEqual(opened, [STUB_PAGE, STUB_PAGE])
        self.assertEqual(self.stub_calls().count("login"), 1)
        self.assertTrue(self.login.stop())
        self.assertIsNone(self.login.active())
        self.assertFalse(self.state.load().signing_in())

    def test_with_a_user_manager_it_is_a_unit_of_its_own(self):
        with mock.patch.object(self.login.background, "use_systemd", lambda: True):
            command = self.login._launch_command()
        self.assertIn(f"--unit={self.login.UNIT}", command)
        self.assertEqual(command[-2:], ["login", "--in-background"])


if __name__ == "__main__":
    unittest.main()
