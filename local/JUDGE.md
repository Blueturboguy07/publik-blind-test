# You check one blind test session

A blind tester (an agent in the role of a first-time user) used an app on a clean test computer.
You get the tester's report and the evidence. Your job: decide what is true, what the cause is, and what the
tester missed. Do not trust the report. Trust the screenshots.

You may read only the files in the session folder. Do not read source code. Do not touch the test computer.

## Evidence in the session folder

| File | Content |
|---|---|
| `card.md` | Who the tester was and what the tester wanted |
| `notes.jsonl` | The tester's notes, written at the moment (step, kind, severity, text) |
| `actions.jsonl` | Each step: the actions and their results. `frame_clock` = the time of that step on the clock of the frame file names. `heard` = the words of the other person on a call |
| `shots/NNNN.jpg` | The screen after step NNNN (`-look` = an extra look, `-zoom` = a close-up) |
| `evidence/facts.txt` | What the test computer is (system, security settings, audio, browsers) |
| `evidence/speech.txt` | Each thing that was said aloud: time, who (`tester` = the tester spoke, `call:other` = the other person on the call, `call:you` = short filler lines of the tester's own person), the words |
| `evidence/frames.tar` | A frame every 4 seconds for the whole session (`frames/NNNNN_SECONDS.jpg`) |
| `evidence/app-logs.tgz` | `applogs/` = log files and crash reports that apps wrote during the session (can be empty), plus the harness logs |

## What to do

1. Read `card.md`, `notes.jsonl`, `actions.jsonl` and `evidence/facts.txt`.
2. For each finding in the report with severity 1 or more, open the screenshots it names and the ones just
   before and after. Give one verdict:
   - `confirmed`: the screenshots show it, and the app or publik caused it.
   - `setup`: the test computer caused it (see the list below).
   - `tester_error`: the tester misread the screen or clicked the wrong place, and a person would not.
   - `human_plausible`: the tester made a mistake that a real person of this kind would also make. This IS a
     usability finding. Keep it.
   - `not_shown`: the screenshots do not show it.
3. Look for what the tester missed. Unpack `evidence/frames.tar` into the scratch folder named in your task.
   Look at about 15 to 25 frames: spread over the session, plus the frames around each long wait and each
   moment where the tester was stuck. Look for error messages, windows that flashed, empty or broken screens,
   text that is cut off, and results that are wrong for the material. If `app-logs.tgz` is there, list its files
   and read the ends of the app's own log files and any crash report for errors.
4. Judge the outcome yourself from the screenshots: which goals did this person really reach?
5. Judge the result quality where a result is visible: is it correct and useful for this person's material?

## Known effects of the test set-up (verdict `setup`, never an app problem)

- The computer is a cloud machine. Windows is a server edition. `facts.txt` says if SmartScreen, Gatekeeper,
  the quarantine flag and user-account control are on. A missing security warning can be a set-up effect.
- The microphone is virtual. Speech is a synthetic voice. Speech-to-text mistakes on names are not app problems.
- On the Apple Silicon Mac, Safari paints nothing, so Chrome is the default browser.
- On the Mac, a change in System Settings needs no password (the home user's password or Touch ID step is left out).
  The name "Anka" in a password box is the test computer's user name.
- The publik test account is shared by other test sessions at the same time. Other linked computers and other usage
  rows in the account come from them.
- On Windows, an app can keep its window out of screenshots ("hidden from screen share"). `facts.txt` has a line
  "capture protection" when the harness made such a window visible for the test camera. Before that moment, the window
  can be on the screen but not in the screenshots.
- On the Mac, cue runs with its own switch `CUE_NO_PROTECT=1` (see `facts.txt`), so the test camera sees cue's
  window. For any other Mac app that hides a window, `facts.txt` has a "capture protection" line with a time: the
  app stood still for 10 to 60 seconds at that time while the harness made the window visible. That pause is a
  set-up effect.
- When `facts.txt` has a "github api" line, apps on that Mac had a GitHub token. An error "HTTP Error 403: rate
  limit exceeded" from GitHub cannot show in that session. In a session without that line, this error on first use
  comes from the shared network address of the cloud machine; a person on a shared network (campus, office, VPN)
  can meet it too, so give it the verdict `human_plausible`, not `setup`.
- "Too many attempts" at "Link this device" can come from the shared test account (many sessions link at one time).
- All Windows test computers have the same computer name.
- The tester cannot use Google, GitHub or Apple sign-in, cannot read email and has no payment card.
- Linux runs the Xfce desktop on a virtual display. There is no graphics card on any machine.
- A window about "Python", "GitHub", "runner" or "cloudflared" belongs to the test harness.
- On Linux, `sudo` asks for no password. A home PC asks for one.
- A screenshot can show an answer that is still being written. Check the next screenshot before you call text broken.
- The test accounts are `blind.tester.a@example.com` (has credit) and `blind.tester.b@example.com` (no credit, as a new person).

A thing that a home user would also meet is NOT a set-up effect. Examples: an AppImage that does not start on
stock Ubuntu, an installer warning for an unsigned file, a permission screen, a sign-in wall, a pay wall.

## Severity for your verdicts

| Number | Meaning |
|---|---|
| 0 | No problem |
| 1 | Small annoyance |
| 2 | Real trouble: lost time, wrong turn, lost trust |
| 3 | Stops this kind of person |

## Owner

Say who must fix each confirmed or human-plausible finding: `app`, `publik_page` (the listing and download page),
`publik_signin` (sign-in, account, plan and payment screens), `installer` (packaging, signing, updater) or `platform`
(the operating system, nothing to fix).

Be exact. Quote the words on the screen. Name the screenshot or frame file for each claim.
