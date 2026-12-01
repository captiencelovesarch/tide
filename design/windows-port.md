# Windows port

A friend wants tide on Windows. Most of tide is portable already (PySide6,
mpv, yt-dlp, ytmusicapi, numpy). This file lists the Linux-only parts and
what replaces each one, in the order they should land.

The person this is for isn't technical. Installing has to be one
downloaded file and double-clicking it, and launching has to be a Start
menu or desktop icon, like any other app. No terminal, no installing
Python, mpv or ffmpeg separately, no console window popping up, and no
error text that only makes sense to a developer. Anything that needs a
command to fix is a bug.

Nobody on the team runs Windows, so every phase ends with the friend
testing a build. Nothing here gets called done until it's been run on a
real Windows machine.

## Parity with Linux

Every feature Linux tide has, and where the Windows build stands on it.
Nothing in this table has been run on a real Windows machine. What "ran
under wine" means is spelled out below the table.

Status words: **works** (built for Windows, with tests that run on Linux
against fakes of the Windows APIs), **untested** (the same code as Linux,
no reason to fail, never run on Windows), **missing** (not built),
**can't** (can't exist on Windows, with the reason).

| Linux feature | Windows | Notes |
|---|---|---|
| YouTube Music playback (mpv, yt-dlp, deno) | untested | bundled, CI self test loads libmpv and finds the tools |
| Sign-in window | untested | WebView2, see phase 3 |
| Sign-in by browser import | can't (Chrome, Edge) | their cookies are app-bound encrypted. Firefox import works the same |
| Sign-in by pasted headers | untested | no platform code |
| Audio fx | untested | mpv filters plus bundled ffmpeg |
| Bass pulse from beat maps | untested | ffmpeg decode, bundled |
| Visualizer, mini visualizer, live bass pulse | works | `wasapi_capture.py`, a child process where Linux has parec. ran under wine. `test_wasapi_capture.py` |
| Capture hears only tide | works | WASAPI process loopback of tide's process tree, Windows 10 2004 and up. the one call wine can't run. if it won't open, capture drops to the whole output device by itself |
| Visualizer audio device picker | works | lists output devices by name. ran under wine |
| Voice search (plugin api, steamvr panel) | works | the default mic through the same child. ran under wine. onnxruntime is in the bundle |
| Media keys | works | SMTC through PyWinRT (`smtc.py`), plain hotkeys where SMTC can't be had. `test_smtc.py` |
| System media overlay: song, cover, position | works | same. names checked against PyWinRT 4.2's type stubs |
| Shuffle, repeat, speed, seek from the system | works | same |
| Volume, raise, quit from the system | can't | SMTC has no such controls |
| Tray icon and menu | untested | QSystemTrayIcon |
| One tide at a time, second launch raises the first | untested | named pipe instead of a unix socket. the second launch now hands Windows' foreground permission to the first |
| UI sounds | works | winsound, on a copy of each WAV scaled to the volume Linux plays at. ran under wine |
| Screen stays on in fullscreen | works | SetThreadExecutionState |
| Mini player keep-on-top | untested | Qt hint, as on X11 |
| Halo backdrop | works, one difference | no input mask (it would cut the glow off). a click on the visible glow lands on tide, not on what's behind it. needs eyes on a real screen |
| Drawn titlebar, rounded corners, edge resize | untested | Qt |
| Updates | untested | Windows updates itself, Linux shows a toast |
| Plugin store: install, update, remove | untested | no platform code |
| Store "needs" checks (process, steamvr, openrgb) | works | process list through toolhelp (ran under wine), steamvr and openrgb looked for where Windows puts them |
| Plugin: discord presence | untested | pypresence talks to Discord's named pipe |
| Plugin: extra sources, local files, vis tiles, powertools, instrumental finder | untested | no platform code |
| Plugin: precise lyric timing | untested | onnxruntime is in the bundle now, the self test loads it |
| Plugin: steamvr | untested | openvr and its dll are in the bundle now. the plugin itself has never run on Windows |
| Plugin: lights | missing, in tide-plugins | works if OpenRGB's sdk server is already on. starting OpenRGB itself reads /proc and PATH (`lights/launch.py`) |
| Plugin: kde desktop | can't | Plasma only |
| Spotify | can't (anywhere) | librespot's audio is broken upstream since 2026-02, also on Linux. not bundled |
| Subsonic, local files | untested | no platform code |
| Lyrics, history, themes, layouts, fonts | untested | no platform code |
| Memory trim (malloc_trim) | can't | glibc only, and Windows doesn't need it |
| Accurate clocks for pulse and lyric timing | works | Python 3.12's monotonic clock ticks every 15.6 ms on Windows. `launch.py` swaps in perf_counter |
| Text files read as UTF-8 | works | the exe runs in UTF-8 mode (`tide.spec`). the self test fails if it doesn't |

Ran under wine (wine 11.23 with a Windows Python 3.12, on the dev
machine, 2026-12-01): the capture child listing devices, recording an
output device (a quiet 440 Hz tone played through winsound came back at
the right pitch and level), recording the mic, its pipe back to a
Windows parent, the callback object `ActivateAudioInterfaceAsync` needs
(against a normal device, since wine has no process loopback),
`launch.py --capture`, and the toolhelp process list. Wine has no SMTC, so
media controls only have their tests.

Still open in the plugins repo, not here: lights can't start OpenRGB on
Windows, and the store's "how to get it" lines say `pacman`.

## Phase 1: starts and plays music

Things that crash at import or startup, or write to the wrong place.

- [x] `history.py`: `fcntl` doesn't exist on Windows. It now uses
      `msvcrt.locking` on the same sidecar lock file.
- [x] `config.py`: XDG paths. On Windows, config and data go under
      `%APPDATA%\tide` and cache under `%LOCALAPPDATA%\tide\cache`.
      If an XDG variable is set it still takes priority, so tests and
      people who set those on purpose keep working.
- [x] `app.py`: `mpris.py` imports `PySide6.QtDBus` at the top, and the
      Windows PySide6 wheels don't include QtDBus. The import only happens
      on Linux now, and the service is skipped on other platforms.
- [ ] `instance.py`: nothing to do. `QLocalServer` uses a named pipe on
      Windows, and the XDG_RUNTIME_DIR branch only runs inside a flatpak.
- [ ] `app.py`: nothing to do. The glibc `malloc_trim` setup already
      returns early when not on Linux.
- [ ] `ui/fullscreen.py`, `ui/mini.py`: the D-Bus imports are lazy and
      inside `try`, so they turn into no-ops. Test it anyway.
- [ ] mpv: python-mpv needs `libmpv-2.dll` next to the app or on PATH.
      Grab one from the shinchiro mpv-winbuild builds.
- [ ] ffmpeg: beat maps and some audio fx call `ffmpeg` by name. Ship
      `ffmpeg.exe` with the build. `beat_map.py` already checks
      `shutil.which("ffmpeg")` and skips when it's missing.
- [ ] Look for subprocess calls that rely on POSIX behaviour.
      `start_new_session=True` is ignored on Windows, which is fine, but
      any child process will flash a console window unless it's started
      with `creationflags=subprocess.CREATE_NO_WINDOW`.

Done when: the friend can install it, sign in, search, play a song, and
quit without errors.

## Phase 2: features that fell back quietly

All built on 2026-12-01. None of it has met a real Windows machine yet.

- [x] **Audio capture.** `audio_capture.py` and the plugin host read
      audio through `parec`, which is PulseAudio only. On Windows the same
      loop reads `tide.exe --capture ...` instead (`wasapi_capture.py`): a
      child that writes raw mono PCM to its stdout, like parec. A child
      and not a thread so the ctypes calls into WASAPI can't crash tide,
      and so stopping is just killing it. No package was added for it,
      the COM calls are hand-written.
      Auto mode records tide's own process tree (process loopback), which
      is Linux's "tide's stream only" and also covers a child like
      librespot. If that child exits before sending a sample, the feed
      marks it as not possible on this PC and records the default output
      device for the rest of the session. A device picked in settings is
      recorded as is. The child ends itself when tide's process is gone,
      and when the default output device changes under a device capture
      (the feed starts a new one).
- [x] **Media keys and the media overlay.** `smtc.py`. System Media
      Transport Controls through PyWinRT (`winrt-Windows.Media` and
      friends, the successor of `winsdk`). A desktop app gets its SMTC
      from a `MediaPlayer` that plays nothing, with its command manager
      off. If that fails (Windows N without the media feature pack, a
      server), the four media keys are registered as plain hotkeys.
      The installer's shortcuts now carry the same AppUserModelID as the
      process, which is how the overlay finds tide's name and icon.
- [x] **Keeping the screen on in fullscreen.**
      `SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED)`
      instead of org.freedesktop.ScreenSaver.
- [x] **Browser sign-in.** Replaced by the sign-in window, see phase 3.
- [x] **Mini keep-on-top.** `ui/mini.py` uses Qt's
      `WindowStaysOnTopHint` on Windows the same way it does on X11.
- [x] **Halo backdrop.** `QWindow.setMask` is the window's shape on
      Windows, not just its input region, so it cut the glow off. No mask
      is set there. Windows passes clicks through fully see-through
      pixels by itself; a click on the visible glow lands on tide. If
      that feels wrong on a real screen, the fix is a second, click-through
      window for the glow.
- [x] **Plugins.** The store's checks for a running process, SteamVR and
      OpenRGB know Windows. onnxruntime (lyric timing, voice) and openvr
      (steamvr) are in the bundle, since a store plugin can't bring
      compiled modules. kde stays Linux-only. lights needs a change in
      tide-plugins to start OpenRGB on Windows.
- [x] **UI sounds.** `winsound.PlaySound` with `SND_ASYNC`. It has no
      volume, so each WAV is rewritten once into the cache at the volume
      pw-play is given on Linux, and that copy is played.
- [x] **Local music folder.** `sources/local.py` already falls back to
      `~/Music`, which is right on Windows.
- [x] **Clocks and text files.** See the last two rows of the table.

What to look at first on a real Windows machine (the VM, then the
friend's PC). `%LOCALAPPDATA%\tide\cache\tide.log` after
`tide.exe --selftest` says which of these this Windows can do:

- the visualizer moves with tide's music and not with a video playing in
  a browser (`capture.log` next to `tide.log` if it doesn't move at all)
- media keys, and the overlay next to the volume flyout shows the song,
  the cover and "tide" with its icon
- ui sounds are as quiet as on Linux
- fullscreen keeps the screen on, and lets it sleep again after
- the halo backdrop shows its glow
- voice search hears the mic (Windows may ask for microphone access)

## Phase 3: packaging and releases

What the friend sees: download `tide-setup.exe`, double-click it, click
Next a couple of times, and tide is in the Start menu and on the desktop.

Built so far (all in `windows/`, plus `.github/workflows/windows.yml`):

- [x] `tide.spec`: PyInstaller, windowed, one-folder. Ships Python,
      `libmpv-2.dll`, `ffmpeg.exe`, `deno.exe` (yt-dlp needs a JS runtime
      for YouTube), and tide's package as plain files so the plugin scan
      and the themes/layouts/fonts lookups work unchanged.
- [x] `launch.py`: the exe's entry point. Puts `bin/` on PATH, sends
      stdout/stderr to `%LOCALAPPDATA%\tide\cache\tide.log` (a windowed
      exe has neither), starts every child process with
      `CREATE_NO_WINDOW`, and gives tide its own taskbar identity.
      `tide.exe --selftest` checks imports, libmpv, bundled data and tools,
      and the phase 2 parts: the capture child over its pipe, the winrt
      bindings, ui sounds, onnxruntime, openvr, UTF-8 mode. What only
      depends on the machine (no sound card on a CI runner, no SMTC on a
      server) is written to the log and doesn't fail the test.
- [x] `tide.iss`: Inno Setup. Per-user install with no admin prompt and no
      folder picker. The only choices are a desktop icon checkbox (ticked)
      and "Open tide now". Upgrades close a running tide and replace the
      old files.
- [x] `fetch-bin.ps1`, `make_ico.py`: grab mpv/ffmpeg/deno, build the
      `.ico` from the PNGs.
- [x] Workflow: runs by hand or on a `v*` tag, builds, installs silently
      on the runner, runs the installed exe's self test, uploads the
      installer as an artifact and attaches it to the tag's release.
- [ ] First real run on the runner. Only the spec and the self test have
      been tried, and only on Linux.

- Errors that currently only go to stderr (mpris failure, missing ffmpeg)
  either go away on Windows or show up as a plain toast. No one will
  ever see stderr there.
- [x] Updates, with nothing to click through: on every launch the
      Windows build checks the latest release, downloads its
      `tide-setup.exe` in the background (size and sha256 checked), and
      shows one toast, "tide X is ready. restart to update". Restart quits,
      the installer runs silently and reopens tide. If the toast is
      ignored, the update installs silently the next time tide quits.
      The workflow runs on "release published", so every release gets an
      installer attached. Without one, nothing updates.
- Builds run on a GitHub Actions `windows-latest` runner, so nobody needs
  a Windows box to make a release. The installer goes on the GitHub
  release next to the Linux bundles, with one obvious download link on
  the site.
- SmartScreen will show "Windows protected your PC" for an unsigned
  installer. Until there's a code signing certificate, the download page
  needs a short note with a screenshot: click "More info", then "Run
  anyway". Signing would remove that step, so it's worth doing if more
  people end up using the Windows build.
- Sign-in has to work without any terminal steps either. Chrome and Edge
  on Windows encrypt their cookies so outside programs can't read them,
  and Google won't sign anyone in to QtWebEngine, so tide opens Google's
  sign-in page in the system webview instead (`tide/signin_window.py`,
  pywebview on WebView2). It runs as its own process, `tide.exe --signin
  <dir>`, because pywebview and Qt can't share one. The window closes
  itself once YouTube Music loads signed in, tide saves the cookies as a
  session it owns (`owned=True`, so `yt_session` rotates it) and deletes
  the webview's profile. Device-bound sessions are switched off in
  WebView2 for that window, or the copied session would stop working
  within hours. The installer adds the WebView2 runtime when a PC lacks
  it. Firefox import and pasted headers stay as fallbacks. This replaced
  an earlier flow that opened Edge on a profile of tide's own.
  Linux signs in the same way (WebKitGTK, asked for by name because
  pywebview would pick QtWebEngine on KDE), and so will the Mac build
  (WKWebView). Browser import stays underneath on every system.
- [ ] Still to check on a real Windows machine: Google accepts the
      sign-in in that window, the saved session has no
      `__Secure-1PSIDRTS` cookie (`signin.log` says "device-bound:
      False"), and it still plays a day later.

## Open questions

- Windows 10 and 11, or only 11? Everything here works on 10. Capturing
  only tide needs 10 version 2004 or newer; older ones capture the whole
  output device.
