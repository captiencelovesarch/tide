# Changelog

what changed in each tide release, newest first. the format loosely follows [keep a changelog](https://keepachangelog.com/en/1.1.0/), and versions are roughly [semver](https://semver.org/), with a fourth number for a polish release on top of a tagged one.

downloads are on the [github releases](https://github.com/captiencelovesarch/tide/releases) page.

## [4.0.1] — 2026-12-07 — a fresh windows, and a mac's own buttons

### Added
- **menus at the top of the screen on a mac:** playback, view, window and help, with settings and quit under tide's name, where every mac program has them. it only said "tide" up there.

### Fixed
- **on a freshly installed windows, tide couldn't reach the plugin store or update itself.** a new windows only has a few of the certificates that websites are checked against, and gets the rest as its own programs need them. tide went by those, and github's weren't among them. the windows build brings its own list now, like the mac one does. if you installed 4.0.0 on windows and the plugins page says it couldn't reach the store, download the installer again: that copy can't update itself.
- **on a mac, the window's buttons were the linux and windows row at the top right.** they're a mac's three lights at the top left now, close first, with the title in the middle.
- pressing play on the home page's card, or install on a plugin, could send the page to its bottom.
- once anything but the wheel had moved a page (the scrollbar, a key, the page itself), the wheel did nothing there any more.

## [4.0.0] — 2026-12-07 — tide everywhere

tide runs on windows, macos and any linux now, and it's the same tide on all of them.

### Added
- **tide for windows.** an installer that doesn't need admin and keeps tide up to date after that, or a .zip you unpack and run. media keys, the system's media overlay and the visualizer are in it.
- **tide for macos.** one .dmg for apple silicon and one for intel, for macos 15 and newer. apple hasn't notarized it, so macos stops it the first time; the [readme](README.md#macos) says how to open it. macos doesn't let an app hear what's playing, so the visualizers follow the song's beat map there. media keys are off on intel for now.
- **tide for every linux.** a .deb, an .rpm, an appimage and a tarball, next to the AUR package.
- **a sign-in window.** sign in opens google's own page in a small window, the same way on every system. tide gets a session of its own from it and renews that itself, instead of sharing your browser's. importing from a browser and pasting headers are still there, under the button.
- **an account button** at the foot of the rail: your picture and name with sign out behind them, or sign in.
- **word-synced lyrics without a plugin.** better lyrics has word timing for most well-known songs, and tide asks it along with lrclib and netease. the switches are in settings → playback → lyrics.
- **background vocals.** words in brackets sit smaller and quieter under their line, in the lyrics tab, karaoke and fullscreen.
- **five visualizers for fullscreen:** wake, pillars, ink, rush and bloom, behind the cover and lyrics and in the cover's colours. press v to go through them, or pick one in settings. off until you do.
- **new for you,** the first shelf on home: 24 songs you've never played, from the mixes youtube made for you and radios of songs you've had on repeat. refresh draws new ones.
- **pick where music plays.** the speaker beside the volume bar lists your output devices, and a pick switches without stopping the song. it's in settings → playback too. if the device goes away, music plays on the default until it's back.
- **a thick seek bar** with a handle you can drag, the default in the adaptive and captience themes. the older bars can be dragged now too. they only took clicks.
- pausing fades the music out and playing fades it back in, over a quarter of a second. there's a switch if you'd rather it cut.
- a theme can bring a whole look: corners, backdrop, motion, icons, fonts and the player bar, as well as colours. **captience** is the first that does, and it's the setup i use.
- the store can carry themes as well as plugins. there are none in it yet.
- for plugin authors: a plugin can bring its own player (`ctx.playback.add_backend`), and a source can ask for something before it's switched on (`MusicSource.before_enable`).
- for plugin authors: a plugin can add to, remove from, reorder and clear the queue and switch its radio (`ctx.queue`), run the sound page (`ctx.fx`) and the sleep timer (`ctx.sleep`), read home and artist pages, playlists and dislike songs (`ctx.music`), and show the live lyrics in a window of its own (`ctx.lyrics.view`).

### Changed
- **home, reworked.** the top follows the player: pick up where you left off, or what's up next, beside your week with its chart, top songs and new artists. shelves you mostly haven't heard come before listen again, a song shows up once on the page, and song shelves have play all. brutalist has its own version in plain columns.
- rows on home page with arrows instead of a scrollbar.
- **the mouse wheel glides** instead of jumping, on every scrolling page. touchpads and brutalist themes scroll as they did.
- **settings is a page in the window.** changes wait in a bar with save and revert, and going to another page saves them.
- **the lyrics list in modern themes:** big lines, the sung one sharp and filling in word by word, the others softer the further away they are. the mini player's lyrics use it too, and its one-line lyric lights up by the word.
- the three dots in a break grow one after another, and the last settles as the singing starts.
- **discord presence is part of tide,** with no application of your own to make. it's in settings → integrations, off until you turn it on. if you had the plugin, its settings come along.
- **spotify and subsonic moved to the extra sources plugin.** if you had either set up, tide asks once to install it, and your server and sign-in are kept.
- precise lyric timing left the store. the lyrics bring word timing themselves now.
- **the beat pulse, again.** a small trained network finds the kicks. it shows 94% of them, from 88%, with about one wrong pulse a minute, from four. stretches with no drums get soft pulses on the beat if the song has one. songs are analyzed again once.
- very fast songs don't strobe anymore. the hardest kicks pulse and the ones between run together under them, and on a long run the halo heats up toward white.
- halo turns into rim light while the window is maximized or fullscreen, where there's no outside to glow in. rim light stays on the edges on a heavy beat.
- themes that show text as written give tide's own words capitals ("New for you"). titles and names are left alone, and lowercase themes look the same.
- the choices in settings have their descriptions under them, in the list. a lot of tooltips and labels are shorter and plainer.
- the mini player's play button is bigger, and its time shows the song's length.

### Fixed
- **home stayed empty with "'NoneType' object has no attribute 'get'"** when youtube sent a kind of card tide can't read. it skips that card now.
- **changing songs froze the window** for about a third of a second while the new cover's colours went on.
- **halo with the pulse on used half a cpu core.** it's around 15% now.
- **skipping often meant a few seconds of waiting.** tide gets the next song ready three seconds into the one that's playing, and notices when the queue changes after that.
- **your subsonic sign-in was inside its cover addresses,** and those went to plugins, the desktop's media controls and tide's own history file. covers go by a name with no sign-in in it now, and old ones are cleaned up as they're read. beat analysis no longer puts a subsonic stream address where other users of the computer can see it.
- another user on the same computer could take over the socket that a second launch of tide uses to reach the first. it sits in a folder only you can open now.
- save queue as playlist did nothing.
- switching between brutalist and modern during a song left the button saying play until you paused.
- the cover in the player bar looked jagged in modern themes.
- opening an artist from an album could crash tide.
- switching to halo or rounded corners while tide was running left a dark edge with old frames in it until a restart.
- the store page could lock up in a loop at some window sizes.
- the wheel stopped on every dropdown and number box it passed on the settings page and a plugin's page, and changed what was set there.
- fullscreen and the mini player kept their controls on screen after you'd used the right-click menu.
- a busy moment at a song change could make the cover transition jump to the end.
- the waveform over the text seek bar ran past its end with some fonts, and went missing until the next song after a layout change.
- the desktop's media controls linked every song to youtube, including ones from other sources.

## [3.2.1] — 2026-11-17 — the selection follows the cover

### Added
- plugins can see the lyric breaks: `ctx.lyrics.break_changed` and `ctx.lyrics.break_at(seconds)`, the same intros, instrumentals and long waits the lyrics tab puts its dots on.

### Fixed
- **a selected song stayed in the theme's own colour** while the accent followed the cover, so an orange cover still got a cyan row on blackwater. the selection follows the cover now on every theme that colours it with the accent, with text that stays readable on it.
- the mini player's seek bar (and pages opened after the song started, like an album or your liked songs) showed the theme's colours until the next song instead of the cover's.
- the mini player's lyric line shows the three dots during an instrumental break, like the lyrics tab, instead of hanging on the last line.
- when tide is using your own copy of a plugin and the store has a newer one, the store says so and where the folder is, instead of only offering turn on and reload.
- **"the download was damaged" when it wasn't.** if the store changed since tide last read it (for up to an hour tide reuses what it read), installs failed their check. tide now reads the store again and tries once more.

## [3.2.0] — 2026-11-04 — the lyrics tab

### Added
- **click a lyric line to play from there.** hover a line to see when it starts. dragging still selects text.
- **right-click a lyric line:** play from here, copy the line, copy all the lyrics, fix the timing for this song, or take this song's lyrics from somewhere else (youtube music, lrclib or netease). both picks are remembered per song. in the mini, fullscreen and the visualizer tile their own menu items follow underneath.
- the timing fix moves this song's lyrics in quarter seconds, on top of the lyrics offset setting, and discord's lyric line follows it too.
- **lyric cards.** right-click a line and make a card: up to four lines in the cover's colours, with the cover, title, artist and a small tide mark. square or tall (for stories and short video), copy it or save it as a png.
- **romanized lyrics.** for songs in japanese and other scripts, right-click the lyrics and turn on show romanized to get netease's romanized line under each line. the switch only shows up on songs that have them, and it stays on. it needs the netease switch in settings → playback → lyrics.
- **the lyrics tab has layouts:** the list, beside the cover (the art, title and artist to the left of the lines) or center. a theme picks one with `lyrics = "list" | "beside" | "center"` in its `[slots]`, and settings → appearance → typography → lyrics layout can override it. every theme that ships with tide picks the list. beside the cover needs a wide window and shows the list in a narrow one.
- lyrics keys on the lyrics tab: k for karaoke mode, comma and period to show this song's lyrics earlier or later, ctrl+c to copy the line. comma, period and ctrl+c work in fullscreen too. all of them can be rebound, along with a reset for the timing that has no key by default.

### Changed
- **the lyrics tab, redone for modern themes.** the line being sung is the brightest thing on the page. the lines still to come sit a step under it and the ones already sung fade back. the shades come from each theme's own colours, so every theme gets them.
- the sung line grows into place as the list scrolls, instead of jumping a size and bumping every line under it.
- lines fade out at the top and bottom of the list, and the scrollbar only shows while you scroll or point at it.
- no lyrics and loading are one quiet line in the middle of the tab, with a try again button when the lyrics didn't come. loading only shows when it takes a moment.
- the lyrics tab has no heading in modern themes. the player bar already says what's playing.
- scroll the lyrics yourself and they stay put instead of jumping back on the next line. a back to the song button brings you back, and they pick the song up again on their own after a few seconds.
- intros and instrumental breaks show three dots where the next line will be, filling up as it gets close. click them to skip to that line.
- the ♪ lines some lyrics use for an instrumental are drawn as the same three dots.
- when the lyrics say where a line's singing ends (youtube music's do), the line fades back once it's over instead of staying lit through the break.
- all of this works in the mini, fullscreen and the visualizer's lyrics tile too, except the layouts and keys, which are the lyrics tab's. brutalist themes keep their lyrics look and get the rest in their own style.
- the next song's lyrics are fetched while the current one finishes, so they're up as soon as it starts.
- discord's lyric line uses the lyrics source you picked for a song.
- **the beat pulse finds the kicks first.** it used to pulse on an even beat grid and let a kick off the grid through only past a stack of rules, so syncopated kicks were dropped and bass notes sitting on the grid pulsed. now every kick is found and the grid only helps decide. checked against drum stems separated from 19 everyday songs, on songs the model never trained on: kicks shown went from 74% to 83%, pulses with no drum under them from 13 a minute to under 5.
- a small trained model decides what's a kick. it's a couple hundred numbers in the source, no new dependency. it learned from 32 songs, 13 of them metal, breakcore and drum and bass. `tools/pulse_bench` scores the pulse against drum truth and retrains it, and now also says how often the pulse flashes more than three times a second and how many beats it visibly lands.
- fast double kicks get a pulse for every pair. a run that kept getting louder used to slide into one or two pulses in odd places.
- with no drums nearby (a vocal, a drumless verse) only a kick the model is sure of pulses. a bass note that rings on far longer than the song's kicks doesn't pulse at all.
- fast songs with a kick on every beat now pulse on every kick. they used to skip every other one.
- songs get re-analyzed once with the new beat maps. analysis takes about three times as long, a couple of seconds for a six minute song.

### Fixed
- youtube music's lyrics are kept on disk like lrclib's, and the lyrics tab and discord's lyric line share one fetch. tide used to ask youtube for a song's lyrics on every play, twice with discord on.

## [3.1.0] — 2026-10-31 — the fx page

### Added
- **sounds.** one tap at the top of the fx page sets the whole rack: flat, bass, warm, bright, vocal, slowed + reverb, 8d, lofi tape or concert. slowed + reverb slows the song down too. save what you've built and it joins the row under your own name. your three eq slots are saved sounds now, with the names you gave them.
- **hold to compare.** hold it to hear the song with fx off. let go and the rack is back.
- **8d** (the song circles your head) and **sub bass** as new effects.
- songs can be removed from liked music, from the playlists tab.

### Changed
- **the fx page, reworked.** the eq is one curve you drag, with the bass and treble shelves as its two ends, and every effect is a tile with one amount.
- **every effect plays at the song's own level.** the old preamp cancelled the whole eq boost, so a bass or treble boost played 3 to 5 dB quieter than fx off, and the compressor and exciter went the other way and clipped. every sound now lands within 0.6 dB of fx off and every effect within 0.25.
- the exciter is ffmpeg's aexciter. the old one (crystalizer) got harsh.
- **first start** is a youtube music sign-in, then the extras if you want them: extra sources, local files and your own server. it used to list eight sources, two of them shelved.
- home loads when tide starts instead of waiting for refresh, and quick picks comes first. while recommendations load a spinner says so, or says why they didn't. more greetings too.
- the playlists tab shows covers.
- the sources tab only shows when there's a source to pick between (with the extra sources or local files plugin).
- official plugins in the store get a check in the album's colour instead of "· official".

### Fixed
- **refresh token signed your browser out of youtube.** tide and your browser share one google session, and tide renewed it on its own schedule. google keeps one copy of a session alive, so the browser's was dropped. now the browser does the renewing and tide reads the new cookies back from it, so both stay signed in.
- the like button shows whether the playing song is liked. it never looked.

## [3.0.0] — 2026-10-22 — plugins

tide 3 ships with less. get the rest from the plugin store.

### Added
- **the plugin store.** the plugins button in the rail, above settings. pick a plugin, read what it does, what it needs and what it can touch, and click install: it's running, no restart. uninstall stops it and gives you a few seconds to undo. installed plugins with a newer version get an update button and a dot on the rail. the store's list is signed, and every download is checked against it before anything is unpacked.
- **ten plugins to start with:** discord presence, extra sources (soundcloud, bandcamp, mixcloud), local files, more visualizer tiles, precise lyric timing, tide powertools (the theme, glyph and keymap editors), the instrumental finder, steamvr, lights (openrgb and wled) and kde desktop. a plugin's settings are on its page in the store and apply as you change them.
- **plugin of the week**, at the top of the store.
- **the halo backdrop:** a glow in the cover's colour round the outside of the window, breathing with the bass. clicks on the glow go to whatever's behind it. maximized and fullscreen windows go without.
- **local files shows covers**, from a cover.jpg in the folder or the art inside the files.
- **helium** as a browser to sign in from.
- an off switch for the update check (settings → integrations → updates).
- for plugin authors: plugins can now add a music source, a visualizer tile, a tray item, a toggle in the lyrics view, a button in settings and a word timing aligner. the guide is the [tide-plugins](https://github.com/captiencelovesarch/tide-plugins) readme. a plugin you drop in `~/.config/tide/plugins/` still works, marked not from the store.

### Changed
- **a fresh tide plays youtube music and nothing else.** everything above that isn't youtube music left the core for the store. if you used any of it, tide installs its plugin for you the first time it starts, with your settings, and says so. offline, it tries again next launch.
- karaoke mode and the word sweep come with precise lyric timing. without it, lyrics are plain synced lines.
- the settings dialog's plugins tab is one line pointing at the store.
- the visualizer's river, spectrogram, halo and tapper are the more visualizer tiles plugin. a slot showing one keeps your pick while the plugin's away.
- listenbrainz is gone. it wasn't moved to a plugin.

### Fixed
- **refresh token signed you out.** it took the first browser with any youtube cookie, and a browser that was never signed in can keep one. it now takes a browser that's really signed in, the one you used last first.
- a session left on a soundcloud or local song waits for that plugin to start instead of failing to load.
- with the halo on, toasts stay inside the window, where their ✕ works.

## [2.3.0] — 2026-10-16 — the remaster

### Added
- **the visualizer, remastered.** the tab draws the song now, not just the last 23 ms of it. up to **four tiles** share it (one, two side by side or stacked, one big + two, or a 2×2 grid), and each slot shows whatever you pick: the live **spectrum**, **mirror** or **scope**, the **beat deck**, the **lyrics**, the **loudness river**, a **spectrogram**, the **art halo**, the **beat tapper**, or a classic renderer. hover a tile and hit [edit] (or right-click it) to change it or turn its knobs. the default is the spectrum over the deck.
- **the beat deck:** the track's beat map scrolling under a playhead, with the swell as a landscape, beats sliding in from the right, bar numbers on the downbeats, bpm and a 1·2·3·4 counter. you see the drop coming. the strip under it is the whole song; click it to seek. with no map yet (spotify without a cached map, radio, the first seconds of an analysis) it falls back to a live trace of the bass.
- **music you can watch.** the **loudness river** is the whole song's loudness (from the beat map) as a mirrored silhouette flowing past a playhead: the quiet bit before the drop, and the drop, show up before they arrive (the next 16 s, the next 48 s, or the whole song). the **spectrogram** is the last 6, 12 or 24 seconds of the spectrum as a heat map, bass at the bottom, with the beats running down it. the **art halo** puts the cover in the middle with the spectrum radiating round it; the cover breathes with the song and punches on the kick (spokes and punch are knobs). in the glow look all three take their colours from the cover; blocks keeps brutalist's palette.
- **the beat tapper:** click or press space on the beat. it says perfect / good / ok / miss and the ms you were off, keeps a streak, and tells you your average offset with a latency knob to match. tap on every beat, downbeats or kicks.
- **kicks hit harder.** **strobe trails**: every kick leaves a fading ghost of the bars (or the scope line) behind the live ones. **outline ripple**: every kick sends light running round the tile outlines, out from the middle of the grid, meeting on the far side. both on by default, both switchable.
- **two looks, one per personality.** blocks (brutalist): hard cells, peak caps, an inverse flash on the downbeat. glow (modern): soft bars with a reflection, palette-tinted bloom, and a ring off every kick. "auto" follows the personality. kicks come off the beat map, so they land on the drum, not a frame or two after it.
- **all of it in settings → appearance → visualizer / visualizer tiles** and in the tab's own [style] menu: layout, each tile, look, kick flash (off / soft / hard; hard flashes the whole scene on downbeats and big hits only), trails, ripple, bars, deck span, the classic renderer, title over the scene, frame rate, and every play tile's knobs. the ten old renderers (starfield, matrix rain, neon grid…) live on as the classic renderer tile.
- the visualizer keeps the track's beat map alive while it's on screen even with the backdrop pulse off. it repaints at 60 fps on screen, drops to 30 by itself when frames get expensive (a full grid of glow tiles on a big window usually does), and stops repainting when paused and settled. double-click a scene or the deck (or [fullscreen]) for lean-back; esc to come back.
- **the player bar is yours.** choose which controls show, drag them into any order (and across the gap to the right side), size each one S / M / L, pick what the two info lines say (title, artist, album, plays, likes, year, source, status, in your order), where "next:" goes, the art size, how time reads (0:42 / 3:10, 0:42 or −2:28) and how roomy the bar is. same look as before; a bar you haven't touched is exactly the old one. each personality keeps its own.
- **long-press any empty spot on the bar** (or right-click it) and the customizer opens right there, over the bar. every change lands on the real bar as you make it. the same editor lives in settings → appearance → player bar, next to the slot styles.
- **the speed bubble.** click the speed pill and it grows a speech bubble: the speed big, a slider with detent dots and − / + at the ends, "reset" in the corner, and the pill itself as the bubble's stem. modern rounds it and grows it out of the pill; brutalist squares it off with brackets. the fullscreen player's pill does it too.
- **the waveform seek bar.** while a song loads, its loudness rises as bars standing on top of the progress bar for the part read so far, with a line at the frontier moving right as the stream comes in. once it's loaded and playing, the whole song shows for three seconds, then fades back to the plain bar. hover or drag on the bar and it comes back, with a line and the time where you're pointing. the played part eases into the rest instead of switching colour at the playhead, on the waveform and on the progress fill alike. it uses the beat map tide already reads ahead, so it costs no second decode. bar customizer → layout → waveform: loading + seeking, seeking only, or never (each personality keeps its own).
- **six icon sets for modern:** regular, thin, bold, filled, duotone and rounded, in settings → appearance → chrome → icons, each shown as a row of its own icons. they reach the bar, the rail, and the mini and fullscreen players.
- **four glyph packs for brutalist:** ascii, blocks, arrows and dots, next to the default (settings → appearance → chrome → glyphs). the glyph editor's one-key swaps still sit on top.
- **type roles.** a face, weight, size and letter spacing for titles and for numbers (time, the speed pill and bubble), and weight + spacing for the body text, under settings → appearance → typography. one-click pairings per personality (inter + jetbrains numbers, plex sans + plex mono, editorial, airy; plex mono, jetbrains everywhere, terminal, poster).
- **a live font browser:** search every font, each drawn in its own face, bundled ones first, with a sample line in the highlighted one. "browse" next to the font row, and behind every face in the type roles.
- **karaoke, word by word.** the light sweeps through each word as it's sung instead of hopping from word to word on a guess. modern sweeps with a soft edge, brutalist lights a letter at a time. it's the same wherever karaoke shows: the lyrics tab, the mini, fullscreen (k) and the visualizer's lyrics tile.
- **the live lyrics sweep too.** outside karaoke, the line being sung in the lyrics list lights up word by word, right where it sits in the list. the lyrics tab's [sweep words] checkbox (next to karaoke mode) turns it off to light the whole line at once, like before; it's in settings → playback → lyrics too.
- **real word timing where it exists.** word-synced lyrics come from lrclib (its new word format, or enhanced lrc) or from netease cloud music, which has word timing for a lot of mainstream songs, english ones included. they're lined up against the video's own line timing, so a different cut of the song doesn't drift off, and a match whose lines don't fit is dropped. the karaoke checkbox says what you're getting: synced, aligned or estimated words.
- **precise timing (optional).** tide can listen to the song itself to place words on lines no source has timed, and to pull lyrics that run early or late onto the singing. it needs python-onnxruntime-cpu and a 95 mb speech model, which settings downloads with one click. each song is timed once in the background and remembered. it's english-only and works best on clear vocals. anything it isn't sure of stays as it was.
- **settings → playback → lyrics:** karaoke highlight (sweep, or whole words), where word timing comes from, the netease switch, precise timing, and a lyrics offset (±2 s) for lyrics that run early or late.
- **recently played, on home.** the greeting's empty middle now holds two rows of covers from what you've played lately, one per album, as many as the width fits. click one to play it, hover for its name. from tide's own history, so it's there for every source.

### Changed
- the visualizer tab lost its [start]/[stop] button and the white cog. capture follows the tab being on screen, and the cog's options moved into the themed [style] menu.
- the speed control's two popovers (the bracket one and the spring one) became the one speed bubble.
- **karaoke without word timing reads the line's real length.** youtube music says when each line stops being sung, and tide was throwing that away, so a line's words stretched into the pause after it. they now fill the time the line is actually sung.
- **home uses a wide window.** top songs and the charts sit side by side instead of each filling the left two thirds, and new releases grows into the full width (still two rows; a narrow window shows fewer). on a narrow window the greeting puts your week under keep listening and the charts stack again.

### Fixed
- **the spectrum no longer goes flat for good.** one glitched audio chunk (a NaN or inf sample, which can happen around a stream switch) turned the band analysis into NaN, and the smoothing carried that into every later frame: spectrum and mirror sat flat until capture restarted, while the scope and the deck kept going. bad samples are now zeroed and a poisoned history is dropped.
- **the visualizer follows tide onto a new audio stream.** a song change can move tide to a new stream while the old one lingers, either feeding silence or stalled with no data. capture stayed on the old one. it now re-checks which stream is tide's every few seconds, and the tab has a watchdog that restarts capture or moves it over when audio stops arriving mid-song.
- **one tile can't freeze the others.** an error while drawing a tile left its painter open, so that tile failed every frame after, and an error in one tile's frame skipped the tiles after it. both are contained now (logged once).
- **the pulse lands on the kick, not on the grid.** the beat map locked every pulse to an even tempo grid, so a live drummer, a swung beat or an 808 that comes in a hair early pulsed tens of ms off the drum. each beat now moves onto its own kick and is timed by the kick's attack.
- **fewer missed kicks.** a kick a little off the grid fell between "on a beat" and "an extra hit" and was dropped. fast songs that pulse every other beat threw away kicks on the other half (most of "like him"). both pulse now. pushed and syncopated kicks a bar get through too, as long as they die away like a drum. a ringing bass note still doesn't count.
- **no stray bump before a big hit.** a weak pulse right next to a much stronger one is dropped instead of flashing as a mistimed twin.
- **no drums, no drum pulse.** where a song has no drums for a while (the guitar verses of "exit music"), the pulse was firing on bass and guitar notes. it now reads which stretches have drums and pulses softly through the ones that don't. a song with no drums anywhere is left as it was. an extra hit that never dies away (a held or swelling bass note) doesn't pulse at all.
- **fast songs with a kick on every beat show every kick.** above 150 bpm the pulse rode every other beat, so "chest pain" lost half its kicks. up to 180 bpm a run of real kicks now pulses whole. a run of bass notes on the eighths still rides every other one.
- **a busy frame can't make the pulse late.** the backdrop read the song position from the latest clock report, stamped when the ui got around to it. it now uses the report that arrived soonest, so a slow frame no longer pushes the next pulses late.
- songs get re-analyzed once with the new beat maps.
- **no flash of the next cover.** changing songs could paint the next album's art for a split second before the flip (or slide, pop, blocks, fade) began: the song change restyles the app, and the restyle redrew the cover underneath the starting transition. the strip, mini and fullscreen art all wait for their transition now.
- **the font setting finally changes the font.** picking a font in settings only swapped the font underneath the theme's own stylesheet, which kept painting every widget in the theme's face. the pick (and the size) now reach everything.
- enhanced-lrc word stamps (`<00:12.34>`) no longer show up as text in synced lyrics.
- **quick picks and listen again are back at the top of home.** top songs, the charts and new releases come from a cache and showed up before your home feed finished loading, so they took the top of the page and pushed your own shelves to the bottom. your shelves now always come right after the greeting, and the charts after them, whichever loads first.

## [2.2.0] — 2026-10-07 — stays signed in, lighter, better discord

### Added
- **discord shows the song.** the member list says "listening to <song>" instead of your app's name (settings → integrations → discord → member list shows). the title, artist and cover link to the track, and there's a "listen on youtube music" button for everyone looking at your profile. local files never get links.
- **hide from discord.** a switch in the tray menu (and in settings) clears your presence until you turn it back, and stays that way across restarts. there's also an option to never share local files.

### Changed
- **text you can't read on the backdrop changes colour.** each line of text now checks the part of the backdrop right behind it. on a patch where it would be hard to read (dim grey on a bright red cover was the bad one), it fades lighter or darker until it reads (at once with motion off), and text everywhere else keeps the theme's colours. labels, track rows, cards, the strip, the status line and the rail and strip icons all do it, in the main window, the mini and fullscreen. it's the "keep text readable over the backdrop" setting, which already only fixed text against the theme's flat background.
- **the tray icon is one colour.** it was the full colour tile, which stood out in a tray where every other icon is flat white. now it's the moon and its reflection in white on a dark panel, or dark on a light one, following your system's light or dark setting. settings → appearance → chrome → tray icon brings the app icon back.
- **tide is lighter.** it was holding a couple hundred full size covers in memory to draw 40 pixel thumbnails, and redrawing the whole backdrop every time anything on top of it changed. covers are now kept small and scaled once, the backdrop draws one frame per tick and reuses it, text over the backdrop stops re-checking its colour every frame, progress bars and lyrics only redraw when something visibly moves, and freed memory goes back to the system. the gradient backdrops also idle at a calmer frame rate while nothing is playing.
- **radio plays more of what you like.** youtube's radio has tuners (all, familiar, discover and a few more), and tide only ever asked for all, which leans hard on songs you've never heard. radio now alternates familiar and all. settings → playback → radio → radio mix has balanced (the new default), familiar, discover, and all (the old radio).

### Fixed
- **the youtube music session stays signed in.** google swaps part of the session for a new one every ten minutes or so and drops the old part soon after. tide never kept the new parts, so its copy went stale within about an hour and tide had to read your browser again. now it keeps every cookie youtube sends back, in one place for browsing and playback, and refreshes the session on google's schedule while it's open (a call to accounts.youtube.com, the same one your browser makes). importing from your browser is only needed to sign in, or if google really signs you out.
- **discord lyrics stop skipping lines.** discord only takes a presence update every few seconds, so a line sung between two updates never showed. now each update carries the line about to be sung plus any that would come and go before the next update ("line one / line two"), sent a little ahead so it lands on time, and track changes and pauses still get through right away.

## [2.1.2] — 2026-09-28 — new icon, better radio

### Added
- **volume and speed in fullscreen.** the bottom bar has the speed button and the volume control now, next to the time. both stay in step with the main window, and the `[` `]` `\` speed keys work there too.
- **album art transitions.** the cover used to swap in one frame. now it flips over like a card (in modern it swings a few degrees past and settles), or slides, pops, breaks into blocks and rebuilds, or fades. settings → appearance → motion & sound → art transition. motion off makes it instant. the strip, the mini and fullscreen all use it.
- **four new backdrops.** ripples (every kick drops a ring on the water), stage lights (beams sweep through haze), contours (topo lines that shift with the bass) and vinyl (a record's grooves catching a swinging light, with the album cover as its label, turning). contours and vinyl draw their lines at full window resolution.
- **lyrics size**, in settings → appearance → typography. small is the old size.
- **the backdrop moves at the song's speed.** slow a song down and every backdrop drifts slower, speed it up and it hurries: the scenes, the liquid cover, the ripples, the spinning vinyl label. a source that can't change speed keeps it at normal.
- **the home greeting shows your week.** next to keep listening: a bar for each of the last 7 days, your streak, artists new to you this week, and the three songs you've had on repeat (click one to play it). all from tide's own history, so it's there for every source.
- **a new icon.** a crescent moon over the sea, its reflection laid on the water as bars. the window and tray icon take the active theme's colours, and brutalist themes get a flat, framed cut of it. settings → appearance → chrome → app icon keeps the classic one instead. the launcher shows the classic.

### Changed
- **lyrics are bigger and follow the ui scale.** they were a fixed 10pt, so at "huge" they came out smaller than the checkbox above them. the default is now 1.6 times your body text. fullscreen scales that up again and the mini keeps its old size.
- **radio stays on the song you picked.** every refill used to start a new radio from whatever was playing, which after the first batch was always a track the radio chose, so a long session drifted away from the pick one hop at a time. refills now read further down the same radio and only move on when it runs out.
- **radio leaves out fan uploads and podcast episodes** unless the song you started from is one. slowed and sped-up re-uploads kept turning up in the radio of the original.
- **radio leaves out repeats:** the same song under another id (the music video and the audio track), anything in your last 150 plays, and anything you disliked this session.
- **play reporting waits for a listen.** with "report plays" on, tide told youtube you played a track the moment audio started, so every skip went into your youtube history, and that history is what your recommendations learn from. a play counts after 30 seconds now, or half of a short song.
- **dislike skips the song**, like youtube music does, and a queued copy of it goes too.

### Removed
- **the deep water, caustics, aurora and smoke backdrops.** a saved pick of one of them becomes its closest replacement: deep water and caustics become ripples, aurora and smoke become stage lights.

### Fixed
- **the mini player's pin shows when it's on.** in modern it drew the same icon either way. it's filled and in the accent now.
- **with shuffle on, radio refilled every dozen tracks or so**, whenever a random pick landed near the bottom of the queue. it refills when few unplayed tracks are left now.
- **a radio refill could land in the wrong queue.** picking a new song while the last one's radio was still loading added the old radio to the new queue. those answers are dropped now.
- **circle and polaroid art turned square** after every song change, until the next theme change redrew it.
- **changing the album art style left the player bar on "no art"** (the strip builder, or a theme with another art style) until the next song. the cover carries over now.
- **launch no longer stalls on youtube.** building the yt music client downloaded the whole music.youtube.com page to read one id, on the ui thread, before the window could respond. about a second on a good connection, longer on a bad one. the id is cached now (30 days, reset when you sign in again).
- **songs stop waiting in line to resolve.** every signed-in stream lookup took a lock on the cookie file for its entire run, so the prefetches for the next few tracks queued up behind each other and a click could sit at 95% for 15 seconds or more. each lookup now works on its own copy of the cookies and only the copy and the swap back are locked. if the signed-in lookup fails, the fallback clients run at the same time instead of one after another.
- **song changes hitch less.** the frameless window's edge-resize check ran for every event of every widget in the app, including the whole repolish that happens when the album art changes the accent. it now watches only the window's own mouse presses. the restyle on each song change drops from about 270 ms to about 165 ms.
- **the fx rack doesn't clip anymore.** it never touched bitrate. the crunch was clipping: eq boosts, the compressor's makeup gain and the reverb all pushed peaks past full scale (the "slowed" reverb at full wet clipped 9% of samples), and the exciter and stereo width filters hard-clipped internally. the rack now starts with a preamp that cancels the eq and shelf boost, runs those two filters without their clip stage, mixes the reverb at constant loudness, and ends with a limiter just under full scale. eq boosts play a few dB quieter than before because of the preamp. turn the volume up to taste.

### Notes
- The suite is at 1699 tests, all runnable offscreen.

## [2.1.1] — 2026-09-11 — flatpak

### Added
- **flatpak.** a flathub manifest and appstream metadata under `flatpak/`: the kde 6.11 runtime, the pyside base app, and a libmpv built in. the sandbox sees `~/Music` and the audio sockets and not your browser, so the sign-in window says so and the readme has the override commands for the one-click import.

### Changed
- **inside a flatpak** the single-instance socket lives in the app's runtime dir (the place flatpak sets aside for sockets shared between instances), mpris announces itself under the app id (the sandbox owns no other name), the desktop file name follows the app id so wayland finds the icon, and the github release toast is off since flathub delivers updates.

### Notes
- The suite is at 1611 tests, all runnable offscreen.

## [2.1.0] — 2026-09-08 — the modern face

modern has a face of its own now. Every bracket in that personality is gone: icons where an action has one, pills where the label is the content. The chrome got material to sit on, grids that fill the window, a player bar that floats, headings at a real size and a home hero worth the name. brutalist is untouched, byte for byte in its stylesheet. Underneath, the bass pulse reads each song ahead of time instead of listening to the speakers, and cookie import rides yt-dlp.

### Added
- **The rail folds.** `Ctrl+B` or the chevron at the foot of the rail collapses it to icons, easing shut and open on the motion profile; hover a row for its name. It needs a nav icon set on, since a rail with nothing on it is not a collapsed rail. Remembered across launches.
- **Text transitions.** How the title changes when the track does, in settings → appearance → motion & sound: `scramble` (the 1.x decode, unchanged), `sweep` (a glowing edge wipes the new title in over the old), `rise` (each letter lifts into place a beat after the last), or `off`. Motion off makes any of them instant. The player bar, the mini player and fullscreen all follow it.
- **"headline" label and "icons" transport.** A now-playing label with the title on top at the title size and the artist under it (album, plays and status trail after it), and a transport of SVG icons with play in a filled circle. Both are the modern themes' defaults now. A player bar set up before this keeps its old picks; the strip builder has the new ones.

### Changed
- **The bass pulse reads the song, not the speakers.** Every track tide plays through mpv (YouTube Music, SoundCloud, Bandcamp, Mixcloud, local files) is now decoded a second time in the background, well ahead of the playhead, and analyzed whole: one tempo, a beat grid locked to it, per-beat strength scored against the loudest kick in that song, and a slow swell curve for how loud each stretch is. The backdrop is then scheduled from the player clock, so the same beat gets the same pulse on every listen, the attack peaks on the beat instead of a frame after it, and a quiet verse breathes low while the drop lifts the whole room. Maps are cached for 90 days and start computing when the next track's stream resolves. Live detection stays underneath: it covers the first seconds of a never-heard track and everything Spotify plays. For tuning against your own files: `python tools/pulse_lab.py ~/Music --out /tmp/lab` draws what the analyzer heard; `TIDE_BEAT_LEAD_MS` shifts the pulse earlier or later to match a display.
- **Cookie import goes through yt-dlp now.** tide used to carry its own copy of the chromium cookie decryption and the kwallet / gnome-keyring lookup, so a browser update could have broken sign-in until someone noticed. yt-dlp's cookie loader does the reading instead, and it is kept current upstream. what changes for you: firefox works (including flatpak and snap installs), so do opera and whale, every browser profile is checked instead of only `Default`, and if your desktop's keyring guess comes back empty tide tries the other keyrings before giving up. the wizard and the refresh button look the same and write the same `browser.json`. and when tide still can't read your browser (one it doesn't know, a locked keyring, cookies that rotate too fast), the sign-in window has a "paste headers instead" button: sign in, copy the request headers of any music.youtube.com call from devtools, paste, done.
- **modern lost its brackets.** Every `[button]` in the modern personality renders bare: SVG icons where an action has one (transport, refresh, fullscreen, sleep, fx, back), text pills where the label is the content (genre chips, tabs, library actions). A glyph you retyped in the glyph editor still wins over its icon. brutalist keeps its brackets to the byte.
- **Material for every theme.** Three translucent surface tiers and a hairline are derived from each theme's background, so inputs, pills, cards and the player bar have something to sit on, in blackwater as much as in nord, and in a third-party theme too. A theme can declare its own.
- **The player bar floats** in modern: inset from the window edges, corners at twice your corner radius, a hairline all round. brutalist keeps it flush.
- **The rail marks the current view**, in both personalities. modern's rail is wider and its rows fill it.
- **Grids read the window.** Listen-again, quick picks, the mosaic, top songs, the mood chips and the library grids fit as many columns as the window allows and grow the tiles to fill the row; wrapped rows come out even. Thumbnails round to your corner style. Hovering a card in modern lifts the art, fades in a surface and shows a play badge on anything that plays.
- **Headings and the hero.** modern section headings are plain labels at a title size; brutalist keeps the dash rule. The home greeting is display-sized on its own card with bigger art, and "next" sits under the song on the player bar instead of above it.
- **A colourless cover gets a colourless backdrop.** A black-and-white sleeve used to sit behind a glow in the theme's accent (blue, on blackwater). The backdrop now paints greys at the cover's brightness. The accent on buttons and the progress bar still falls back to the theme.
- **Page switches move.** On the springy profile the new page rises into place under the fading old one.
- **Dialogs follow the ui scale.** Settings, the editors and the popovers size themselves through the scale, and the settings dialog refits when you change it from inside.
- **The strip builder's controls picker shows four different rows again:** icons, large, compact and the typed glyphs. In modern they had collapsed into one look at three sizes.

### Fixed
- **The speed and fx popovers have a panel again.** Under the modern personality both drew no background at all (a stylesheet background never reaches a translucent popup window), so their controls floated bare over whatever was behind them. They paint their own now: the second surface tier, a hairline, your corner radius.
- **Dragging a spring slider no longer grabs at the step grid.** The fx rack echoed every change back into all three sliders mid-drag, and each echo snapped the handle from under the finger to the quantized value. During a drag the finger owns the handle; the value still updates, and the release settles as before.

### Notes
- The suite is at 1611 tests, all runnable offscreen.

## [2.0.0] — 2026-08-31 — two tides

tide is two players now. **brutalist** is the player it has always been — "a music player. nothing else." **modern** turns everything on: adaptive color that follows the album, motion that springs, a backdrop that moves with the song, its own sounds. Same library, same songs, same queue — the personality decides how it all looks, moves and sounds, and each side keeps its own settings. Supersedes the never-released 1.6.0, "the sound and the light": its fullscreen mode, liquid backdrop, real reverb and effects drawer ship inside this release, folded into the sections below.

### Added
- **Two personalities, switchable any time.** A personality bundles theme, layout, motion, corner style, nav icons, text case, backdrops, pulse, thumbnails, ui sounds and glyphs. Flip from the settings dialog's new personality section or the chooser; a flip stashes the outgoing side's values and restores the incoming side's, so every tweak is per-personality and survives the round trip. The keymap stays global: the same shortcuts on both sides.
- **"choose your tide."** Two live panes, each drawn from its own personality's real theme tokens, each animating on its own motion profile. Fresh installs answer it inside the setup wizard; installs updating into 2.0 are asked once, before the window opens. Dismissing it changes nothing — a pre-2.0 config is filed under the personality its theme belongs to, so the first 2.0 frame is identical to the last 1.x one — and the question is never asked twice. Re-picking later (settings → "choose your tide →") never resets remembered tweaks.
- **Theme editor.** The active theme's colors, typography and radius, edited live against the running app. `[save as my theme]` writes a real theme directory under `~/.config/tide/themes/` (a brutalist base stays brutalist) and lands you on it; it shows up in the picker like any other theme.
- **Strip builder.** Pick a widget variant per now-playing slot on a live miniature built from the real widget factories. Applies as a minimal diff over the layout, per personality; cancel is zero-trace.
- **Keymap editor.** Every shortcut rebindable, a capture box per action, live conflict highlighting — and [save] refuses a conflicted map, because two QShortcuts on one key make Qt fire neither. Stores only deviations from the defaults; applies without a restart.
- **Glyph editor.** The transport glyphs (play, pause, shuffle, …) retypeable per personality, previewed live in the running window; cancel puts back exactly what it found.
- **SpringSlider.** modern's continuous controls — volume, the speed popover, the fx rack — ride a new slider: the handle tracks the pointer unquantized, sticks to magnetic detents (0 / 50 / 100 on volume, the presets on speed), and springs to the committed value on release. Motion off snaps; brutalist keeps its flat sliders.
- **Motion profiles.** Durations and easings are data keyed by profile: **mechanical** (brutalist — byte-for-byte the pre-2.0 constants) and **springy** (modern — overshoot and settle). The profile follows the personality, not the intensity: brutalist at full motion gets more animation, all of it mechanical.
- **Pulse choreography.** The bass pulse learns each song. The first listen is live detection, exactly as before — and a recorder keeps the hits it detects. On replay the stored hits are scheduled against the player clock, so swells land on the beat instead of a detection frame behind it, following seeks and speed changes; a map that stops matching the audio (a different edit, a remaster) is dropped mid-song in favor of live detection. A partial listen learns the stretch that played (checkpointed every 30s) and fills in the rest next time.
- **Single instance.** One tide per config dir: a second launch pokes the running one over a local socket and exits, and the running window raises. A stale socket left by a crash doesn't wedge it — the guard probe-connects first, and no answer means remove and retry.
- **modern sound pack.** Soft sine droplets for nav / modal / toggle instead of the default clicks, selected by the modern personality (ui sounds stay opt-in; missing keys fall back per key to the default pack).
- **IBM Plex Sans ships in the package** (regular / medium / semibold / bold), joining Plex Mono, JetBrains Mono and Inter — the bundled themes no longer reach for system fonts, and the `ttf-ibm-plex` dependency is gone from the PKGBUILD.
- **Fullscreen mode.** `F11` anywhere (or the `[⤢]` button on the strip): album art at half the screen with the title and artist under it, and level with it a side pane for the synced lyrics or the queue (`l` / `q`; double-click a queue row to jump to it). Close the pane and the art slides to the center of the screen and grows a little; open one and it glides back. Your backdrop sits behind everything (follows the main backdrop setting; right-click to force a style just for fullscreen). It opens on the monitor tide is on and sizes itself to that monitor. The transport, progress bar and cursor fade out after a few idle seconds and come back the moment the mouse moves. Lyrics scale up to be readable from across the room and glide as lines advance; karaoke mode is in the right-click menu (`k`). The pane choice is remembered. The screen stays awake while music plays (org.freedesktop.ScreenSaver, so KDE and GNOME both honor it). Esc exits, `Ctrl+M` hops to the mini player. The visualizer view keeps F11 for its own fullscreen.
- **Liquid cover backdrop.** The album art itself as the backdrop: stretched to the window, blurred until only its main colors survive, then set moving — the colors slide around each other like paint and the whole pour swells, zooms and brightens on bass. Crossfades between songs like the rest of the engine.
- **Three more backdrop styles**, all built on the new field renderer: **aurora** (slow curtains of light), **smoke** (drifts, glows from within on bass), **caustics** (an underwater light web that tightens and brightens on hits). Eleven styles total, all in the main picker, the mini player's right-click menu, and settings → mini player.
- **An effects drawer in the fx rack**: chorus, flanger, phaser, tremolo (with a speed knob), exciter, headphone crossfeed, and a lofi mode (band-limited, crushed, with a little tape wow). Each one is a toggle with sane defaults; the quick popover gets the most-used ones.
- **Manual session refresh.** When search comes up anonymous because the yt session lapsed, you no longer wait for the auto-refresh to notice: a "refresh session" button in settings → integrations (with the session state and expiry shown next to it), or `Ctrl+Shift+R` anywhere. Both re-import cookies from your signed-in browser and tell you how it went, loudly, either way.

### Changed
- **The settings dialog is data now.** Every option is a descriptor — Settings field, tab and section, widget kind, per-personality flag, live applier — and the dialog builds itself from the registry (per-personality rows wear a `·per personality·` marker). A meta-test enforces coverage: a new Settings field must land in the registry, or on the internal list with a written reason, or the suite fails.
- **Speed honesty.** The speed button greys itself when the active backend can't do variable speed (librespot renders Spotify's audio server-side), and greyed refuses every path — keyboard and MPRIS Rate included — instead of accepting input that does nothing.
- **One base stylesheet.** Sixteen nearly identical `theme.qss` files collapsed into `themes/_base.qss` plus per-theme `[tokens]`; `[if brutalist]` / `[if modern]` markers keep the two aesthetics' structural rules apart in the one file. Third-party themes are untouched, and can opt in (`uses_base = true`) to ship palette-only themes.
- **Synced lyrics move now.** The line list glides so the active line parks a third from the top, and the new line fades into the accent instead of blinking there. Applies wherever the panel appears: the lyrics tab, the mini player and fullscreen. Motion "off" keeps the old jump.
- **Reverb is real now.** The old reverb was echo taps (aecho) — a delay pretending, and it sounded like the song with different levels of delay because that is exactly what it was. This release renders proper impulse responses (per-room decay, pre-delay, early reflections, high-frequency damping) and convolves the signal with them through the same mpv filter chain. Presets: room, hall, plate (new), cathedral, slowed. The wet knob still works; old saved settings map straight onto the new engine.
- **The backdrop styles are scenes now.** The v1.4 styles were stacked gradient shapes — circles and lines connected together, and it showed. Bass arch, sunset horizon, deep water, rim light and lightning were rebuilt on a procedural noise field: haze that churns, water that shimmers, a cloud deck that is actually turbulent, bolts with fractal branches and tapered glow. Living fields and diagonal band, the originals, stay as they were. Same slugs, so your saved pick carries over.
- **The bass pulse calibrates itself to each song now.** The detector still only fires on real onsets — narrow kick band, sharp rise, bass owning the moment — but every judgment is made against the song's own last couple of seconds instead of fixed thresholds tuned on one kind of mix. Kicks over a loud sustained sub bed, kicks buried inside a wall-of-sound mix (caught by the bass *share* surging rather than its absolute level), and quiet listening volumes all pulse now; pads, loud vocals, broadband noise and steady sub-bass still don't, and stream hiccups still can't fabricate a phantom hit. Songs that keep their rhythm out of the bass entirely no longer stay dark: once the bass has been quiet a while, clearly percussive hits carry the pulse at reduced strength — beat, not kick. Analysis frames overlap 50%, so a kick landing exactly on a frame boundary stops being windowed into a whisper. For chasing a song that misbehaves: launch with `TIDE_PULSE_TRACE=/path/to/trace.csv` and every detector signal and gate is logged per frame while music plays.
- **The backdrop pulse and visualizer listen to tide now, not your whole desktop.** Capture used to tap the default output's monitor — the system mix — so Discord pings, browser video and game audio all pulsed the room. Auto mode now finds tide's own playback stream and records exactly that (`parec --monitor-stream`), following the stream across track changes and backend switches (librespot registers its process too), with the old whole-system tap kept only as a brief fallback until tide's stream exists. Picking a specific monitor source in settings still overrides everything, so a deliberate system-wide visualizer remains one click away.
- **The adaptive palette knows when a cover has no color.** A black-and-white sleeve used to come back wearing whatever whisper of chroma survived JPEG compression (the reported case: a b/w album, a blue backdrop). Extraction now reads true mean colors instead of quantization-skewed bucket centers, and a cover has to be confidently colored to override the theme — grayscale and faintly-toned scans fall back to the theme baseline, while muted sleeves, dark washes with real hue, and small vivid logos on grey covers all keep their color.

### Fixed
- **The black corner bite with rounded corners.** With the tide titlebar and rounded corners on, each corner showed a dark notch: the backdrop clipped a rounded path, but the window behind it was an opaque rectangle, so the theme's flat background filled the arc. The window now carries a real alpha channel in that configuration (transparent corners, like the mini player always had), and when the compositor can't do alpha the backdrop paints square to the edge instead of leaving the bite.
- **The mono fold was broken.** Enabling mono in the fx rack produced a filter string that current mpv/ffmpeg rejects at chain build, taking the whole filter chain down with it. Found while rebuilding the chain for the new reverb; it now goes through the lavfi bridge and is regression-tested.
- The settings session row no longer claims "expires in 0h" when less than an hour remains.

### Notes
- Choreography needs a listen: a song pulses on live detection until tide has heard it through once. Maps live in the cache with a 30-day TTL and re-learn on the next listen.
- The suite is at 1324 tests, all runnable offscreen.

## [1.5.0] — 2026-08-24 — youtube music, all of it

The YouTube Music update. Everything below is capability-gated per source, so other sources keep working and just show less.

### Added
- **Play reporting (opt-in).** tide can send YouTube Music the same play event its web player sends, so your account history and recommendations include what you play in tide. This is a privacy setting: the setup wizard asks it as a direct question with nothing pre-selected, and explains that off means Google gets nothing from tide. Existing installs stay off and get a one-time pointer to the toggle in Settings → integrations.
- **Counts on the now-playing strip.** A dim line like `84.2m plays · 1.1m likes · 2016`. The data comes from the stream resolve that already runs for playback, so it costs no extra requests. Sources that don't have it show nothing.
- **Song page.** Click the now-playing title, or right-click any track → "song info". Three tabs: **related** (similar songs, other recordings of the same track, more from the artist), **comments** (the actual YouTube comments: author, age, like counts, pinned and artist-hearted badges, threaded replies, top/newest sort; timestamps inside comments are clickable and seek the player), and **credits** (performed / written / produced by). Comments are read-only and fetched anonymously; posting is not supported and won't be, since that would mean driving write endpoints with your imported cookies.
- **Home rework.** The feed is built from blocks with different layouts instead of identical shelf rows: a greeting header with your local listening stats and a resume card, quick picks as a compact grid, listen-again as small tiles, artist shelves as circle rows, mixed shelves as a mosaic that reshuffles daily. Where the source has the data there are also ranked top songs, charts artists for your country, new releases, new music videos, chart playlists, and mood/genre chips that open playlist grids. Each block loads and fails independently, so one broken parser removes one block instead of blanking the page. Settings → appearance → "home layout: plain shelves" restores the old look.
- **Full library.** New tabs next to playlists: songs, albums, artists, and following (subscriptions). Playlist management: add to playlist from any right-click (including "new playlist…"), remove from playlist, rename, delete, and "save as playlist" on the queue. A mixed-source queue saves what the source can hold and reports the count.
- **[subscribe] on artist pages, [+ library] on album pages, [playlists] search tab** for finding other people's playlists.
- **Two-sided history.** `[tide]` is the local log as before. `[youtube]` is your account's history from every device, with per-row removal. With play reporting on the two converge.
- **Search suggestions** as you type (from the source, debounced, arrow keys + enter).
- **Dislike** on every track's right-click and on the song page. It sends a real thumbs-down, which is different from un-liking.
- **Taste profile editor** in Settings → integrations: pick the artists YT Music should base recommendations on.

### Changed
- The Explore view is gone; the home engine replaces it on the same Ctrl+1 surface with the same refresh and navigation behavior.
- Sources declare the new surfaces via capability keys (`insights`, `comments`, `credits`, `related`, `history_sync`, `explore`, `charts`, `moods`, `library_full`, `playlist_edit`, `subscribe`, `remote_history`, `playlist_search`, `suggest`, `taste`). A source without a capability doesn't show the surface.

### Fixed
- **The adaptive backdrop no longer gets stuck on the previous song's colors.** Three causes, all real: a slow palette extraction could land after you skipped to the next track and win anyway; a failed art fetch or an unusable cover (grayscale, empty palette) kept the old colors for the whole song instead of falling back to the theme; and per-key override merging let half of the old song's palette survive under the new one. Track changes are now generation-stamped so stale results get dropped, failures fall back to the theme baseline, and each track's palette replaces the previous one wholesale.
- **The backdrop crossfades between songs.** Palette changes fade over about 1.4 seconds instead of snapping. Fast skips re-anchor mid-fade, motion "off" still snaps, and the mini player gets the same behavior since it shares the backdrop widget.

## [1.4.1] — 2026-08-24 — self-refreshing yt token · mpris fixes · rim light backdrop

### Fixed
- **The YouTube Music token refreshes itself.** Expiry handling used to stop at a toast — tide noticed the dead session on its own, then waited for you to come click [refresh token], even though the fix (silently re-importing cookies from your still-signed-in browser) needs no interaction at all. Now a 401 starts that re-import by itself, and the expiry watcher renews *ahead* of the recorded cookie deadline (3 days out, checked half-hourly and shortly after launch) so most sessions never die in the first place. Success is deliberately quiet — a status-bar line, no toast. A 15-minute cooldown keeps a dead browser session from causing a refresh loop, and the toast survives only for the cases silence can't fix: no browser holds a live session, or the fresh cookies die right back.
- **MPRIS updates reach spec-strict listeners.** `PropertiesChanged` sent its empty invalidated-properties list as a bare Python `[]`, which marshals as `av` and turns the whole signal's signature into `sa{sv}av`. Clients match against the spec's `sa{sv}as` and silently drop everything after their initial snapshot — title, artist, art, and play state froze for them. The list is now a typed empty string array.
- **Seek notifications speak int64.** The hand-built `Seeked` signal marshaled small positions as int32 (`i`), and clients drop the mistyped signal. It now relays through the adaptor's declared `qlonglong` signal, so the wire type is the spec's `x`.

### Added
- **Rim light backdrop.** Seventh backdrop style: the edges hold the light and the center stays dark — four inward-fading edge gradients frame the window (overlapping at the corners, which brightens them for free), with corner blooms as the light sources. Deliberately static: nothing travels; only the bass pulse pushes the glow deeper into the room as well as brighter. In the main backdrop picker, the mini player's right-click menu, and Settings → mini player.

## [1.4.0] — 2026-08-17 — bass pulse timing · three new backdrops · tabbed settings

### Fixed
- **The bass pulse lands on the beat.** The backdrop's swell trailed the music by up to ~0.3s, and it was two delays stacked. The capture loop treated `parec`'s normal short pipe reads as "stream paused" — discarding the bytes and napping 50ms, which dropped roughly a third of the audio and processed the rest 50–70ms stale (the visualizer bars and waveform feed from the same loop, so they were quietly choppy too). And the paint side re-smoothed an envelope that already has instant attack, adding ~130ms of onset lag plus up to a frame of timer wait. Partial reads now accumulate into whole FFT chunks with nothing dropped, the display attack near-snaps (release keeps its slow settle), and a sharp onset paints immediately instead of waiting out the animation timer. Net: ~250–300ms of lag down to ~30–50ms.
- **Modern themes stop outlining the album art in white.** The art tile always framed itself with the theme's `fg` — part of the tile look on brutalist themes, a glowing white box on modern ones where fg is near-white. Modern themes now frame with their `border_col`, same as their other cards; brutalist keeps the hard fg box bit-for-bit.

### Added
- **Three new backdrop styles.** The living background grows from three to six: **sunset horizon** — a luminous band where sky meets water, a low sun that swells wide on bass, its reflection stretching down; **lightning** — a brooding cloud deck where every bass hit throws a jagged, branching bolt (fresh shape per strike, white-hot core in the album accent, impact glow, whole-scene flash), with ambient strikes every several seconds so the storm broods even without the pulse; **deep water** — light welling up from below the bottom edge, slow motes rising through it. All three land in the main backdrop picker, the mini player's right-click menu, and Settings → mini player.
- **Text case is a setting now.** Every theme bakes in its own `typography.case` (brutalist lowercase, storm UPPERCASE, synthwave l33t) with no way to disagree. Settings → appearance → "text case" overrides it app-wide — lowercase / UPPERCASE / As Written / l33t / zalgo — everywhere text routes through the casing pipeline, Discord presence included. Live-previews in the dialog; cancel puts it back.
- **The Discord presence takes direction.** It was one hardcoded shape; now Settings → integrations has: keep a "⏸ paused" presence up instead of vanishing on pause, hide the elapsed/total progress bar, pick the verb (listening / playing / watching), and rewrite both lines with `{title}` `{artists}` `{album}` `{source}` templates. A broken template falls back to the default instead of breaking the presence, and the live-lyric line still takes over while a lyric is under the playhead.
- **The setup wizard offers integrations.** Discord rich presence and ListenBrainz scrobbling join first launch as a fully skippable step — both need a credential fetched from a browser, so each gets its link button and a plain-language blurb, and a checked box with an empty field holds [next] rather than pretending it'll work.

### Changed
- **The settings dialog went tabbed.** One 30-row scroll with ASCII headings became five tabs — appearance / mini player / playback / integrations / advanced — each independently scrollable. The mini player got its own page (with a hint about the right-click menu), preserve-pitch moved to playback where it belongs, and Discord + ListenBrainz share the integrations tab.

## [1.3.3] — 2026-08-14 — player error fix · fx tab · sleep timer button

### Fixed
- **"player error" on some songs is gone.** YouTube now gates individual songs behind PO tokens. For those, the signed-in yt-dlp pass loses all its formats and the anonymous default client (android_vr) still hands back a URL — one that answers HTTP 403 to every request mpv makes. A resolved URL is now **probed before anyone trusts it** and the resolver walks a client fallback chain (cookies → anonymous → web_music → android) until something actually answers; gated songs play again (via YT Music's own web client formats).
- **A dead URL can't haunt the cache.** The failing URL used to be purged only from the in-memory prefetch layer while the disk cache — consulted *first* — replayed it for the rest of its 4-hour TTL, so retrying a broken song just failed again. Player errors now purge both layers, and disk-cache hits are probed too, so a URL that died inside its TTL is silently re-resolved instead of handed to mpv.
- **One gated song can't poison the whole session.** Any auth-pass failure tripped the 30-minute "auth broken" memo — including per-song format errors and YouTube's bot-check (whose message literally starts with "Sign in…") — after which *every* resolve went anonymous and mostly failed until a restart. The memo now trips only on genuinely jar-shaped errors (rotated cookies, 401).
- **Parallel resolves stop racing the cookie jar.** yt-dlp rewrites the shared cookie file every time an authenticated resolve closes; with prefetch running up to three workers at once, a truncating write could race a read and hand yt-dlp a half-written jar. Authenticated passes are now serialized behind a lock; anonymous passes stay parallel.
- **Failures reach the journal.** Resolve failures and player errors now print `tide: resolve-failed …` / `tide: player-error …` lines beside the existing play summary — "some songs error" is diagnosable after the fact instead of being invisible.

### Added
- **The sleep timer has a face.** It shipped in v1.1 — pause in N minutes, after the current song, or after the queue — but lived behind `Ctrl+I` with no visible surface anywhere. There's now a `[zzz]` button in the now-playing strip (classic and compact layouts) that opens the same dialog, and its label doubles as the armed indicator: `zzz 12m` counting down, `zzz song`, `zzz queue`.
- **`[fx]` joined the nav rail.** The full audio-FX panel has been a first-class view since v1.2.2 — reachable only by hotkey. It now has its own tab after `[source]`, with a mixer-sliders SVG icon plus `ƒ` / 🎛 glyphs for the classic and emoji icon sets.

### Changed
- **`Ctrl+6`–`Ctrl+9` mirror the rail again.** `Ctrl+6` was a ghost duplicate of home left over from the explore→home merge, so the digit row visibly skipped a number. The digits now match the tab order exactly: visualizer 6, source 7, fx 8, settings 9. Every stale hint (fx popover, settings blurb, library empty-state, README) got renumbered with it.

## [1.3.2] — 2026-08-09 — bug fixes

### Changed
- **The setup wizard stopped pre-checking sources.** SoundCloud and Bandcamp arrived already ticked — a checked box the user never touched isn't a choice. Everything now starts off, and picking zero sources is fine (the app binds to a fallback until you enable one in Settings).
- **The living background is offered during setup.** The feel step only pitched the adaptive accent; the album-lit gradient that breathes with the music — arguably the app's whole look — was undiscoverable until you dug through Settings → appearance. One new toggle (on by default) enables the backdrop and the bass pulse together; the style stays "living fields" and is refinable later.

### Fixed
- **The bass arch is one hill again.** As bass pushed the arch taller, the crest bloom (drawn in the album's secondary color) climbed away from the mound while the arch body between them thinned out — brightness and hue both dipped, and the hill split into two disconnected lights. A spine glow now fills the arch in a blended hue, so the light runs continuously from the orange base to the crest.
- **tide shows up when you launch it.** With the tide titlebar enabled, the window mapped and then vanished into the tray — `setWindowFlag` unmaps a shown window, and the re-show guard read `isVisible()` *after* the flip, which is always false. The frame flags now apply before the first show (so launch maps once, correctly), and live toggles from Settings sample visibility before flipping so the re-show actually fires.
- **A disabled Spotify keeps its expired tokens to itself.** The sources panel probed Spotify's profile on every launch whenever tokens existed on disk — enabled or not — and a revoked grant raised the "spotify: token expired" toast before the window even settled. The probe now skips disabled sources, and the expiry toast is gated the same way (the Sources tab still shows the honest status; re-enabling restores the right to shout).
- **The setup wizard's [next] notices you signed in.** Completing YouTube Music sign-in (or Spotify / Subsonic / local-folder setup) inside the sources step updated the state but never told the button, so [next] stayed dead until you toggled the source off and back on. Setup outcomes now re-emit the state change.
- **The pause glyph sits on the baseline with everybody else.** `⏸` (U+23F8) only exists in symbol/emoji fallback fonts whose metrics ride high, so the pause button floated above its neighbors. It's now `▮▮` from Geometric Shapes — the same block as `▶` — so whatever font draws the play triangle draws the pause bars, at the same baseline.

## [1.3.1] — 2026-08-03 — shuffle + repeat

### Added
- **Shuffle and repeat, on the control bar, where they always belonged.** `[shuffle]` draws randomly from what hasn't played this cycle (tracked by id, so queue edits can't confuse it) and `[prev]` walks back through the actual random order you heard. `[repeat]` cycles off → all → one: *all* wraps the queue (shuffled, it deals a fresh cycle instead), *one* replays the finished track — but a manual `[next]` always moves on, because a next button that refuses to go next is a prank, not a mode. Both latch in the theme's accent when on (repeat-one wears a small ¹), live in every controls variant plus the mini player, persist with the session, sync over MPRIS (`Shuffle`/`LoopStatus`, writable — KDE's media widget can drive them), and answer to Ctrl+S / Ctrl+R. The up-next line and the stream prefetcher both honor the modes, so "next:" never lies and shuffled skips stay instant.

### Changed
- **The "large" controls variant stopped dressing like a form.** Bordered 16pt boxes with an accent flood on hover are now borderless oversized glyphs that color on hover — walkman and focused finally get the "soft controls" they were promised, and six controls fit walkman's 480px window with room to breathe.
- **The nav-rail SVG icons got redrawn** on one consistent grid (uniform stroke, round caps, actual negative space). The house's roof meets its walls and it gained a door, the library is book spines (one leaning) instead of a barcode blob, the queue's play triangle is filled and aligned, the mic stands on a centered base, the settings gear has teeth attached to the ring instead of sun rays, and source is a proper swap-arrows pair. Sharper at 16px, calmer at any size.

### Fixed
- **The window buttons finally sit on one line.** The minimize dash rendered visibly lower than □ and ✕ — font glyphs never share an optical center (measured 1.5px of disagreement in IBM Plex). Modern themes now *paint* the three glyphs on a single geometric center; brutalist themes keep their `[_] [□] [✕]` text personality untouched.
- **The little black box in the bottom-right corner is gone.** It was the status bar's QSizeGrip: themes paint every bare QWidget with `background: @bg`, so the grip sat as an opaque square on the adaptive gradient. The grip is retired (edge-drag resize already covers the corner in CSD, native borders cover it otherwise) and a QSS guard keeps any future grip transparent.
- Layout mode switches now explicitly retain the audio-fx and speed buttons across the now-playing strip rebuild instead of relying on event-loop timing to rescue them from the discarded layout.

## [1.3.0] — 2026-07-30 — mini player redo · tide titlebar · five new themes

Mini mode used to be the main window with everything hidden, shrunk to 340×360 with its title bar still on. Full redo: it is now a **dedicated frameless window** (`ui/mini.py`) with the adaptive gradient painted edge to edge, and the old shrink-in-place behavior is gone.

### Added
- **Click the album art to enter it.** Single click on the now-playing art (any variant — square, circle, polaroid) opens the mini; clicking the mini's art brings the full window back. Ctrl+M still toggles both ways, Esc and `[⤢ expand]` exit, and drag-anywhere moves it (press-and-drag on the art works too).
- **The backdrop is alive.** The mini paints the same album-palette gradient as the adaptive theme — and it keeps working *even when both main adaptive toggles are off* (`AdaptiveDriver.set_mini_active` counts the mini as a palette consumer while it's on screen). With "bass pulse" on (default), the gradient breathes with the actual low-end envelope from the audio capture. Style is changeable from the mini's right-click menu or Settings → appearance → mini player: follow main / living fields / diagonal band / bass arch / off.
- **The window border is the progress bar.** A thin accent ring traced around the frameless edge fills clockwise with playback, and clicking anywhere along the border seeks there. Prefer the classic look? `progress: thin bar` swaps it.
- **Live lyric ticker** — one always-visible synced-lyric line under the artist, scramble-animated, fed by its own `LyricTracker` (the Discord one keeps its own enable state). Long lines don't get chopped to "…": the ticker wraps up to three lines and the window smoothly grows *down* to make room (width can't budge — Wayland anchors a widening window at its left edge — and the label's height is pinned per line, never per scramble frame, so the anti-spazz guarantee holds). The `[lyrics]` button expands a full synced-lyrics panel in place; its open/closed state is remembered.
- **`[pin]`** — keep the mini above other windows, from the button, the right-click menu, or Settings. On Wayland no client-side hint can do this (xdg-shell has no keep-above), so tide asks **KWin directly over its scripting D-Bus**; on X11 it's the plain `WindowStaysOnTopHint`. Re-applied on every show (a remap loses the flag), and on non-KDE Wayland compositors it degrades to a toast pointing at window rules.
- **Art ⇄ visualizer flip** — the album-art tile can swap for a live visualizer canvas (right-click → "visualizer tile", or the checkbox in Settings → mini player). It reuses the main visualizer's renderers (theme-picked) painting straight over the breathing backdrop, and the audio capture is only held while the mini is on screen with the vis tile showing and music actually playing.
- **Zen** — leave the mouse alone for a beat and the labels and controls fade out while the window itself draws up in one linear motion, until only the art card (gradient frame, ring and all) is left sitting on the desk. Any hover wakes it and the window grows back. Off-switchable ("auto-hide controls").
- **Lyrics always get room.** The same collapse serves the lyrics panel: if opening it would push the window past the bottom of the screen, the controls fold away immediately so the panel fits — and idle re-collapses them while the squeeze is needed, whether or not zen is enabled.
- **Bass resize (opt-in)** — with "bass resize" on, the card *physically* swells with the low-end envelope, up to 8px a side with the border ring riding along, quantized to whole pixels. It grows **from its center**: the window pre-reserves the full pad as a transparent gutter and the card breathes into it, so the window geometry never changes — necessary on Wayland, where a genuinely growing window would stay pinned at its top-left and only ever expand right/down. Flip it in the right-click menu or Settings → mini player.
- **Scroll anywhere = volume**, with a quick glow kick in the backdrop as feedback when it isn't already pulsing.
- **"start in mini player"** — the `mini_mode_default` setting existed since v1.1 and was never read; it now works and has a checkbox.
- Theme personality carries over wholesale: bracket buttons, per-theme text case (l33t in synthwave, UPPER in terminal-green), theme fonts, adaptive accent — the mini is unmistakably tide in every theme.
- **Five new themes, all original.** No ports this round — each one is tide's own: **abyss** (deep-ocean dark, bioluminescent cyan over near-black blue), **blackwater** (true #000000 for OLED panels, hairline borders, thin progress + slider, thumbnails off — nothing glows that doesn't have to), **golden hour** (warm sunset light theme — sand, espresso, burnt orange + dusty rose, polaroid album art), **storm** (slate greys, hard edges, IBM Plex Mono in UPPERCASE, `// ` list markers, one electric-yellow lightning accent, oscilloscope), and **undertow** (moody indigo depths with a single blood-red accent and a red wedge for volume). Every theme picks its own visualizer, controls, text case and widget variants — they're personalities, not palettes. (A sixth, the translucent **seaglass**, is built but shelved at `design/shelved-themes/` until its glass renders right everywhere — the `window_translucent` plumbing ships regardless.)
- **tide draws its own titlebar now.** The main window goes frameless and gets themed chrome: the bar, title and window buttons come from the active theme's palette — no more grey stranger's bar over golden hour. Full personality carry-over: brutalist themes get `[_] [□] [✕]` bracket buttons and the title runs through the theme's text case (**TIDE** in storm). Drag the bar to move (compositor-native, KDE snapping keeps working), double-click to maximize, grab any edge to resize. Prefer the system decoration? Settings → appearance → untick "tide titlebar" — it flips live.
- **Fonts are a real setting now.** The font picker lists **every** installed family (not just monospace), each row rendered in its own face so you pick by look, with tide's bundled three pinned on top. Picking previews **live** across the whole app; cancel puts everything back. And there's a font-size override (`theme default` by default) that fine-tunes on top of the ui-scale preset.

### Changed
- Compact layouts (walkman) no longer piggyback on mini mode — `apply_layout` handles chrome via its visibility flags alone, which also fixes Ctrl+M inside walkman force-showing the nav rail against the layout's wishes.
- Toasts, the tray toggle, and MPRIS `Raise` all target whichever window is active, so nothing renders into (or raises) a hidden main window while the mini is up.
- The mini's album art drops the 1px tile border (`AlbumArt.set_framed(False)`) — big art reads better bare over the gradient; list/strip tiles keep their frame.

### Fixed
- Quitting from the tray while the mini is open closes it cleanly instead of leaving a headless window keeping a dead player company; closing the mini from the compositor exits to the full window instead of stranding the app with no windows at all.
- **The mini no longer spazzes when a new lyric line lands.** The title/artist/ticker labels are pinned to the art's width: without the pin, every scramble frame re-measured the label (non-mono theme fonts give each random-glyph frame a different pixel width) and the fixed-size layout re-negotiated the *window* per frame — a visible shudder on every ticker update, zen included. Scrambles are also skipped entirely while zen has the ticker invisible.

## [1.2.7] — 2026-07-29 — prev button · expiry detection · freeze-crash fix

Four annoyances from the first AUR release, all small on the surface and none small underneath.

### Fixed
- **The random mid-listen freeze-crash is gone — and it was a proper whodunit.** Every background worker (stream resolve, like, radio, lyrics, prefetch…) tore itself down with `thread.finished → worker.deleteLater`, which destroys the worker's Python wrapper **on the worker's own thread**: Shiboken takes Qt's pooled connection mutex inside `~QObject`, then blocks waiting for the GIL. The GUI thread holds the GIL whenever Python runs, and during any stylesheet repolish it makes hundreds of `QObject::connect` calls that want those same pooled mutexes — Qt hashes unrelated objects onto a shared mutex pool, so the two threads don't even have to touch the same object to collide. Lock inversion, permanent freeze, compositor kill. Worker destruction now happens exclusively on the GUI thread via the `qthreads` retain registry (the `worker.deleteLater` connections are gone, and the rule is documented in `qthreads.py`). Found by reproducing the deadlock *inside the test suite* — the coredump's two stacks matched the live crash exactly.
- **Full-app restyles are deferred and coalesced.** The adaptive driver re-applied the entire application stylesheet synchronously inside whatever signal was emitting, once per palette event — the exact GUI-side half of the deadlock above, and a full-app repolish per track even when nothing changed. `ThemeManager` now batches every restyle onto the next event-loop turn: a burst of palette nudges costs one repolish, an unchanged stylesheet costs zero, and `setStyleSheet` never runs inside an emission. tide also pins the **Fusion** widget style at startup, so themes render identically on every desktop instead of inheriting whatever style plugin the platform injects underneath the QSS (KDE's Breeze runs its own connect-heavy machinery during every repolish — pure trigger surface).
- **The previous-track button did something for the first time.** `queue.back()` only ever walked backwards inside the *current* queue array — but `_play_now()` clears that array on every pick, so anyone playing songs one at a time sat at row 0 forever with nothing behind them. Every press fell through to the "restart the current track" branch, which is why the button looked dead. Playback now keeps a cross-queue history (capped at 100) that survives queue replacement, and `[prev]` walks it once the queue itself runs out. Going back doesn't re-record history, so prev/prev no longer ping-pongs between the same two songs, and the restored track is inserted *before* the current one (`Queue.add_prev`) so the next press keeps moving backwards rather than turning around.
- **Double-pressing prev goes back instead of restarting twice.** The >3s "restart the song" branch left `_last_position` at its pre-seek value until mpv's next position tick, so a quick second press re-read the stale position and restarted the track again.
- **The session-expired toast is no longer clipped.** Its ✕ was `setFixedWidth(24)` while the shared button rule applied `padding: 3px 10px` — 20px of padding against 24px of width left 4px for the glyph, which rendered as a bare dot. The dismiss button is now square and unpadded, and the toast measures wrapped text with `heightForWidth` instead of the single-line size hint.
- **A dead YouTube Music session is detected even when YouTube doesn't say so.** This is the one that made playback feel haunted. An expired cookie jar doesn't reliably 401 — YouTube also just answers **HTTP 200 with the signed-out payload**, and the account menu comes back with no `activeAccountHeaderRenderer`. Nothing in that response looks like a failure, so the 401-shaped sentinel never fired: the app went on reporting "signed in" while quietly serving anonymous results, which is exactly what "randomly getting stuff you wouldn't normally get, mid-session" was. `probe_auth()` now treats an anonymous account payload as expiry, matched narrowly on the account-header path so an unrelated YouTube layout change can't turn into a bogus sign-in prompt.

### Added
- **One-click `[refresh token]`.** The expiry toast's action used to open the sign-in wizard and make you redo the whole browser dance. In practice the browser is still signed in and only *tide's copy* of the cookies went stale, so the action now re-imports them silently from whichever Chromium-family profile still holds a live session — no dialog, no browser round-trip — and rebuilds the live client in place via `YTMusicSource.reload_client()`, so nothing needs a restart. The wizard remains the fallback for when no browser has a session, which is the only case where you genuinely have to go log in again.
- **Auth heartbeat.** A cheap authenticated round-trip every 10 minutes, so a session that dies mid-listen announces itself within minutes instead of waiting for you to notice the results going wrong. Network errors are never classified as expiry, and a known-dead source isn't re-probed.
- **Cookie expiry is recorded and surfaced.** The importer already read `expires_utc` out of the browser's cookie DB and threw it away; it's now converted from Chromium's 1601 epoch and stored in a sidecar `browser_meta.json` — kept *out* of `browser.json`, which ytmusicapi reads as a literal headers dict and would put on the wire. The Sources row leads with when the session was last **verified** rather than the cookie deadline: Google invalidates sessions server-side long before the cookie lapses, so a jar stamped "expires in 394 days" can be dead today, and quoting that number would be false reassurance. The deadline only appears once it's within 14 days, and is warned about within 3.

### Notes
- Sessions imported before this release have no recorded expiry. That reads as *unknown*, never as *expired* — the countdown starts after the next import or token refresh.

## [1.2.6] — 2026-07-26 — instant play + worker-thread crash fix — first AUR release

Supersedes the never-released 1.2.5. Rolls the instant-play work up with the use-after-free fix that was tearing down launch and playback, and ships tide to the Arch User Repository for the first time — `yay -S tide`.

### Added
- **Instant play** — clicking a track used to pay the full ~4.5 s yt-dlp resolve every time, because the prefetch that was supposed to have already done the work never ran (see the worker-lifetime fix below). With prefetch actually alive, resolution now starts before you commit: hovering a row begins a background resolve, and `attach_press` starts one on *mouse-down*, before activation even fires. `_play_track` joins an in-flight resolve instead of racing a duplicate one (10 s fallback timer, one retry on failure).
- **Result warming** — staggered pre-resolve of the top N search results, restricted to slow-resolve sources and replaced wholesale on each new search.
- **Playback settings section** — hover-prefetch toggle and a warm-results picker (off/2/3/5), applied live.
- **Shutdown thread join** — `qthreads.join()` asks retained worker threads to quit and waits briefly (capped per thread), so an in-flight network resolve can't have its thread ripped out from under it at exit.

### Fixed
- **Worker threads are no longer freed while still running.** PySide6 gives *Python* ownership of a QObject built without a parent, so the C++ object is deleted as soon as the last Python reference to its wrapper drops. A worker moved onto a QThread that lost its last reference got freed from the GUI thread while its own thread was still dispatching events to it — a use-after-free surfacing as SIGSEGV inside `QObject::~QObject`, preceded by Qt's *"shared QObject was deleted directly. The program is malformed and may crash."* Signal connections don't help: PySide6 holds only a **weak** reference to a bound-method slot, so `thread.started.connect(worker.run)` keeps nothing alive. Per-instance attributes don't either — the next call overwrites them and drops the previous worker mid-flight. Every `(thread, worker)` pair now lives in a registry until the QThread emits `destroyed`, and worker threads are deliberately left unparented so a widget teardown can't abort on a still-running thread. This is what crashed tide on a fast track change, on overlapping prefetches, and on a quick second click into a library/album/artist page.
- **Prefetch workers stopped being no-ops.** `StreamPrefetch`'s resolver workers were silently garbage-collected the moment `request()` returned — the module deliberately kept no Python references, as an earlier attempt to dodge a segfault. Every hover and neighborhood prefetch in 1.2.4 therefore did nothing at all.
- **Doomed yt-dlp double round-trips are skipped.** After the authenticated pass fails, it's skipped for 30 minutes per cookiefile mtime rather than paying the failing round-trip on every resolve.

### Packaging
- First AUR release. `sha256sums` now carries a real checksum instead of `SKIP`, and the maintainer line is populated.

## [1.2.4] — 2026-07-02 — security hardening + live lyrics + bug fixes

Supersedes the never-released 1.2.3.2. A full security pass (world-readable credential fix, art-fetch SSRF/local-file-read guard, mpv protocol allowlist, Subsonic cleartext-password enforcement, and remote-metadata UI-injection hardening) lands alongside live synced lyrics in Discord Rich Presence, the app-wide adaptive backdrop, browser-free YouTube Music playback, and the rest of the accuracy/robustness fixes below.

### Added
- **Living adaptive backdrop** — the main app surface can now breathe with album-derived color: local-painted adaptive styles drift behind transparent structural views and swell on bass without driving per-frame `setStyleSheet()` calls. Styles include layered fields, the classic diagonal sweep, and a bottom-edge hill that swells into a filled arch on bass.
- **Bass pulse feed sharing** — the visualizer and ambient backdrop share the same reference-counted audio capture feed, so opening/closing the visualizer no longer tears down the app-wide pulse.
- **Live lyric in Discord presence** — opt-in toggle under Settings → discord: when the playing track has synced lyrics, the presence state line swaps artist · album for the line under the playhead (`♪ like this`), reverting during intros, instrumental gaps, and untimed tracks. A headless tracker (not the lyrics panel) drives it, so it keeps working with the panel closed, and it reuses the panel's provider chain + on-disk cache — one fetch per track, not two. Lyric pushes get their own wider throttle spacing (4.5 s) so sustained line traffic stays inside Discord's ~5-writes-per-20 s budget — dense verses skip ahead to the newest line rather than queueing a backlog — and an urgent pause/skip write still preempts a pending lyric push. Off by default: lyrics are broadcast to everyone who can see your profile.

### Security
- **Cache & data directories are now owner-only (0700).** `ensure_dirs()` hardened only the config dir; the cache and data trees were left world-traversable at 0755. The librespot subprocess writes a reusable Spotify session credential (`credentials.json`) under the cache dir at its own 0644, so on any system with a group-readable home a co-user could lift it. All three top-level state roots are now chmod 0700 — a directory boundary that holds regardless of whether an individual writer remembers to tighten its own files.
- **Album-art fetches are restricted to http(s) and size-bounded.** Thumbnail URLs come straight from third-party server JSON, and both art-fetch paths handed them to Qt's `QNetworkAccessManager` unchecked — which natively speaks `file://`, `data:`, and `ftp://`. A malicious/MITM'd source could return `file:///home/you/.ssh/id_rsa` (local-file read) or `http://169.254.169.254/…` (blind SSRF to internal hosts). Fetches now reject any non-http(s) scheme before touching the network, enforce a transfer timeout, and abort mid-stream past an 8 MB ceiling so a giant/slow body can't exhaust memory. The disk write also moved to a temp-plus-atomic-replace so a pre-planted symlink at the cache path can't redirect the write.
- **Media playback rejects mpv meta-protocols.** Resolved stream targets now pass a scheme allowlist (http/https/file/bare local path) before reaching libmpv, so a hostile source or extractor can't hand back `edl://`, `lavfi://`, `memory://`, `av://`, etc. to make the player read or compose local files.
- **Subsonic never sends your password in cleartext over HTTP.** "Plain password (https only)" was only a label — nothing enforced it, so `plain` auth against an `http://` server transmitted the password in the query string. The transmission point now silently falls back to the salt+token scheme whenever the connection isn't HTTPS, so the cleartext password never crosses an unencrypted link (and never lands in server access logs).
- **Update-check links are constrained to real GitHub URLs.** The release `html_url` from the GitHub API fed straight into `QDesktopServices.openUrl`; it's now allowlisted to `https://github.com/…` at both the parse site and the click site, so an unexpected `javascript:`/off-platform value can't be opened.
- **YT auth files no longer flicker world-readable.** `browser.json` and the derived `yt_cookies.txt` were written at the umask default and chmod'd to 0600 afterward, leaving a brief 0644 window. They're now created 0600 up front via a temp-plus-atomic-replace helper.
- **Remote metadata can't inject markup into the UI.** `QLabel` defaults to AutoText, which renders anything tag-like as HTML — so a crafted album/artist description, lyric line, track title, or server error message could inject rich text or a `file://` image probe into the app. Every label that displays remote strings (album/artist headers and descriptions, the timed- and plain-lyrics views, the lyrics/up-next/toast text) is now forced to `PlainText`, so remote content always shows literally. (The karaoke view already escaped and was unaffected.)
- **Hardened response parsing against hostile/malformed servers.** Duration/count fields are coerced through a non-raising `safe_int` (a non-numeric or >4300-digit value previously raised `ValueError` and tore down the worker thread), Subsonic responses of the wrong JSON *shape* are rejected instead of crashing on `.get()`, `parse_lrc` skips absurd timestamps rather than aborting the whole parse, poisoned lyric caches degrade to a miss, and every remote JSON read is byte-capped so a multi-GB body can't OOM the app.

### Fixed
- **Expired YouTube Music cookies now announce themselves** — imported cookies die quietly: YouTube starts answering 401 and every layer above either showed a generic error or swallowed it and rendered empty (home → generic shelves, library → nothing), so expiry looked like random breakage until you guessed "re-import cookies". Every ytmusicapi call now runs through an auth sentinel that recognizes auth-shaped failures (HTTP 401 / "authentication credential"), flips the source to *session expired* (warn dot + honest status in Sources), and raises one sticky toast with a **[sign in]** action that opens the import wizard in place — sign back in and home/library reload on the spot. A cheap background probe at launch means a dead jar is reported seconds after startup, not whenever you next touch search. Network blips are never misread as expiry, and playback keeps its anonymous fallback while you decide.
- **Discord presence tracks slowed/sped playback** — the progress bar is drawn by Discord in real wall-clock time, but the `end` timestamp was always `start + duration`, assuming 1× speed. Play a track at 0.5× and the bar raced to the end in half the real time (and 2× overshot). The player now publishes a `speed_changed` signal; presence scales `end` to `start + duration / speed` and re-anchors `start` to the live position on every speed change, so a 4:00 song at 0.5× correctly reads as an 8:00 bar that stays in lockstep with the audio.
- **Presence reliably stops on pause / skip** — Discord silently drops presence writes past ~5 per 20 s, so a quick play→pause or a rapid skip could lose the *clear*, stranding a stale "playing …" on your profile. All pushes now funnel through a trailing-edge throttle (`MIN_PUSH_INTERVAL_S`) that always sends the **latest** desired state, so the final pause/clear can never be the write that gets swallowed.
- **YouTube Music plays without a browser open** — stream resolution ran yt-dlp **anonymously**, which is what trips "sign in to confirm you're not a bot" / age-gates and made playback feel like it needed a logged-in `music.youtube.com` tab. yt-dlp now authenticates from the cookies already harvested at sign-in (a Netscape cookie jar derived from `browser.json`, regenerated only when that file changes), so playback is self-sufficient with no browser running — and unlocks higher-bitrate formats. Falls back to an anonymous resolve if the cookies are stale, so a bad jar is never worse than none.
- **Adaptive colors stay faithful to album art** — palette picking now chooses dominant hue families by real pixel mass before boosting readability, so green/grey covers do not turn yellow/pink because of tiny bright details.
- **UI sounds no longer crash startup on fragile QtMultimedia stacks** — sound effects now dispatch through the system WAV player (`pw-play` / `paplay` / `aplay`) instead of constructing `QSoundEffect`, avoiding a native PipeWire/QtMultimedia segfault seen before the main window opened.
- **UI sounds actually ship in installed builds** — the six WAVs lived in repo-root `assets/sounds/`, which the wheel never packaged, so every pacman/pip install had silently dead UI sounds. They now live inside the package (`tide/sounds/`) and are included in the build; the sdist also carries the desktop file and icons it needs so a wheel built from the published tarball keeps its desktop integration.
- **Radio can't dead-end anymore** — answering a refill request with `disable_radio()` (which the app does when the active source has no radio capability) stranded the one-shot refill guard, so radio never refilled again for the rest of the session even after switching back to a capable source. The guard now always clears.
- **Removing the playing track behaves like skip** — deleting the current queue row left the audio playing the removed track while the highlight moved on, and the next advance skipped a song. Removal now plays the track that took the slot (or stops when there's nothing after it), keeping audio, highlight, and advance in agreement.
- **Slow responses can't overwrite fast ones** — searching twice quickly could interleave both result sets into one list (the slower query appended after the faster one landed), and opening playlist B while playlist A was still loading let A repaint the pane afterwards. Search and playlist-detail responses now carry a request generation and stragglers from abandoned requests are dropped.
- **Spotify no longer stalls boot or vanishes offline** — startup did a blocking token refresh on the GUI thread (up to 15 s on a dead network) and dropped the source entirely if it failed. The source now registers from the stored grant with zero network and refreshes lazily on first use. Token refreshes are serialized under a lock (Spotify rotates refresh tokens, so concurrent refreshes burned them), network failures back off instead of hammering, and a revoked grant (`invalid_grant`) flips the row to *session expired* with the same sticky sign-in toast YT Music uses.
- **Spotify library shows more than 10 playlists** — the dev-mode result cap was applied as a total instead of a page size; the library list now paginates through your whole playlist collection in capped pages.
- **Source panel can't freeze on Spotify status** — the status line fetched your Spotify profile over the network on every repaint of the sources view, on the GUI thread, and a failed fetch retried on each call. Profile lookups now run in the panel's background prober (like Subsonic's ping), failures are negative-cached, and the repaint path never touches the network.
- **Subsonic failures are honest** — search/library/playlist errors used to be swallowed into "no results" / empty views while the panel kept claiming "signed in". Errors now surface in the UI, the row's health flips on transport/credential failures (and heals on the next successful call), and a per-request error like *not found* no longer poisons the whole source.
- **Stale prefetched stream URLs don't replay failures** — when mpv errored on a pre-resolved URL (expired CDN signature), the dead URL stayed in the prefetch cache and each retry replayed it. Player errors now evict the current track's prefetch entry so the next attempt resolves fresh.
- **Visualizer/ambient capture survives audio-server hiccups** — if `parec` exited (sink unplugged, PipeWire restart), the FFT loop spun forever on a dead pipe with the child unreaped, leaving the visualizer permanently dark. The capture now detects the death, respawns up to three times, and surfaces an error if it keeps dying. The shared capture is also force-stopped at quit, so an orphaned `parec` can no longer outlive tide and hold your monitor stream open.
- **Local search accepts quotes** — a query containing `"` (e.g. `12" remix`) broke the FTS5 MATCH string and errored the whole search; embedded quotes are now escaped.
- **Explore rows and onboarding cards stop leaking theme connections** — two widgets connected lambdas to the app-lifetime theme signal, which never disconnects; every discarded row kept a callback firing into freed Qt objects on later theme changes. Both use bound methods now, which auto-disconnect on destruction.
- **Karaoke / synced lyrics finally match the audio** — timed lyrics always came from LRClib, matched by title/artist text, so the sync frequently belonged to a *different recording* (album cut vs music video vs remaster) and the highlight drifted seconds off the song. YouTube Music's own line-synced lyrics — authored against the exact video being played — are now fetched first and win whenever they exist; LRClib stays as the fallback for tracks YT hasn't synced. (Implementation quirk: YT only serves timestamps to mobile clients and 400s the mobile context under signed-in browser cookies, so a dedicated anonymous client does the timed fetch.)

### Security
- **Subsonic credentials no longer persist to disk in URLs** — stream URLs embed the auth token (or, in *plain* mode, the actual password) in the query string, and the stream cache wrote them world-readable to `~/.cache/tide/streams/subsonic.json`, where they survived sign-out — a standing credential for any local reader, since Subsonic tokens never expire. Subsonic URLs are now built fresh per request and never cached; the stream-cache directory/files are 0600/0700; any previously persisted file is purged on startup, sign-out, and reconfiguration; and settings/session/history writes were tightened to 0600 with atomic, crash-safe replacement (settings additionally keep a last-known-good `.bak` so power loss can't reset you to onboarding).

### Changed
- **Visualizer rendering is capped and cheaper** — oscilloscope repaints are timer-capped, rendered through a bounded offscreen buffer, and decimated to roughly one point per pixel. Added a fast envelope renderer for large/HiDPI windows.

## [1.2.3.1] — 2026-06-30 — bug fixes

Pure bug-fix patch on top of 1.2.3 — no new surface, just things that were quietly wrong. The headline is YouTube Music personalization: the home feed served the generic logged-out shelves and the library came up empty even while signed in.

### Fixed
- **YouTube Music home is personalized again** — `browser_import` was merging `.google.com` *and* `.youtube.com` cookies into one flat header and deduping by name across domains. The auth cookies (`SID`, `__Secure-3PSID`, `SAPISID`, `__Secure-3PAPISID`) exist on **both** domains with **different** values, so wrong-domain values reached `music.youtube.com` and YouTube treated every request as logged-out (`LOGGED_IN:false`) — search still worked only because it needs no auth, which masked the bug. Now imports only `youtube.com`-scoped cookies, exactly what a browser sends to `music.youtube.com`. Personalized shelves (Quick picks, Listen again, Mixed for you, …) and library are restored.
- **YouTube Music sign-out actually signs out** — `YTMusicSource` inherited the base no-op `sign_out()`, so the Sources-tab button never cleared the saved cookie and the row kept saying "signed in". It now clears the cookie and flips the row state.
- **In-app re-sign-in** — the source gear dialog showed no button at all for a signed-out auth source, so signing out stranded YouTube Music until a restart. Added a `[sign in]` button (and `begin_auth()`) that re-runs the import wizard and refreshes the live client in place — no restart.
- **Auth no longer self-destructs on a network blip** — `ensure_signed_in()` deleted the saved cookies on *any* exception while building the client (which makes a network call), silently signing the user out. Transient failures now leave the saved session intact.
- **Album art honors rounded corners** — QSS `border-radius` never clips a `QLabel` pixmap, and `AlbumArt` read the theme's base `layout.radius_px` instead of the effective corner-style radius, so the art stayed square inside a rounded border. The pixmap is now masked to `theming.effective_radius_px()`. Sharp themes and the circle/polaroid variants are unchanged.
- **Settings stop resetting on save** — the settings dialog rebuilt its working copy field-by-field and silently dropped 16 fields (`ui_sounds_enabled`, `sources_enabled`, Spotify/Subsonic credentials, `audio_fx_state`, `first_launch_complete`, …), resetting them to defaults every time you hit save. It now deep-copies the whole settings object.

## [1.2.3] — 2026-06-16 — ui sounds + crossfading views

Tide gets a sense of touch. Short percussive sounds when switching nav views, soft pops on modal open/close, chirps on checkbox/radio toggles — all six WAVs hand-authored, all ship in `assets/sounds/`. The sounds auto-mute the second music starts playing so they never compete with the audio you're actually listening to. View switches also crossfade now using the same motion helper the onboarding wizard already used. Defaults to **off** on first launch — opt in via Settings → appearance → "ui sounds".

### Added
- **UI sound dispatcher** — `tide.ui_sounds.UiSoundPlayer`: one `QSoundEffect` per WAV key, played via `play("nav")` / `play("modal_open")` etc. Volume capped at 20 % of system so clicks never startle.
- **Six bundled sounds** — `nav` / `back` (view switch + back), `modal_open` / `modal_close` (dialogs), `toggle_on` / `toggle_off` (checkbox + radio flips).
- **Auto-mute during playback** — listens to the playback router's `state_changed`; flips muted on `PlayState.PLAYING` and back off the instant the player pauses or stops. Reseeds from the live player state on app start so resume-from-paused-session stays silent or not as appropriate.
- **Crossfading view transitions** — `_switch_view`, `_push_view`, and `_go_back` route through `tide.ui.motion.crossfade_stack` with `DUR_SHORT` (200 ms). Motion intensity `off` falls through to a direct `setCurrentIndex` automatically — same path the onboarding wizard already used between steps.
- **Settings toggle** — new "ui sounds" row under "motion:" in the appearance form. Hot-applied on save (no restart). Default `False` so a fresh install is silent.

### Technical
- `assets/sounds/` directory + `README.md` author spec — WAV format target documented for future contributors.
- Missing WAVs degrade cleanly — the loader treats every key as optional, so a fresh checkout without files just plays silence per key.
- Toggle hookups live in `_on_master_toggle` / `_on_loudness` / `_on_compressor` / `_on_mono` (audio fx view) and `_on_row_enable` / `_on_federate_toggle` (source panel). Future toggles add one `self._ui_sound(...)` line to the same handler.

## [1.2.2] — 2026-06-16 — audio fx rack

The "slowed + reverb" aesthetic finally has the reverb. v1.2.2 ships a full audio-FX rack riding on top of the existing mpv playback path — a 10-band graphic EQ, a five-preset reverb (off / room / hall / cathedral / signature **slowed**), bass + treble shelves, loudness normalization for queue sanity, stereo width, a level-boost compressor, and a mono fold. Everything composes with the existing speed + pitch-correction controls because mpv layers its scaletempo around our user filter graph. Works across every source — YT Music, SoundCloud, Bandcamp, Mixcloud, Local, Subsonic — anything that resolves to a stream mpv plays.

### Added
- **`[audio fx]` panel** — new top-level view at `Ctrl+9`. 10 vertical EQ sliders (32 Hz → 16 kHz, ±12 dB, half-octave width). EQ preset cards (flat / bass boost / treble boost / vocal boost / v-shape / soft warmth). Reverb preset picker + wet slider. Bass + treble shelves. Loudness-norm / compressor / mono toggles. Stereo-width slider. Three user-saved EQ slots (`[save] [load] [clear]`).
- **Quick `[fx]` popover** — new now-playing-strip button (next to `[speed]`). Master enable, preset chooser, reverb chooser, bass + treble shelves. Right-click the button toggles the whole rack on/off without opening the popover.
- **Signature "slowed" reverb preset** — three-tap `aecho` chain tuned for the slowed-and-reverb vibe. Pair with playback speed 0.85× + pitch-correction off for the canonical tide sound.
- **Loudness normalization** — `loudnorm=I=-14:LRA=11:tp=-1.5` (the streaming-platform target) gives consistent perceived volume across queue tracks regardless of source mastering.
- **Persisted state** — full rack (master + EQ bands + every knob + custom slots) round-trips through `~/.config/tide/settings.toml` as a single `audio_fx_state` JSON string. Debounced saves (250 ms) so EQ-slider drag doesn't write the file 60 times a second.
- **Settings dialog `audio fx` section** — short explainer + `[open audio fx panel →]` jump.

### Technical
- New `tide/audio_fx.py` module — pure-Python `AudioFxState` dataclass + `build_filter_chain(state) → str` (renders mpv `af` chain in fixed order: EQ → bass → treble → stereo → compressor → reverb → loudnorm → mono). No Qt dependency.
- New `Player.set_audio_filter_chain(chain)` writes the mpv `af` property; rejection (unparseable filter string) leaves the previous chain intact and logs to stderr instead of crashing.
- `PlaybackBackend` default no-op + `PlaybackRouter` fan-out — librespot / MusicKit ignore the chain since they own their audio rendering path.

## [1.2.1] — 2026-06-16 — spotify (shelved) + subsonic + wizard fix

The architecture for Spotify lands — six sources can register, the library and search surfaces work end-to-end, librespot runs as a Spotify Connect device, OAuth and credentials caching are wired. **But audio playback is broken upstream** and there's no client-side fix. Spotify rolled out a platform-security update on 2026-02-06 that refuses audio-decryption keys to librespot regardless of how it authenticates (`--access-token`, librespot's own `--enable-oauth`, cached credentials — all fail with `audio key error 0 1`). Tide ships the source so the code path is ready when (if) Spotify reopens or librespot upstream patches it, but enabling Spotify surfaces an explicit warning that playback won't work.

Subsonic is the silver lining of the same release. Self-hosted music — Navidrome, Airsonic, gonic, Funkwhale, the reference Subsonic server — all speak the same REST surface, and tide now streams audio straight from your server. Search + library + albums + artists + home shelves + starred-as-liked all wired through `search3` / `getAlbumList2` / `getArtist` / `getSimilarSongs2`. No platform broker, no rate limits, no shelf state — your server, your music.

### Added (functional)
- **Spotify source** — search (10-result cap, see below), library + playlists (Liked Songs first), like/save, lyrics via LRClib fallback. Registered after auth completes; appears last in the source panel.
- **Subsonic / Navidrome source** — full Subsonic API 1.16.1 client: search3 for songs/albums/artists, getPlaylists + getPlaylist for library, getAlbum / getArtist / getArtistInfo2 for detail pages, getAlbumList2 (newest / frequent / starred / random) for home shelves, getSimilarSongs2 → getRandomSongs as the radio fallback, star/unstar for likes. MD5(password + salt) auth by default (safe over HTTP); plain-password mode for HTTPS-only Navidrome installs. Audio streams via the `stream` endpoint straight into mpv — same playback path as YT Music / SoundCloud / Bandcamp.
- **Subsonic connect dialog** — onboarding wizard ships a [set up] card for Subsonic that opens a URL + user + password + auth-style form with a `[test connection]` button (ping runs on a background thread, returns "signed in as X" or "can't reach …"). Same dialog reachable from the source panel's gear icon for re-configure or sign-out.
- **Shelved-state warning** — toggling Spotify on (in the onboarding wizard or the source panel) surfaces a confirmation dialog explaining what works, what doesn't, and why. Defaults to "No".
- **OAuth-PKCE sign-in for Web API** — onboarding's source step shows Spotify; clicking it opens the browser to Spotify's auth page and tide listens on `127.0.0.1:8898` for the redirect. Refresh tokens AES-encrypted at `~/.config/tide/spotify.json`.
- **Librespot subprocess + Web API control plane** — librespot runs as a Spotify Connect device named `tide` with `--system-cache ~/.cache/tide/librespot/`. tide drives play/pause/seek/queue via Web API. The router auto-switches between MPV (everywhere else) and librespot mid-queue.

### Spotify Dev Mode caveats (all the new February 2026 walls)
Spotify rolled out a tightened "Development Mode" tier on 2026-02-06. Apps that haven't been granted Extended Quota Mode (an explicit app review at developer.spotify.com) hit four new walls:
- **Audio decryption refused** — `audio_key error 0 1` for every track, regardless of auth method. This is the blocker that shelved playback.
- **Search results capped at 10** per query — anything higher returns 400 "Invalid limit". tide caps at 10 so the UI never sees the error.
- **`/browse/*` endpoints are 403** (featured-playlists, new-releases, categories) — home shelves can't render. Spotify's source registers without the `home` capability.
- **Artist top-tracks + related-artists are 403** — artist detail and track-station radio can't fill. Spotify's source registers without the `radio` capability.

### Fixed
- **First-launch wizard segfault** — clicking the `[set up]` button on a source card or canceling a YT cookie / Local-files dialog was opening a modal QDialog directly inside the click emission. On PySide6 + Python 3.14, returning to the Python frame ref-dropped the dialog while the SignalManager frames were still live, and the `deleteChildren` walk corrupted the heap. The setup dialog is now deferred past the emission via `QTimer.singleShot(0)`, and the dialog instance is explicitly `deleteLater()`'d instead of relying on Python ref-drop. Same blockSignals guard on the cancel-path uncheck so a second toggled emission can't re-enter mid-cleanup.
- **Radio refill against unsupported sources** — `_on_radio_refill_requested` checked the active source's `radio` capability; if the source declares no radio (now true for Spotify), tide auto-disables the queue's radio flag instead of spinning a worker that 403s in a loop.
- **librespot stderr was swallowed** — subprocess used to `stderr=subprocess.DEVNULL`, which hid the `Unrecognized option` / `audio key error` / Connect-handshake details that took most of v1.2.1's debugging time to surface. Now stderr inherits tide's so librespot's logs land in the same stream.

## [1.2.0.1] — 2026-06-16 — pre-spotify glow-up

### Added
- **Animations** — a motion system (`off` / `lite` / `full`) gating the new track-change signature: title scramble-decodes left-to-right while the album art crossfades between covers, layered on top of the existing adaptive accent fade. Reduced-motion env hint clamps `full` to `lite`.
- **Playback speed** — pitch-shifting speed control from 0.5× to 2.0× with a popover (`−0.05` / `+0.05` / presets / reset) and keyboard shortcuts (`[`, `]`, `\`). Pitch-shifted by default for the slowed-and-reverb / nightcore vibe; settings has a "preserve pitch" toggle for audiobook use.
- **Stream-URL prefetch** — when the current track has ≤15s remaining, tide pre-resolves the next track's stream URL. Auto-advance is now ~instant on cache hit; falls back silently on miss.
- **UI scale** — `compact` / `normal` / `large` / `huge` presets cascade through every fixed-size widget (track row, album art, cards, album/artist covers, view margins).
- **Adaptive central-area gradient** — opt-in subtle vertical gradient on the main content area (theme `bg` → album-derived `bg_alt`) that retints per track.
- **Soft corners** — `sharp` / `soft` / `rounded` picker applies a sticky `@radius` override across inputs, scrollbars, and the central-area clip.
- **Loading indicator** — customizable status-bar progress for the resolve → buffer → playing window. Five styles: `off`, `numbers`, `blocks`, `dots`, `ascii`.
- **Themed nav icons** — three sets: bundled brutalist SVG line-art (recolored to the active theme's `fg`), classic mono glyphs, and emoji.
- **Bundled fonts** — IBM Plex Mono, JetBrains Mono, and Inter ship in the package. New font picker in Settings overrides any theme's typography (editable to accept arbitrary system family names).

### Fixed
- **Adaptive theme color picker** — was sorting palette candidates purely by HLS saturation, so a single bright pixel could steal the accent. Now weighted by `vibrancy × √frequency` and normalized into a readable lightness band against the theme background.
- **Skip button** — now stops audio the instant you press it instead of letting the previous track play for the 1–3s the resolve worker takes.
- **Discord RP elapsed timer** — used to anchor to "queue selected" instead of "audio actually started," inflating the displayed elapsed time by the entire resolve+buffer window. Now anchors to `PlayState.PLAYING` via `now − player.position`; self-corrects for first-play, resume-from-pause, and reconnect-mid-song. Source label ("YouTube Music" etc.) now runs through `styled_case` so it tracks the active theme's typography.
- **Prefetch crash** — initial implementation held Python dict refs to the QThread that raced with Qt's `deleteLater` and segfaulted under PySide6. Now Qt-owned via `QThread(self)` with a clean `findChildren(QThread)`-based shutdown.

## [1.2.0] — 2026-06-16 — multi-source

tide is now a multi-source music client. A `MusicSource` ABC sits in front of every catalog; a `PlaybackRouter` dispatches audio to the producing source's declared backend.

- **5 sources at launch**: YouTube Music, SoundCloud, Bandcamp, Mixcloud, Local Files (mutagen + SQLite FTS5)
- **`[source]` panel** (Ctrl+8) — per-source enable + active-source + status dot + sub-dialog gear
- **Federated search** — runs every enabled source in parallel and tags each row with its source badge
- **Capability-aware UI** — library / explore / like / radio buttons adapt to what the active source supports
- **Per-source stream cache** — each source picks its own TTL
- **Source-aware Discord RP** — per-source asset keys for `large_image` / `small_image`
- v1.2.1 → Spotify (Librespot backend), v1.2.2 → Apple Music (MusicKit backend)

## [1.1.1] — 2026-06-16

Three lag/glitch fixes from end-of-v1.1 testing.

- **Adaptive theme override leak** — switching themes while adaptive was on left the previous theme's accent + bg_alt stuck in place. Now clears on every explicit theme apply.
- **Adaptive feedback loop** — in-flight accent animation re-triggering itself when token overrides emitted `theme_changed` mid-frame. Now gates on base-slug change.
- **Settings dialog lag** — opening Settings with adaptive on fired apply_layout + apply_theme + palette extraction for every dropdown's initial `setCurrentIndex`. Now `blockSignals` on all pickers during populate.

## [1.1.0] — 2026-06-15 — QOL kitchen sink

Five milestones of polish, discovery, integration, marquee features, and customization landed in this drop.

- **P1 polish + persistence** — resume on launch, sleep timer (Ctrl+I), mini-mode (Ctrl+M / double-click art), drag-to-reorder queue, history view (Ctrl+5), like/unlike (Ctrl+H), up-next preview, cache cap + auto-prune
- **P2 discovery** — explore page (Ctrl+6), artist + album detail, search filter tabs, thumbnails everywhere, per-theme text case (lowercase, UPPERCASE, l33t)
- **P3 visualizer** (Ctrl+7) — 9 theme-aware renderers (bars-mono, bars-filled, oscilloscope, neon-grid, circle-burst, mirror-bars, dot-matrix, starfield, matrix-rain), PipeWire monitor capture
- **P4 integration** — system tray, ListenBrainz scrobbling, LRClib timed lyrics fallback, toast notifications, daily update check, About section in Settings
- **P5 customization** — widget variants (5 slots × multiple variants), 4 layout presets (classic, focused, dj-deck, walkman)

## [1.0.0] — 2026-06-15 — initial release

A brutalist YouTube Music desktop client. Native Qt6, no Electron.

- Search, library, playlists, queue + radio autoplay, lyrics
- 10 swappable themes (brutalist-mono default, gruvbox, terminal-green, solarized-light, paper, nord, catppuccin, rose-pine, ambient, synthwave)
- MPRIS2 over QtDBus — media keys + KDE Plasma / GNOME panel controls
- Discord rich presence (opt-in, bring your own application id)
- GUI-first sign-in by importing cookies from your real browser

[1.2.1]: https://github.com/captiencelovesarch/tide/releases/tag/v1.2.1
[1.2.0.1]: https://github.com/captiencelovesarch/tide/releases/tag/v1.2.0.1
[1.2.0]: https://github.com/captiencelovesarch/tide/releases/tag/v1.2.0
[1.1.1]: https://github.com/captiencelovesarch/tide/releases/tag/v1.1.1
[1.1.0]: https://github.com/captiencelovesarch/tide/releases/tag/v1.1.0
[1.0.0]: https://github.com/captiencelovesarch/tide/releases/tag/v1.0.0
