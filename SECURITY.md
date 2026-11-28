# Security

protonpass-tray handles one secret: the lock code of a Proton Pass CLI session. It never sees
a vault item, a password or a key - those stay inside `pass-cli` - but a flaw here can still
leak the code, unlock a session you did not mean to unlock, or show "locked" while the
session is open. Those are the reports this file is for.

## Reporting

Please report privately, through GitHub's
[private vulnerability reporting](https://github.com/retienne/protonpass-tray/security/advisories/new)
for this repository, not in a public issue. You should hear back within a week. A fix ships as
a new release, with an advisory naming you, unless you would rather it did not.

A bug in `pass-cli` itself, or in the Proton Pass service, belongs to Proton:
<https://proton.me/security/bug-bounty>. When it is not clear which side a problem lies on,
report it here; it will be forwarded if it turns out to be Proton's.

## What counts

- The lock code reaching a place it should not: the argv of `protonpass-tray`, the
  environment, a log, the cache in `$XDG_RUNTIME_DIR`, a notification, or a field that keeps
  it after it was sent.
- A face showing the session as locked while it is unlocked, or a state the engine did not
  report.
- An unlock, lock removal or timeout change that happens without the user asking for it.
- Anything in the release artefacts (the wheel, the sdist, the `.plasmoid`, the GNOME zip)
  that the tagged source does not contain.

## What does not

- The code sitting for a fraction of a second in the argv of the shell the Plasma widget pipes
  it through. That trade is deliberate and explained under "Three rules the code is built on"
  in the README.
- Attacks that need a process already running as you. The lock protects against a person at
  your keyboard; a process with your user's rights can read the keyring, ptrace the shell or
  log keys in any dialog.
- How strong the lock code is. The CLI accepts a four-digit PIN, and whether the API limits
  wrong attempts is not documented.

## Supported versions

Only the latest release gets fixes.
