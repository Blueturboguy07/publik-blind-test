# publik blind test

A test harness for first-time-user tests of desktop apps.

A clean GitHub runner (Mac, Windows or Linux) starts with a screen bridge. A remote tester sees only the screen
and uses only the mouse and the keyboard. The tester gets no source code, no documents and no shell.

- `bridge/bridge.py`: the screen bridge on the test machine.
- `setup/`: makes the runner behave like a home computer where it can, and records where it cannot.
- `.github/workflows/session.yml`: one test session.
- `local/bt.py`: the tester's command.

The workflow uploads only the public tunnel address. The address is useless without the session token.
Screenshots and notes stay on the tester's side.
