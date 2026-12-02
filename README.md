<p align="center">
  <img src="assets/icon-128.png" width="96" alt="" />
</p>

<h1 align="center">tide</h1>

<p align="center">
  a youtube music client for linux.<br />
  native qt6 on top of mpv, with your whole account in it.
</p>

<p align="center">
  <img src="assets/media/hero.avif" width="820" alt="tide playing a song, the backdrop pulsing with the bass" />
</p>

```sh
yay -S tide
```

not on arch? see [install](#install). first launch signs you into youtube music in a small window of its own, or through the browser you already use. that's the setup.

## your youtube music, all of it

<table>
  <tr>
    <td width="50%"><img src="assets/media/home.png" alt="home" /><br /><b>home.</b> your feed: recently played, quick picks, listen again, charts, new releases, moods.</td>
    <td width="50%"><img src="assets/media/song-page.png" alt="song page" /><br /><b>song pages.</b> plays, likes, credits, other recordings, and the comments. timestamps in them seek.</td>
  </tr>
  <tr>
    <td><img src="assets/media/queue.png" alt="queue with radio on" /><br /><b>radio.</b> when the queue runs low it keeps going from what you're playing, and skips fan re-uploads. save the queue as a playlist in one click.</td>
    <td><img src="assets/media/lyrics.png" alt="synced lyrics in fullscreen" /><br /><b>lyrics.</b> youtube's own synced lyrics, with lrclib and netease as backup. <code>F11</code> puts them next to big art.</td>
  </tr>
</table>

your library is all there too: songs, albums, artists you follow, playlists. likes, follows and playlist edits go to your account, and history shows what you played everywhere, not only in tide. tide can also report plays so your recommendations keep up (off unless you turn it on).

## two ways to look at it

<table>
  <tr>
    <td width="50%"><img src="assets/media/brutalist.png" alt="brutalist" /></td>
    <td width="50%"><img src="assets/media/modern.png" alt="modern" /></td>
  </tr>
  <tr>
    <td><b>brutalist.</b> monospace, hard edges, nothing moves.</td>
    <td><b>modern.</b> springy controls, soft corners, a backdrop that takes its colour from the cover and moves with the bass.</td>
  </tr>
</table>

pick one on first launch and switch whenever. each keeps its own theme and tweaks. 16 themes between them, and a theme editor for more in the plugin store.

## the rest

<table>
  <tr>
    <td width="50%"><img src="assets/media/visualizer.avif" alt="visualizer" /><br /><b>visualizer.</b> up to four tiles, built from a beat map of the song, so you see the drop coming.</td>
    <td width="50%"><img src="assets/media/player-bar.avif" alt="player bar customizer" /><br /><b>your own player bar.</b> long-press it, then drag, resize and pick what shows.</td>
  </tr>
</table>

also: a mini player, a 10-band eq and reverb rack, 0.5× to 2× speed, sleep timer, mpris, tray.

## plugins

tide 3 ships with less. get the rest from the plugin store.

the plugins button in the rail opens it. pick one, read what it does and what it can touch, click install, and it's running. uninstall is one click too, with an undo.

| plugin | what it does |
|---|---|
| discord presence | the song on your discord profile, with the lyric line if you like |
| extra sources | soundcloud, bandcamp, mixcloud, your subsonic or navidrome server, and spotify as sources |
| local files | the music on your computer, with covers |
| more visualizer tiles | the loudness river, a spectrogram, a halo round the cover, a beat tapper |
| precise lyric timing | listens to the song and puts each word where it's sung. karaoke mode comes with it |
| tide powertools | the theme, glyph and keymap editors |
| instrumental finder | mute lyrics: swaps in the song's instrumental, at the same spot |
| steamvr | a watch on your wrist that opens tide in vr |
| lights | openrgb and wled lights in the cover's colours, on the bass |
| kde desktop | your plasma accent (and wallpaper, if you like) follows the song |

writing your own: the [tide-plugins](https://github.com/captiencelovesarch/tide-plugins) readme is the guide. drop a folder in `~/.config/tide/plugins/` and it shows up in the store, marked not from the store.

## other sources

youtube music is the main thing, and the only source built in. everything else comes from a plugin and goes in the same queue:

| source | how | what works |
|---|---|---|
| youtube music | built in | everything |
| soundcloud, bandcamp, mixcloud | the extra sources plugin | search |
| subsonic / navidrome | the extra sources plugin | search, playlists, albums, artists |
| spotify | the extra sources plugin | search and library only. playback is broken upstream ([why](#spotify)) |
| local files | the local files plugin | search, albums, artists |

had subsonic or spotify set up before tide 4? tide asks once to install the extra sources plugin, and your server and sign-in carry over.

## install

### linux

| distro | get | install |
|---|---|---|
| arch, manjaro, endeavouros | the AUR | `yay -S tide` |
| ubuntu, debian, mint, pop!_os | the `.deb` from the [latest release](https://github.com/captiencelovesarch/tide/releases/latest) | open it, or `sudo apt install ./tide_*.deb` |
| fedora, opensuse | the `.rpm` from the [latest release](https://github.com/captiencelovesarch/tide/releases/latest) | open it, or `sudo dnf install ./tide-*.rpm` |
| anything else | the `.AppImage` from the [latest release](https://github.com/captiencelovesarch/tide/releases/latest) | `chmod +x tide-*.AppImage`, then run it |

the `.deb`, `.rpm` and AppImage carry their own copy of everything tide runs on, so they work on ubuntu 22.04, debian 12, fedora 41 and anything newer. there's also a `.tar.zst` of the same thing: unpack it anywhere and run `tide/tide`.

the sign-in window uses your system's webkitgtk. the `.deb` and `.rpm` bring it along. with the AppImage, install `webkit2gtk-4.1` and python's gtk bindings (`python3-gi` / `python3-gobject`) if it's missing, or sign in through your browser instead.

### windows

coming with tide 4.

### macos

coming with tide 4.

<details>
<summary><b>from source</b></summary>

from a checkout:

```sh
git clone https://github.com/captiencelovesarch/tide.git
cd tide
PYTHONPATH=src python -m tide
```

needs python 3.12+, PySide6, mpv + python-mpv, ytmusicapi, yt-dlp, mutagen, cryptography, numpy and pywebview (with webkitgtk and python's gtk bindings for the sign-in window). the visualizer wants `parec` from pipewire-pulse. a flatpak manifest lives in [`flatpak/`](flatpak/) if you want to build one.

</details>

<details>
<summary><b>how sign-in works</b></summary>

google doesn't let outside apps log into youtube music the usual way. so tide opens google's own sign-in page in a small window, keeps the session that comes out of it, and closes the window. nothing of that window stays behind.

or it borrows the session from your browser instead. it reads the cookies through yt-dlp (chromium, helium, chrome, brave, vivaldi, edge, opera, whale, firefox) with your keyring's permission, and keeps the session fresh while it runs. if google ends it anyway, tide tells you and re-imports in one click. the cookies never leave your machine.

</details>

<details>
<summary><b id="spotify">spotify</b></summary>

spotify comes with the extra sources plugin. search and your library work. playback has been silent since spotify's february 2026 change broke librespot's audio decryption. if librespot fixes it, tide plays again without an update.

</details>

<details>
<summary><b>keys</b></summary>

all rebindable in the keymap editor (tide powertools, in the store).

| key | does |
|---|---|
| `Space` | play / pause |
| `Ctrl+←` `Ctrl+→` | previous / next |
| `Ctrl+↑` `Ctrl+↓` | volume |
| `[` `]` `\` | slower / faster / reset speed |
| `Ctrl+1` … `Ctrl+9` | home, library, queue, lyrics, history, visualizer, sources, fx, settings |
| `Ctrl+L` | search |
| `Ctrl+H` | like |
| `Ctrl+M` | mini player |
| `F11` | fullscreen |

</details>

<details>
<summary><b>where your stuff lives</b></summary>

| path | what |
|---|---|
| `~/.config/tide/settings.toml` | settings. the app writes it, you don't have to |
| `~/.config/tide/themes/` | your themes |
| `~/.config/tide/browser.json`, `yt_cookies.txt` | the youtube session (0600) |
| `~/.config/tide/plugin-settings/` | each plugin's settings |
| `~/.local/share/tide/plugins/installed/` | plugins from the store |
| `~/.config/tide/plugins/` | plugins of your own |
| `~/.cache/tide/` | art, lyrics, beat maps, history |

more in [SECURITY.md](SECURITY.md).

</details>

---

[changelog](CHANGELOG.md) · [contributing](CONTRIBUTING.md) · [GPL-3.0-or-later](LICENSE) · not affiliated with youtube, google or spotify

<sub>made with care, claude, and a lot of "lol let's just add that too"</sub>
