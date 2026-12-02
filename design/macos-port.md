# macOS port

tide 4 is "the same tide everywhere". This file is the Mac's side of
that: how the build is made, and where each Linux-only part stands on a
Mac. The Windows side is in `windows-port.md`.

Nobody on the team owns a Mac. The build is made and tested only by
GitHub Actions on Apple's machines (`.github/workflows/macos.yml`), so
nothing here has been seen on a real screen or touched with a real mouse.

## The build

- `mac/tide.spec`: PyInstaller makes `tide.app`. libmpv and ffmpeg are
  Homebrew's; PyInstaller copies every library they link to into the app
  and points them at the copies, so the app needs no Homebrew. deno comes
  from its releases.
- `mac/launch.py`: the frozen entry point. Puts `bin/` on PATH, points
  python-mpv at the bundled libmpv, points ssl at certifi's certificates
  (the bundled python's own list is on the build machine only), and sends
  output to `~/Library/Logs/tide/tide.log` when opened from Finder.
- `tide --selftest`: imports everything, checks ffmpeg and deno, plays a
  second of tone through libmpv to no sound card, opens a Qt window
  through the cocoa plugin, calls the Now Playing framework once, and
  starts the sign-in window's process, which loads tide's first page in
  WKWebView, runs a script there and checks the Safari user agent.
- CI builds two .dmg files, Apple Silicon and Intel, both on macOS 15, mounts each, copies the app out like a person would and runs
  the self test on that copy.
- Homebrew's libraries are built for the macOS they were built on, so the
  .dmg files need macOS 15 or newer (GitHub has no older Mac runners).
  The app's Info.plist says so, and an older Mac gets a clear "needs a
  newer macOS" instead of a crash.

### Signing

The app is signed ad hoc (`codesign --sign -`). Apple Silicon refuses to
run code with no signature at all; an ad-hoc one is enough for that. It is
not enough for Gatekeeper:

- A .dmg downloaded in a browser is quarantined. Opening tide the first
  time, macOS says it "can't check it for malicious software" and offers
  only "done" or "move to trash". On macOS 15 and newer the way past is
  System Settings → Privacy & Security → scroll down → "open anyway",
  then confirm with a password. (The old right-click → open trick no
  longer works there.) After that it opens normally.
- Or, in Terminal: `xattr -dr com.apple.quarantine /Applications/tide.app`.

Notarizing would make it open like any app. That needs:

1. An Apple Developer Program membership, $99 a year, in the user's name.
2. A "Developer ID Application" certificate, exported as a .p12, stored in
   the repo's secrets with its password.
3. An app-specific password or an App Store Connect API key for
   `notarytool`, also in the secrets.
4. In CI: sign with that certificate and the hardened runtime
   (`--options runtime`, plus entitlements for python: allow unsigned
   executable memory and disable library validation, since the bundled
   libraries are re-signed), `xcrun notarytool submit --wait` the .dmg,
   then `xcrun stapler staple` it.

## Parity with Linux

Status words: **works** (built for macOS and checked in CI or by tests
against fakes), **untested** (the same code as Linux, never run on a Mac),
**off** (turned off cleanly on macOS, with the reason), **can't**.

| Linux feature | macOS | Notes |
|---|---|---|
| YouTube Music playback (mpv, yt-dlp, deno) | works | bundled; the self test plays a tone through libmpv |
| Sign-in window | works in CI | WKWebView with a Safari user agent. CI checks it opens and runs a page; nobody has signed in through it on a Mac |
| Sign-in by browser import | untested | yt-dlp reads Firefox, Chrome, Brave, Edge, Vivaldi, Opera and Chromium on a Mac (`browser_import.py` now looks in `~/Library/Application Support`). A Chromium browser's key is in the keychain, which asks once |
| Sign-in by pasted headers | untested | no platform code |
| Config, data, cache | works | `~/Library/Application Support/tide` and `~/Library/Caches/tide`. XDG variables still win |
| Media keys, headphone buttons | works against fakes (Apple Silicon); off on Intel | `mac_media.py`: MPRemoteCommandCenter through pyobjc. `test_mac_media.py`; the self test calls the real framework once |
| Now Playing (Control Center, menu bar): song, cover, position | works against fakes | MPNowPlayingInfoCenter, same module |
| Shuffle, repeat, seek from the system | works against fakes | same |
| Volume, raise, quit from the system | can't | Now Playing has no such controls |
| Menu bar icon (the tray) | untested | QSystemTrayIcon is an NSStatusItem on a Mac. The one-colour icon is a template image, so the menu bar tints it light or dark |
| Close hides to the menu bar | untested | as on Linux. cmd+Q and the Dock's quit really quit (`app.py` marks the window before Qt asks it to close) |
| Dock icon brings the window back | untested | clicking tide in the Dock or switching to it with no window showing opens the main window |
| One tide at a time | untested | the same unix socket, in `$TMPDIR` (per user on a Mac). Finder already opens a running app instead of a second one |
| UI sounds | untested | `afplay`, which every Mac has; the self test finds it |
| Screen stays on in fullscreen | untested | `caffeinate -d -w <pid>` while the hold lasts |
| Visualizer, mini visualizer, live bass pulse | off | macOS has no loopback: hearing another app's output (or tide's own) needs a virtual audio driver or the screen recording permission. Capture says "macos can't listen to what's playing" and the fullscreen visualizers and the backdrop pulse use the beat maps. ScreenCaptureKit (macOS 13+) can capture an app's audio; that is the route if it's wanted |
| Visualizer audio device picker | off | "(no audio capture on macos)" |
| Voice search (plugin api, steamvr panel) | untested | the default mic through the bundled ffmpeg (avfoundation). The Info.plist says why tide wants the mic; macOS asks once |
| Halo backdrop | untested, one difference | no input mask (on a Mac it would clip the glow too), so a click on the visible glow lands on tide. needs eyes on a real screen |
| Drawn titlebar, rounded corners, edge resize | untested | Qt |
| Mini player keep-on-top | untested | Qt hint |
| Fullscreen visualizers | untested | QRhiWidget, which is Metal on a Mac |
| Updates | works | a toast links the new version, as on Linux. No self-updating on a Mac |
| Plugin store: install, update, remove | untested | no platform code |
| Store "needs" checks (process) | untested | `ps` instead of `/proc` |
| Plugin: discord presence | untested | Discord's socket is in `$TMPDIR`, which `discord_ipc.py` already looks in |
| Plugin: precise lyric timing | untested | onnxruntime is in the bundle, the self test loads it |
| Plugin: steamvr | can't | SteamVR has no Mac version |
| Plugin: lights | untested | OpenRGB's sdk server, if it's running |
| Plugin: kde desktop | can't | Plasma only |
| Memory trim (malloc_trim) | can't | glibc only |
| Lyrics, history, themes, layouts, fonts | untested | no platform code |

## Not done

- Media keys and Now Playing on the Intel build. pyobjc's CoreMedia
  module (MediaPlayer pulls it in) won't load from the bundle there:
  first it couldn't find Apple's swift runtime (fixed in the workflow by
  pointing its links at `/usr/lib/swift`), then a CoreMedia symbol
  (`CMVideoFormatDescriptionCreateFromH264ParameterSets`) wasn't found.
  The CI log prints the module's links (`otool -L`) for whoever picks it
  up. The app runs without media keys there, and the self test only
  notes it on Intel.

- Notarizing (above): needs the user's Apple Developer account.
- One universal .dmg instead of two: Homebrew has no universal libmpv, so
  that would mean merging two builds with `lipo`.
- Audio capture through ScreenCaptureKit.
- Anything visual: the window, the halo, the menu bar icon, dark mode,
  the fonts at Retina sizes. CI can only say they load.
