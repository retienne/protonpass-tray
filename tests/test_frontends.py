"""The two desktop front-ends, checked as data.

Neither can be exercised here - one needs a Plasma panel, the other runs inside gnome-shell -
so what is testable is the part that silently rots: the metadata three files have to agree
about, and the two security properties that are only properties as long as nobody adds a
convenience to the QML.
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLASMOID = ROOT / "plasmoid"
GNOME = ROOT / "gnome-extension"
APPSTREAM_ID = "io.github.retienne.protonpass-tray"


def strip_comments(source: str) -> str:
    """Enough comment stripping for QML and JS to look at the CODE alone.

    A line comment is only taken as one where it is not part of a URL, so that the `file://`
    in the QML survives - this is a test helper, not a parser, and it only has to avoid
    hiding something from the assertion.
    """
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(?<!:)//[^\n]*", "", source)


def package_version() -> str:
    text = (ROOT / "pyproject.toml").read_text()
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


class Versions(unittest.TestCase):
    """One release, four files. They drift the moment nothing compares them."""

    def test_the_python_package_and_its_module_agree(self):
        module = (ROOT / "src" / "protonpass_tray" / "__init__.py").read_text()
        self.assertIn(f'__version__ = "{package_version()}"', module)

    def test_the_plasmoid_agrees(self):
        meta = json.loads((PLASMOID / "metadata.json").read_text())
        self.assertEqual(meta["KPlugin"]["Version"], package_version())

    def test_the_gnome_extension_agrees(self):
        meta = json.loads((GNOME / "metadata.json").read_text())
        self.assertEqual(meta["version-name"], package_version())


class PlasmoidMetadata(unittest.TestCase):
    def setUp(self):
        self.meta = json.loads((PLASMOID / "metadata.json").read_text())

    def test_it_is_a_plasma_6_applet(self):
        self.assertEqual(self.meta["KPackageStructure"], "Plasma/Applet")
        self.assertIn("X-Plasma-API-Minimum-Version", self.meta)

    def test_the_id_matches_the_appstream_component(self):
        self.assertEqual(self.meta["KPlugin"]["Id"], APPSTREAM_ID)

    def test_it_declares_the_licence(self):
        self.assertEqual(self.meta["KPlugin"]["License"], "MIT")

    def test_the_main_qml_is_where_plasma_looks(self):
        self.assertTrue((PLASMOID / "contents" / "ui" / "main.qml").is_file())


class GnomeMetadata(unittest.TestCase):
    def setUp(self):
        self.meta = json.loads((GNOME / "metadata.json").read_text())

    def test_the_uuid_is_reverse_dns_and_matches_nothing_else(self):
        self.assertEqual(self.meta["uuid"], "protonpass-tray@retienne.github.io")

    def test_shell_versions_are_strings_of_plausible_releases(self):
        versions = self.meta["shell-version"]
        self.assertTrue(versions)
        for version in versions:
            self.assertIsInstance(version, str)
            self.assertTrue(version.isdigit() or "." in version, version)
            self.assertGreaterEqual(int(version.split(".")[0]), 45, "ESM extensions are 45+")

    def test_the_description_says_what_is_needed(self):
        # The store delivers this file and nothing else, so the description is the only place
        # a user learns that a command has to be installed too.
        self.assertIn("protonpass-tray", self.meta["description"])

    def test_it_is_an_esm_extension(self):
        source = (GNOME / "extension.js").read_text()
        self.assertIn("export default class", source)
        self.assertNotIn("imports.ui", source, "the pre-45 import system was removed")

    def test_the_states_that_differ_look_different(self):
        # GNOME 49 showed "no lock" with the open padlock of "unlocked": a session nothing
        # guards drawn the same as one that will lock itself.
        source = (GNOME / "extension.js").read_text()
        icons = dict(re.findall(r"'([a-z-]+)': '([a-z-]+-symbolic)'", source))
        mine = [icons[state] for state in ("locked", "unlocked", "no-lock", "unknown")]
        self.assertEqual(len(set(mine)), 4, icons)
        self.assertEqual(icons["no-session"], icons["unknown"], "as in the Qt and Plasma faces")

    def test_signals_outside_its_own_children_go_through_connect_object(self):
        # shexli (EGO-L-003) and the review guidelines want every signal let go in disable().
        # The menu's goes through connectObject, which drops it when the indicator is destroyed.
        source = (GNOME / "extension.js").read_text()
        self.assertNotIn("this.menu.connect(", source)
        self.assertIn("this.menu.connectObject(", source)

    def test_it_falls_back_to_the_runtime_dir_the_engine_uses(self):
        # cli.py and asking.py fall back to /run/user/<uid>; a user NAME there is another path.
        source = (GNOME / "extension.js").read_text()
        self.assertNotIn("get_user_name", source)
        self.assertIn("get_unix_user()", source)


class HowEachFaceHandsOverTheCode(unittest.TestCase):
    """Each face does it the only safe way its toolkit allows, and the difference between them
    is the whole reason these are asserted rather than trusted to stay put."""

    def test_the_plasma_widget_never_puts_the_code_in_an_argument(self):
        """The widget takes the code in its own popup, which is where a person expects to
        type it. QML can neither write a file nor open a socket, so it reaches the engine on
        stdin through a pipe - `printf | protonpass-tray --code-stdin`. That leaves it in the
        argv of one short-lived shell, which is a deliberate trade (see the file header); what
        must never happen is the code becoming an argument of protonpass-tray itself, where it
        would sit in `ps` for the whole run and in any shell history that captured it.
        """
        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        self.assertIn("--code-stdin", qml)
        self.assertIn("printf '%s' ", qml)
        self.assertNotIn("--code-file", qml)
        # The code is interpolated exactly once, into the printf, and quoted there.
        self.assertEqual(qml.count("root.quoted(code)"), 1)

    def test_the_plasma_widget_quotes_the_code(self):
        """A code containing a single quote would otherwise end the quoting and run as a
        command, in a shell this widget invoked. Asserted as a shape rather than as an exact
        escape sequence: what matters is that one function does the quoting and that every
        interpolation goes through it."""
        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        body = qml[qml.index("function quoted(") :]
        body = body[: body.index("\n    }")]
        self.assertIn("split", body)
        self.assertIn("join", body)
        self.assertIn("\\", body, "nothing in it escapes anything")
        # No other path may build a command out of a code.
        self.assertEqual(qml.count("quoted("), 2, "declared once, used once")

    def test_the_plasma_widget_clears_the_field(self):
        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        for field in ("unlockField", "pinField", "pinAgain", "changeField"):
            self.assertIn(f'{field}.text = "";', qml, field)

    def test_the_gnome_extension_pipes_the_code(self):
        """GJS can write to stdin, so there the code is typed in the panel and piped."""
        source = (GNOME / "extension.js").read_text()
        self.assertIn("--code-stdin", source)
        self.assertIn("set_password_char", source)
        self.assertNotIn("--code-file", source)

    def test_no_front_end_spawns_anything_but_the_engine(self):
        """A face that ran pass-cli directly would be a second implementation of the
        classifying - the part that has the tests - and the two would agree only at first.

        Checked at the CALL SITES rather than by searching the file, because both faces
        legitimately say "pass-cli" to the user: telling someone to run `pass-cli login` is
        the correct advice when there is no session, and an earlier version of this test
        failed on that sentence.
        """
        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        for call in re.findall(r"shell\.exec\((.*?)\);", qml, re.S):
            cleaned = call.replace("root.engine", "").replace("protonpass-tray", "")
            self.assertNotIn("pass-cli", cleaned, f"this runs pass-cli: {call.strip()[:60]}")

        js = (GNOME / "extension.js").read_text()
        spawned = re.findall(r"Gio\.Subprocess\.new\(\s*\[([^\]]*)\]", js, re.S)
        self.assertTrue(spawned, "the spawn call moved; this test no longer checks anything")
        for argv in spawned:
            self.assertTrue(
                argv.strip().startswith("ENGINE"), f"spawns something else: {argv.strip()}"
            )


if __name__ == "__main__":
    unittest.main()


class TheWaitingNotice(unittest.TestCase):
    """The widget and the engine agree by file: where it is and how long it is believed."""

    def test_the_widget_believes_a_prompt_as_long_as_the_engine_means(self):
        sys.path.insert(0, str(ROOT / "src"))
        from protonpass_tray import asking

        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        self.assertIn(f"staleAfter: {asking.STALE_S:.0f} ", qml)
        self.assertIn(f"{asking.directory().name}/*.json", qml)
        self.assertGreater(asking.STALE_S, 2 * asking.BEAT_S)

    def test_the_widget_says_it_is_listening(self):
        """`unlock --wait` waits only while something would tell its user."""
        qml = strip_comments((PLASMOID / "contents" / "ui" / "main.qml").read_text())
        self.assertIn("touch ", qml)
        self.assertIn('"listening"', qml)

    def test_the_notification_does_not_take_the_code(self):
        """Its reply field shows what is typed into it."""
        notice = strip_comments((PLASMOID / "contents" / "ui" / "Notice.qml").read_text())
        self.assertNotIn("reply", notice.lower())

    def test_the_widget_does_not_need_the_notification_module(self):
        qml = strip_comments((PLASMOID / "contents" / "ui" / "main.qml").read_text())
        self.assertNotIn("import org.kde.notification", qml)
        self.assertIn('source: "Notice.qml"', qml)


class SharedIcons(unittest.TestCase):
    """The glyphs exist twice, because the widget is distributed on its own and cannot reach
    into a Python package for them. Twice is fine; silently different is not."""

    GLYPHS = ("locked", "unlocked", "no-lock", "unknown")

    def test_the_plasmoid_glyphs_match_the_package_ones(self):
        for name in self.GLYPHS:
            engine = ROOT / "src" / "protonpass_tray" / "icons" / f"protonpass-tray-{name}.svg"
            widget = PLASMOID / "contents" / "icons" / f"protonpass-tray-{name}.svg"
            self.assertTrue(widget.is_file(), widget)
            self.assertEqual(engine.read_bytes(), widget.read_bytes(), name)

    def test_every_state_the_widget_names_has_a_glyph(self):
        qml = strip_comments((PLASMOID / "contents" / "ui" / "main.qml").read_text())
        block = qml[qml.index("property string glyph:") : qml.index("property bool bright:")]
        named = set(re.findall(r'return "([a-z-]+)"', block))
        self.assertEqual(named, set(self.GLYPHS))

    def test_the_proton_mark_is_only_ever_a_badge(self):
        """Until 2026-11-26 the icon WAS the mark, and an unlocked session sat in the panel
        looking exactly like the Proton Pass application beside it. Every place the widget
        draws the mark, it draws it at the badge's size, never filling the icon."""
        qml = strip_comments((PLASMOID / "contents" / "ui" / "main.qml").read_text())
        uses = [m.start() for m in re.finditer(r"source: root\.markSource", qml)]
        self.assertEqual(len(uses), 2, "the badge and its cut-out")
        for at in uses:
            item = qml[qml.rindex("Kirigami.Icon {", 0, at) : qml.index("}", at)]
            self.assertIn("stateIcon.badge", item)
            self.assertNotIn("anchors.fill", item)
        self.assertIn('"../icons/protonpass-tray-" + root.glyph', qml)

    def test_no_proton_artwork_is_shipped(self):
        """The Proton icon is referenced from the user's own installation, never vendored -
        this project must not carry someone else's mark, least of all into two stores."""
        for path in ROOT.rglob("*"):
            if path.is_file() and ".git/" not in str(path) and "proton-pass" in path.name:
                self.assertNotIn(
                    path.suffix, (".png", ".svg", ".ico", ".jpg"), f"{path} looks vendored"
                )


class AnUnreadableAnswerIsNotACheckInProgress(unittest.TestCase):
    """On 2026-11-29 a signed-out session read as "unknown", and both shell faces said
    "Checking..." over it for good. A finished check that could not tell says so, with
    pass-cli's own sentence; "Checking..." is for a check that is still running."""

    def test_both_shell_faces_read_the_reason_and_say_they_could_not_tell(self):
        for path in (PLASMOID / "contents" / "ui" / "main.qml", GNOME / "extension.js"):
            source = path.read_text()
            self.assertIn("reason", source, path.name)
            self.assertIn("Couldn't tell the state", source, path.name)
            self.assertIn("pass-cli said: ", source, path.name)


class ACrashedEngineSaysWhatBrokeIt(unittest.TestCase):
    """After a move to a new system the engine's pipx environment pointed at a Python that no
    longer had its packages, and the widget showed "Traceback (most recent call last):" -
    the first line of the crash, which names nothing. Both shell faces show the last line,
    where Python names the problem, and how to fix it."""

    def test_both_shell_faces_read_a_traceback_from_its_end(self):
        for path in (PLASMOID / "contents" / "ui" / "main.qml", GNOME / "extension.js"):
            source = path.read_text()
            self.assertIn("Traceback (most recent call last)", source, path.name)
            self.assertIn("lines[lines.length - 1]", source, path.name)
            self.assertIn("pipx reinstall protonpass-tray", source, path.name)


class EveryFaceSignsInThroughTheBrowser(unittest.TestCase):
    """Not signed in, a face offers pass-cli's browser sign-in - and never a password field."""

    def test_the_shell_faces_start_and_give_it_up_through_the_engine(self):
        qml = (PLASMOID / "contents" / "ui" / "main.qml").read_text()
        self.assertIn('"login --detach"', qml)
        self.assertIn('"login --stop"', qml)
        self.assertIn("sign_in_url", qml)
        js = (GNOME / "extension.js").read_text()
        self.assertIn("['login', '--detach']", js)
        self.assertIn("['login', '--stop']", js)
        self.assertIn("sign_in_url", js)

    def test_the_qt_tray_does_too(self):
        tray = (ROOT / "src" / "protonpass_tray" / "tray.py").read_text()
        self.assertIn("login.detach", tray)
        self.assertIn("login.stop", tray)


class EveryFaceOffersTheHold(unittest.TestCase):
    """`hold` is the one exception to "nothing polls", so it must be visible where it runs."""

    SOURCES = {
        "plasmoid": PLASMOID / "contents" / "ui" / "main.qml",
        "gnome": GNOME / "extension.js",
        "qt": ROOT / "src" / "protonpass_tray" / "tray.py",
    }

    def test_each_face_reads_held_until_from_the_cache(self):
        for face in ("plasmoid", "gnome"):
            self.assertIn("held_until", self.SOURCES[face].read_text(), face)
        self.assertIn("held()", self.SOURCES["qt"].read_text())

    def test_the_two_shell_faces_start_and_stop_it_through_the_engine(self):
        qml = self.SOURCES["plasmoid"].read_text()
        self.assertIn('"hold --detach"', qml)
        self.assertIn('"hold --stop"', qml)
        js = self.SOURCES["gnome"].read_text()
        self.assertIn("['hold', '--detach']", js)
        self.assertIn("['hold', '--stop']", js)

    def test_holding_through_a_screen_lock_is_a_choice_shown_while_held(self):
        qml = self.SOURCES["plasmoid"].read_text()
        self.assertIn('"hold --through-screen-lock "', qml)
        self.assertIn('parsed["hold_through_screen_lock"]', qml)
        js = self.SOURCES["gnome"].read_text()
        self.assertIn("['hold', '--through-screen-lock',", js)
        # A redraw sets the switch, and GNOME 50 calls that a toggle: it must not write back.
        self.assertIn("if (on !== this._holdThroughScreenLock)", js)
        self.assertIn("this._throughLockItem.visible = known && this._held();", js)
        qt = self.SOURCES["qt"].read_text()
        self.assertIn("self.act_through_lock.setVisible(self.state.held())", qt)

    def test_a_held_session_shows_no_countdown(self):
        # Each face computes its own countdown; each must stand it down while held, or it
        # would infer a lock the hold is there to prevent.
        self.assertRegex(self.SOURCES["plasmoid"].read_text(), r"since <= 0 \|\| held\)")
        self.assertIn(
            "if (this._held())\n            return -1;", self.SOURCES["gnome"].read_text()
        )
