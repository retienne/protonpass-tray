/*
 * The KDE face of protonpass-tray. A widget, not a program: every decision is made by the
 * `protonpass-tray` command, which this installs nothing of and only ever calls.
 *
 * SIX THINGS WORTH KNOWING BEFORE CHANGING THIS FILE
 *
 * 1. The state comes from the engine's cache FILE, never from asking the API. The Proton Pass
 *    lock is an idle timer, so a widget that polled for its icon would keep the session
 *    unlocked for ever - and be right. Opening the popup IS allowed to ask: that is a person
 *    looking at it and expecting an answer, not a timer.
 *
 * 2. Reading that file means `cat`, not XMLHttpRequest. QML refuses GET on a file:// URL
 *    unless QML_XHR_ALLOW_FILE_READ=1 is in plasmashell's environment, which a widget cannot
 *    arrange and a user should not have to.
 *
 * 3. The WORDING is this file's own. The cache carries a state name and two numbers; it does
 *    not carry a sentence, and a widget that printed `parsed["description"]` showed the user
 *    the string "no-lock" until 2026-11-11.
 *
 * 4. The lock code is typed here and reaches the engine on stdin: `printf | protonpass-tray
 *    --code-stdin`. That puts it in the argv of one short-lived shell, where another process
 *    of this same user could read it for a fraction of a second. That is a deliberate trade
 *    and not an oversight. QML can neither write a file nor open a socket, so the only
 *    alternative is for the engine to raise a dialog of its own, which is a second window for
 *    something that belongs in this one; and the lock defends against a person at your
 *    keyboard, not against a process already running as you - one of those can read the
 *    keyring, ptrace plasmashell, or keylog any dialog in any case. The code is never passed
 *    as an ARGUMENT to protonpass-tray, and the field is cleared the moment it is sent.
 *
 * 5. Running anything from QML means Plasma5Support's executable data engine. It is a
 *    compatibility layer that Plasma 6 has shipped no declarative replacement for.
 *
 * 6. A prompt waiting in a terminal announces itself in asking/*.json beside the state file,
 *    and rewrites its file while it waits. One not rewritten lately is ignored: it was killed.
 *    The notification is in a file of its own, behind a Loader, so that a machine without
 *    org.kde.notification loses the notification and not the widget.
 */

import QtQuick
import QtQuick.Effects
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.components as PlasmaComponents3
import org.kde.plasma.extras as PlasmaExtras
import org.kde.kirigami as Kirigami
import org.kde.plasma.plasma5support as Plasma5Support

PlasmoidItem {
    id: root

    readonly property string engine: "protonpass-tray"

    property string lockState: "unknown"
    property int idleTimeout: 0
    property double since: 0
    // While `protonpass-tray hold` runs: until when the session may be shown as kept open.
    // Pushed forward by every round of the hold, so it lapses on its own if the hold dies.
    property double heldUntil: 0
    // The remembered choice to hold on through a screen lock (settings.py in the engine).
    property bool holdThroughScreenLock: false
    property string statePath: ""
    property bool engineMissing: false
    property bool busy: false
    // What pass-cli said when a finished check could not tell the state. Empty otherwise.
    property string reason: ""
    // While `protonpass-tray login` waits for the browser. The sign-in itself happens on
    // Proton's page: no password ever passes through this widget.
    property string signInUrl: ""
    property real signInUntil: 0
    readonly property bool signingIn: lockState === "no-session" && signInUrl !== ""
                                      && signInUntil > nowSeconds
    property string lastError: ""

    // Prompts waiting for the code somewhere, see (6). Each is {id, who, since, alive}.
    property var waiting: []
    readonly property int staleAfter: 15     // seconds; asking.py's STALE_S
    // Long enough that a person at that very terminal has answered and needs no telling.
    readonly property int tellAfter: 4
    property var told: ({})
    readonly property string waitingText: waiting.length === 0 ? ""
        : waiting[0].who + (waiting.length > 1 ? " and " + (waiting.length - 1) + " more" : "")
          + (waiting.length > 1 ? " are" : " is") + " waiting for the lock code."

    // The engine's exit codes, which are its interface and not its prose: 10 locked, 11 no
    // lock, 12 not signed in. Each means "here is the state", not "something went wrong", and
    // the state is already on screen in this widget's own words - so painting stderr red for
    // one put a second, redder copy of the same sentence beside it, reading as a failure.
    // Only 2 (usage), 3 (unrecognised) and 4 (no pass-cli) are faults worth showing.
    readonly property var stateCodes: [0, 10, 11, 12]
    property double nowSeconds: Date.now() / 1000

    readonly property bool locked: lockState === "locked"
    readonly property bool held: lockState === "unlocked" && heldUntil > nowSeconds
    readonly property int expiresIn: {
        if (lockState !== "unlocked" || idleTimeout <= 0 || since <= 0 || held)
            return -1;
        var left = Math.floor(since + idleTimeout - nowSeconds);
        return left > 0 ? left : 0;
    }

    // See (3): the sentences live here, not in the cache.
    readonly property string headline: {
        if (engineMissing)
            return "protonpass-tray is not installed";
        switch (lockState) {
        case "locked": return "Locked";
        case "unlocked": return "Unlocked";
        case "no-lock": return "No lock set up";
        case "no-session": return signingIn ? "Signing in" : "Not signed in to Proton Pass";
        // A finished check that could not read the answer is not one still running: it said
        // "Checking…" for good on 2026-11-29, over a session pass-cli had signed out.
        default: return reason !== "" && !busy ? "Couldn't tell the state" : "Checking…";
        }
    }

    readonly property string detail: {
        switch (lockState) {
        case "locked": return "Enter your code to use Proton Pass again.";
        case "no-lock": return "Choose a code, and the session will lock itself when idle.";
        case "no-session":
            return signingIn ? "Finish signing in in your browser."
                             : "Sign in through your browser to use Proton Pass.";
        case "unlocked":
            if (held)
                return holdThroughScreenLock
                    ? "Kept open until you lock it, even while the screen is locked"
                    : "Kept open until you lock it or your screen locks";
            return expiresIn >= 0 ? "Locks itself in " + spell(expiresIn) + " if unused" : "";
        default: return reason !== "" && !busy ? "pass-cli said: " + reason : "";
        }
    }

    // Our own glyph, a terminal with the state in its screen, in the panel's text colour; the
    // same files the Qt tray draws, copied here because the widget ships on its own.
    readonly property string glyph: {
        switch (lockState) {
        case "locked": return "locked";
        case "unlocked": return "unlocked";
        case "no-lock": return "no-lock";
        default: return "unknown";
        }
    }
    // Dimmed is for "cannot say". Locked is an ordinary state, and the padlock says it.
    readonly property bool bright: lockState === "unlocked" || lockState === "locked"
                                   || lockState === "no-lock"

    // The Proton Pass application's own mark, REFERENCED from the user's installation and
    // never shipped here, as a badge in the glyph's top-right corner: it says which service
    // the status is about. Only ever a badge - until 2026-11-26 the icon WAS the mark, and an
    // unlocked session sat in the panel looking exactly like the Proton Pass application.
    // A third-party tool may say which service a status is about; it may not dress up as it.
    //
    // The mark alone on transparency, the way the browser extension shows it; else the theme's
    // proton-pass, else no badge at all.
    readonly property string markPath: "file:///usr/lib/proton-pass/resources/assets/"
        + "Square44x44Logo.targetsize-256_altform-unplated.png"
    readonly property string markSource: markProbe.status === Image.Ready ? markPath : "proton-pass"
    Image {
        // Kirigami.Icon does not say whether a FILE it was given exists; this does.
        id: markProbe
        visible: false
        asynchronous: true
        source: root.markPath
        sourceSize.width: 1
    }

    // The icon, drawn the same in the panel and in the popup's heading.
    component StateIcon: Item {
        id: stateIcon
        property bool active: false
        // The tray's BADGE and GAP: the mark takes 46 % of the width, and a one-pixel gap at
        // panel size is cut around it, so its purple does not run into the title bar.
        readonly property real badge: Math.round(width * 0.46)
        readonly property real gap: Math.max(1, Math.round(width / 22))
        readonly property bool badged: mark.valid
        // A desktop rendered in software runs no shaders, so MultiEffect would draw nothing
        // and leave the mark alone in the panel. There the glyph is shown as it is, uncut, and
        // not recoloured either, as Kirigami's isMask needs a shader too: black, still legible.
        readonly property bool shaders: GraphicsInfo.api !== GraphicsInfo.Software

        Item {
            id: art
            anchors.fill: parent
            visible: !stateIcon.shaders
            layer.enabled: stateIcon.shaders
            Kirigami.Icon {
                // A file of our own: no icon theme carries this name, so there is nothing for
                // Kirigami to find in its place - see the note on the badge it replaced.
                anchors.fill: parent
                source: Qt.resolvedUrl("../icons/protonpass-tray-" + root.glyph + ".svg")
                isMask: true
                color: Kirigami.Theme.textColor
                active: stateIcon.active
            }
        }
        Item {
            // The mark drawn larger, as an eraser: what it covers is cut out of the glyph.
            id: cutout
            anchors.fill: parent
            visible: false
            layer.enabled: stateIcon.shaders
            Kirigami.Icon {
                source: root.markSource
                width: stateIcon.badge + 2 * stateIcon.gap
                height: width
                anchors.right: parent.right
                anchors.top: parent.top
            }
        }
        MultiEffect {
            anchors.fill: parent
            visible: stateIcon.shaders
            source: art
            maskEnabled: stateIcon.badged
            maskSource: cutout
            maskInverted: true
        }
        Kirigami.Icon {
            id: mark
            source: root.markSource
            fallback: ""
            visible: valid
            width: stateIcon.badge
            height: width
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.rightMargin: stateIcon.gap
            anchors.topMargin: stateIcon.gap
        }
    }

    // pass-cli accepts 30 to 900 seconds and nothing outside it.
    readonly property var timeouts: [
        { label: "30 seconds", value: 30 },
        { label: "2 minutes", value: 120 },
        { label: "5 minutes", value: 300 },
        { label: "10 minutes", value: 600 },
        { label: "15 minutes", value: 900 }
    ]
    function timeoutIndex(seconds) {
        for (var i = 0; i < timeouts.length; i++)
            if (timeouts[i].value === seconds)
                return i;
        return -1;
    }

    preferredRepresentation: compactRepresentation
    toolTipMainText: "Proton Pass"
    toolTipSubText: {
        if (lastError !== "")
            return lastError;
        if (held)
            return headline + " - kept open until you lock it";
        if (expiresIn > 0)
            return headline + " - locks itself in " + root.spell(expiresIn);
        return headline;
    }

    function spell(seconds) {
        var m = Math.floor(seconds / 60);
        var s = seconds % 60;
        return m > 0 ? m + "m " + s + "s" : s + "s";
    }

    // Single quotes, with any embedded quote closed and reopened the POSIX way. The code is
    // typed by a person and will not normally contain one, which is exactly why it must be
    // handled: the one that does would otherwise end the quoting and run as a command.
    function quoted(text) {
        return "'" + String(text).split("'").join("'\\''") + "'";
    }

    Plasma5Support.DataSource {
        id: shell
        engine: "executable"
        connectedSources: []

        onNewData: function (source, data) {
            disconnectSource(source);
            var out = (data["stdout"] || "").trim();
            var status = data["exit code"];

            if (source.indexOf("XDG_RUNTIME_DIR") !== -1) {
                root.statePath = out;
                root.readState();
                return;
            }
            if (source.indexOf("cat ") === 0 && source.indexOf("/asking/") !== -1) {
                root.applyWaiting(out);      // nothing waiting is an empty answer
                return;
            }
            if (source.indexOf("cat ") === 0) {
                if (status === 0 && out !== "")
                    root.applyState(out);
                return;
            }

            root.busy = false;
            // 127 is the shell's "command not found": the widget is installed, the engine is
            // not. A store can only ever deliver this half of the program.
            root.engineMissing = (status === 127);
            if (root.engineMissing)
                return;
            // Whatever the engine said when it failed. Dropping this on the floor is what made
            // a setup that could not run look exactly like one that had worked.
            root.lastError = (root.stateCodes.indexOf(status) !== -1)
                ? "" : root.engineSaid(status, data["stderr"] || "");
            root.readState();
        }

        function exec(command) {
            connectSource(command);
        }
    }

    // The line of the engine's stderr worth showing. Its own failures are one sentence, but a
    // Python crash starts "Traceback (most recent call last):" and names the problem on its
    // LAST line - after a move to a new system, "No module named 'protonpass_tray'" from a
    // pipx environment built for the old Python, which the first line said nothing about.
    // 126 is the shell's "found it, cannot run it": an interpreter that is gone.
    readonly property string reinstallHint: "Reinstalling it usually fixes this: pipx reinstall protonpass-tray"

    function engineSaid(status, stderr) {
        var lines = stderr.trim().split("\n").filter(function (l) { return l.trim() !== ""; });
        if (status === 126)
            return "The protonpass-tray command cannot start. " + reinstallHint;
        if (lines.length === 0)
            return "";
        if (lines[0].indexOf("Traceback (most recent call last)") === 0)
            return "protonpass-tray crashed: " + lines[lines.length - 1].trim() + ". "
                   + reinstallHint;
        return lines[0];
    }

    function run(args) {
        if (root.engineMissing)
            return;
        root.busy = true;
        shell.exec(root.engine + " " + args);
    }

    // See (4): on stdin, never as an argument.
    function runWithCode(args, code) {
        if (root.engineMissing)
            return;
        root.busy = true;
        shell.exec("printf '%s' " + root.quoted(code) + " | " + root.engine + " " + args
                   + " --code-stdin");
    }

    function readState() {
        if (statePath === "")
            return;
        shell.exec("cat " + statePath);
        // The touch says that someone here would be told: `unlock --wait` waits only then.
        shell.exec("cat " + statePath.replace("state.json", "asking/*.json") + " 2>/dev/null; touch "
                   + statePath.replace("state.json", "listening"));
    }

    function applyWaiting(text) {
        var now = Date.now() / 1000;
        var found = [];
        var lines = text.split("\n");
        for (var i = 0; i < lines.length; i++) {
            try {
                var one = JSON.parse(lines[i]);
                if (one["id"] && now - one["alive"] < root.staleAfter)
                    found.push(one);
            } catch (e) {
                // an empty line, or one being written
            }
        }
        root.waiting = found;

        // Told once each, so closing the notification means "I have seen it". Not while the
        // popup is open: it says the same thing, with the field to type in.
        var fresh = false;
        for (var j = 0; j < found.length; j++) {
            if (root.told[found[j].id] || now - found[j].since < root.tellAfter)
                continue;
            root.told[found[j].id] = true;
            fresh = true;
        }
        if (notice.item === null)
            return;
        if (found.length === 0 || root.expanded)
            notice.item.close();
        else if (fresh)
            notice.item.tell(root.waitingText);
    }

    Loader {
        id: notice
        source: "Notice.qml"
        Connections {
            target: notice.item
            ignoreUnknownSignals: true
            function onWanted() { root.expanded = true; }
        }
    }

    function applyState(text) {
        try {
            var parsed = JSON.parse(text);
            root.lockState = parsed["lock"] || "unknown";
            root.idleTimeout = parsed["idle_timeout"] || 0;
            root.since = parsed["since"] || 0;
            root.heldUntil = parsed["held_until"] || 0;
            root.holdThroughScreenLock = parsed["hold_through_screen_lock"] === true;
            root.reason = parsed["reason"] || "";
            root.signInUrl = parsed["sign_in_url"] || "";
            root.signInUntil = parsed["sign_in_until"] || 0;
        } catch (e) {
            root.lockState = "unknown";
            root.reason = "";
        }
    }

    onExpandedChanged: {
        // root.expanded, not the bare name: Qt 6 reads that as the signal's injected
        // parameter, deprecated, and says so in plasmashell's log on every start.
        if (!root.expanded)
            return;
        if (notice.item !== null)
            notice.item.close();
        root.run("status --refresh --json");
    }

    Component.onCompleted: shell.exec(
        "sh -c 'echo ${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/protonpass-tray/state.json'")

    Timer {
        interval: 2000
        running: true
        repeat: false
        onTriggered: root.run("status --refresh --json")
    }

    Timer {
        // The countdown, and the inference when it runs out. No process, no API call.
        interval: 1000
        running: true
        repeat: true
        onTriggered: {
            root.nowSeconds = Date.now() / 1000;
            if (root.lockState === "unlocked" && root.expiresIn === 0)
                root.lockState = "locked";
        }
    }

    Timer {
        // Pick up what the command line or another face may have written. One `cat`.
        interval: 5000
        running: true
        repeat: true
        onTriggered: root.readState()
    }

    compactRepresentation: MouseArea {
        id: compact
        property bool wasExpanded: false
        activeFocusOnTab: true
        Accessible.name: root.headline
        Accessible.role: Accessible.Button

        StateIcon {
            anchors.fill: parent
            active: compact.containsMouse
            opacity: (root.bright ? 1.0 : 0.45) * (root.busy ? 0.5 : 1.0)
        }

        onPressed: wasExpanded = root.expanded
        onClicked: root.expanded = !wasExpanded
    }

    fullRepresentation: PlasmaExtras.Representation {
        id: popup
        // Exactly as tall as what the state on show needs. A fixed minimum left the unlocked
        // view - a bar, one setting and a button - floating in twice its own height. The page
        // adds its header and padding to contentHeight itself, so implicitHeight is the fit.
        contentHeight: body.implicitHeight + Kirigami.Units.largeSpacing * 2
        Layout.minimumWidth: Kirigami.Units.gridUnit * 16
        Layout.preferredWidth: Kirigami.Units.gridUnit * 18
        Layout.minimumHeight: implicitHeight
        Layout.preferredHeight: implicitHeight
        Layout.maximumHeight: implicitHeight

        header: PlasmaExtras.PlasmoidHeading {
            RowLayout {
                anchors.fill: parent
                spacing: Kirigami.Units.largeSpacing
                StateIcon {
                    opacity: root.bright ? 1.0 : 0.45
                    Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                    Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                }
                ColumnLayout {
                    spacing: 0
                    Layout.fillWidth: true
                    PlasmaExtras.Heading {
                        level: 3
                        text: root.headline
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                    }
                    PlasmaComponents3.Label {
                        visible: text !== ""
                        text: root.detail
                        opacity: 0.7
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                }
                // Check now, where KDE's own popups keep their refresh: a corner, not a
                // footer button competing with the one action that matters.
                PlasmaComponents3.ToolButton {
                    visible: !root.busy && !root.engineMissing
                    icon.name: "view-refresh"
                    display: PlasmaComponents3.AbstractButton.IconOnly
                    text: "Check now"
                    onClicked: root.run("status --refresh --json")
                    PlasmaComponents3.ToolTip { text: "Check now" }
                }
                PlasmaComponents3.BusyIndicator {
                    visible: root.busy
                    running: root.busy
                    Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                    Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                }
            }
        }

        ColumnLayout {
            id: body
            anchors.fill: parent
            anchors.margins: Kirigami.Units.largeSpacing
            spacing: Kirigami.Units.largeSpacing

            // --- unlocked: how long is left, and a way to end it now --------------------
            ColumnLayout {
                visible: root.lockState === "unlocked"
                spacing: Kirigami.Units.smallSpacing
                Layout.fillWidth: true

                PlasmaComponents3.ProgressBar {
                    visible: root.expiresIn >= 0
                    from: 0
                    to: Math.max(root.idleTimeout, 1)
                    value: Math.max(root.expiresIn, 0)
                    Layout.fillWidth: true
                }
            }

            // --- unlocked: how long idle is too long, changed with the code -------------
            GridLayout {
                visible: root.lockState === "unlocked"
                columns: 2
                columnSpacing: Kirigami.Units.smallSpacing
                rowSpacing: Kirigami.Units.smallSpacing
                Layout.fillWidth: true

                PlasmaComponents3.Label { text: "Lock after" }
                PlasmaComponents3.ComboBox {
                    id: changeBox
                    model: root.timeouts
                    textRole: "label"
                    valueRole: "value"
                    // A lock made in a terminal can have a time that is not in the list.
                    displayText: currentIndex < 0 ? root.spell(root.idleTimeout) : currentText
                    function follow() {
                        currentIndex = root.timeoutIndex(root.idleTimeout);
                    }
                    readonly property bool changed: currentIndex >= 0
                                                    && currentValue !== root.idleTimeout
                    Component.onCompleted: follow()
                    Layout.fillWidth: true
                    Connections {
                        target: root
                        function onIdleTimeoutChanged() { changeBox.follow(); }
                        function onExpandedChanged() {
                            changeBox.follow();
                            changeField.text = "";
                        }
                    }
                }

                // Only once there is something to change: the code is not needed before that.
                PlasmaComponents3.Label {
                    visible: changeBox.changed
                    text: "Code"
                }
                RowLayout {
                    visible: changeBox.changed
                    spacing: Kirigami.Units.smallSpacing
                    Layout.fillWidth: true

                    PlasmaComponents3.TextField {
                        id: changeField
                        echoMode: TextInput.Password
                        placeholderText: "Your lock code"
                        inputMethodHints: Qt.ImhSensitiveData
                        Layout.fillWidth: true
                        onAccepted: changeButton.go()
                    }
                    PlasmaComponents3.Button {
                        id: changeButton
                        text: "Change"
                        enabled: !root.busy && changeField.text !== ""
                        function go() {
                            if (changeField.text === "" || !changeBox.changed)
                                return;
                            root.lastError = "";
                            root.runWithCode("set-timeout " + changeBox.currentValue,
                                             changeField.text);
                            changeField.text = "";
                        }
                        onClicked: go()
                    }
                }

                // A mode, so a switch: it shows whether the session is held, and turning it
                // off is the same gesture as turning it on. Resets the idle timer on purpose
                // until the session is locked or, unless chosen below, the screen locks - the
                // one exception to rule (1), see hold.py.
                PlasmaComponents3.Switch {
                    id: keepSwitch
                    text: "Keep unlocked until I lock it"
                    checked: root.held
                    enabled: !root.busy
                    onToggled: {
                        root.run(checked ? "hold --detach" : "hold --stop");
                        checked = Qt.binding(function () { return root.held; });
                    }
                    Layout.columnSpan: 2
                    Layout.fillWidth: true
                }

                // Off unless chosen: with it on, the session stays open behind the lock
                // screen. Shown while a hold runs, and applies to that hold at once.
                PlasmaComponents3.CheckBox {
                    visible: root.held
                    text: "Even while the screen is locked"
                    checked: root.holdThroughScreenLock
                    enabled: !root.busy
                    onToggled: {
                        root.run("hold --through-screen-lock " + (checked ? "on" : "off"));
                        checked = Qt.binding(function () { return root.holdThroughScreenLock; });
                    }
                    Layout.columnSpan: 2
                    Layout.fillWidth: true
                    Layout.leftMargin: Kirigami.Units.gridUnit
                }
            }

            PlasmaComponents3.Button {
                visible: root.lockState === "unlocked"
                text: "Lock now"
                icon.name: "object-locked"
                enabled: !root.busy
                onClicked: root.run("lock")
                Layout.fillWidth: true
            }

            PlasmaComponents3.Label {
                visible: root.waitingText !== "" && root.lockState !== "unlocked"
                text: root.waitingText
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }

            // --- not signed in: pass-cli's browser sign-in -----------------------------
            PlasmaComponents3.Button {
                visible: root.lockState === "no-session" && !root.signingIn
                text: "Sign in…"
                icon.name: "internet-web-browser"
                enabled: !root.busy
                onClicked: root.run("login --detach")
                Layout.fillWidth: true
            }

            RowLayout {
                visible: root.signingIn
                spacing: Kirigami.Units.smallSpacing
                Layout.fillWidth: true

                PlasmaComponents3.Button {
                    text: "Open the page again"
                    icon.name: "internet-web-browser"
                    enabled: !root.busy
                    onClicked: root.run("login --detach")
                    Layout.fillWidth: true
                }
                PlasmaComponents3.Button {
                    text: "Cancel"
                    icon.name: "dialog-cancel"
                    enabled: !root.busy
                    onClicked: root.run("login --stop")
                }
            }

            // --- locked: the code, and nothing else ------------------------------------
            RowLayout {
                visible: root.locked || (root.lockState === "unknown" && !root.engineMissing)
                spacing: Kirigami.Units.smallSpacing
                Layout.fillWidth: true

                PlasmaComponents3.TextField {
                    id: unlockField
                    echoMode: TextInput.Password
                    placeholderText: "Code"
                    inputMethodHints: Qt.ImhSensitiveData
                    Layout.fillWidth: true
                    onAccepted: unlockButton.go()
                    // Opened from the panel or from a notification, it is to type this.
                    onVisibleChanged: if (visible) forceActiveFocus()
                    Connections {
                        target: root
                        function onExpandedChanged() {
                            if (root.expanded && unlockField.visible)
                                unlockField.forceActiveFocus();
                        }
                    }
                }
                PlasmaComponents3.Button {
                    id: unlockButton
                    text: "Unlock"
                    icon.name: "object-unlocked"
                    enabled: !root.busy && unlockField.text !== ""
                    function go() {
                        if (unlockField.text === "")
                            return;
                        root.runWithCode("unlock", unlockField.text);
                        unlockField.text = "";       // see (4): cleared the moment it is sent
                    }
                    onClicked: go()
                }
            }

            // --- no lock yet: choose a code, confirm it, choose when ---------------------
            GridLayout {
                visible: root.lockState === "no-lock"
                columns: 2
                columnSpacing: Kirigami.Units.smallSpacing
                rowSpacing: Kirigami.Units.smallSpacing
                Layout.fillWidth: true

                PlasmaComponents3.Label { text: "Code" }
                PlasmaComponents3.TextField {
                    id: pinField
                    echoMode: TextInput.Password
                    placeholderText: "A PIN is fine"
                    inputMethodHints: Qt.ImhSensitiveData
                    Layout.fillWidth: true
                }

                PlasmaComponents3.Label { text: "Again" }
                PlasmaComponents3.TextField {
                    id: pinAgain
                    echoMode: TextInput.Password
                    inputMethodHints: Qt.ImhSensitiveData
                    Layout.fillWidth: true
                    onAccepted: createButton.go()
                }

                PlasmaComponents3.Label { text: "Lock after" }
                PlasmaComponents3.ComboBox {
                    id: timeoutBox
                    model: root.timeouts
                    textRole: "label"
                    valueRole: "value"
                    currentIndex: 3
                    Layout.fillWidth: true
                }
            }

            PlasmaComponents3.Label {
                visible: root.lastError !== ""
                text: root.lastError
                color: Kirigami.Theme.negativeTextColor
                font: Kirigami.Theme.smallFont
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }

            RowLayout {
                visible: root.lockState === "no-lock"
                Layout.fillWidth: true
                spacing: Kirigami.Units.smallSpacing

                PlasmaComponents3.Button {
                    id: createButton
                    visible: root.lockState === "no-lock"
                    text: "Create the lock"
                    icon.name: "object-locked"
                    enabled: !root.busy && pinField.text !== ""
                    function go() {
                        if (pinField.text === "")
                            return;
                        if (pinField.text !== pinAgain.text) {
                            root.lastError = "The two codes are different.";
                            return;
                        }
                        root.lastError = "";
                        root.runWithCode("setup --idle-timeout " + timeoutBox.currentValue,
                                         pinField.text);
                        pinField.text = "";
                        pinAgain.text = "";
                    }
                    onClicked: go()
                    Layout.fillWidth: true
                }
            }
        }
    }
}
