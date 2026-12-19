# Performing in Raga

Choose Perform to start a private session. Select a local track on each deck, press Play A and Play B, and move the crossfader. Center gives equal power. Set cue remembers the current file position until you reload the deck. The return button seeks back to it. Rate changes speed and pitch together. Leave Perform to stop both decks, the loop and MIDI input.

Use **+ Crate** on either side to collect tracks in order. Press a title to remove it. **Export M3U8** writes a new UTF-8 playlist for Mixxx containing absolute paths. Keep it private and keep the audio files in place. The crate lasts for this session.

## Live patterns

Run the supplied groove or edit the text and press Apply. Control or Command plus Enter starts the edited bar from its beginning. A rejected edit leaves the previous bar running. The last successfully submitted pattern stays on this device. Each line has an instrument, 16 sixteenth notes, and an optional MIDI pitch from 0 through 127 with 60 as the default.

```text
kick  X...x...X...x...
hat   ..x...xo..x...xo
glass ...o..x..o...x.. 67
bass  X......x..x..... 36
```

The instruments are kick, clap, hat, glass, rim, rain, bass and keys. A dot rests. The letters o, x and X increase in strength. The parser accepts only this notation, with limits of 2,048 bytes and 128 hits. It cannot run scripts, fetch samples, open paths or access other applications. Sounds come from the local Glass Garden synthesizer. The loop has an independent tempo and does not synchronize deck playback.

Scan inputs to choose a MIDI controller. Notes 36 through 41 on any channel trigger the six percussion and texture pads with velocity. A zero-velocity note is ignored. Scan again to disconnect and refresh the list.

## Free companion tools

| Use | Suggested tool | How it fits |
| --- | --- | --- |
| DJing | [Mixxx](https://mixxx.org/) | Import a crate for beat grids, controller mappings and cue monitoring. |
| Live coding | [Strudel](https://strudel.cc/) | Explore longer generative patterns in a separate browser session. |
| Sound design | [Surge XT](https://github.com/surge-synthesizer/surge) | Record an original synth phrase to WAV, then add its folder in Listen. |
| Production | [LMMS](https://github.com/LMMS/lmms) | Arrange exported loops with additional instruments in a full song editor. |
| Visualization | [projectM](https://github.com/projectM-visualizer/projectm) | Explore MilkDrop-style presets separately with authorized local audio. |

These are independent programs. Raga uses original notation and audio code. It does not bundle their runtimes, sample libraries or presets. Review the [Strudel license guidance](https://warm.strudel.cc/technical-manual/project-start/) before integrating its AGPL code, and check the [projectM licensing notes](https://github.com/projectM-visualizer/projectm#license) separately for the library and presets. Use material you own or have permission to sample.

## Live Studio

Choose **Perform → Live Studio**. Run the pattern and try A, G, K, J on the keyboard, or click the glass keys. Bloom plays D minor pentatonic notes from D4 to G5. Light adds a bright partial and Space adds stereo echoes. Editing the pattern temporarily takes the keyboard away from Bloom. The flower responds to the last note and the two sound settings.

Raga Native and Live Studio share playback. Switching to an external controller stops the local decks, loops and pads. The crate and draft pattern survive until you leave Perform. Disconnecting a controller leaves playback in the other app running.

## Mix Spotify tracks in an official DJ app

In **Spotify**, choose **Open djay**, **Open rekordbox** or **Open VirtualDJ**. On macOS this opens the installed application if available. Otherwise the button opens its official website. Sign in to Spotify Premium in the partner app, load two songs there and use its mixer. No track links, credentials, audio or deck state are transferred by these buttons. See [Spotify's supported software and restrictions](https://support.spotify.com/us/article/dj-integration/) for availability, online use and private, non-commercial playback. [djay](https://www.algoriddim.com/spotify) offers a free starting point with Premium.

## Control local files in a separate DJ app

Use only tracks you have permission to mix. The checkbox confirms your choice. Raga cannot inspect the file source in another application. Disconnect before loading any streaming music. Neither bridge receives audio or automatically loads a track. Knobs display outgoing values, so start with the listening volume low to avoid sudden changes.

### djay MIDI

On macOS, choose **Perform → djay MIDI → Raga · virtual controller**, confirm local files and connect. In djay Pro select Raga as the MIDI source and use [MIDI Learn](https://help.algoriddim.com/user-manual/djay-pro-mac/hardware/midi-mapping/mapping) to bind each control. Save the mapping there. Other platforms require an existing MIDI output routed into the DJ application. MIDI is one-way. An open output does not establish whether the other application is listening.

| Control | MIDI message |
| --- | --- |
| Deck A, deck B | Channels 1 and 2 respectively |
| Play/pause, hot cue 1, sync, four-beat loop, exit loop, FX 1 | Notes 36–41, press followed by release |
| Level, low, mid, high, filter | CC 16–20, values 0–127 |
| Crossfader | Channel 1, CC 21, center 64 |

### VirtualDJ

Install [Network Control](https://virtualdj.com/wiki/NetworkControlPlugin) in VirtualDJ Pro 2023 or later. In the Master effect settings choose a port from 1024 to 65535. Restrict plugin access to this machine and use authentication. In **Perform → VirtualDJ**, enter that port, confirm local files and connect. Raga uses only 127.0.0.1 and displays each deck's play state and BPM. The plugin's own network exposure depends on its configuration and firewall.

For an authenticated plugin, supply RAGA_VDJ_TOKEN and matching RAGA_VDJ_PORT through the private environment loaded by omni-svc for the desktop process. Leave both unset for a plugin without authentication. The token has no default. Raga sends it in the Authorization header only to that port. No external account credentials are needed.

### Check a setup

With two short local tracks and the output turned down, start A, change B's filter and center the crossfader. Confirm the matching controls move in the DJ app. For VirtualDJ compare BPM, then disable the plugin and verify that Raga disconnects. On macOS a terminal in a working CoreMIDI session can test a temporary source and receiver with `cargo test --locked virtual_source_sends_real_midi -- --ignored` in `raga/desktop/src-tauri`.

## Ensemble

Open Ensemble with **8**. Press **Play loop** to hear the two-bar starter. Drag across the harp strings, or play **A G J H** on the keyboard. Pick the **Tin whistle** row to answer the harp in the same D minor pentatonic scale. The four percussion rows offer four different strokes apiece.

Press **Record** while the loop plays and tap a phrase. The nearest eighth note on the chosen row takes your new sound, replacing any hit already there. **Finish take** returns to auditioning without stopping the loop. **Undo** reverses a continuous take as a group. A grid or tempo edit starts a separate undo group.

For precise edits, tap a sound above the grid and then an empty square on that instrument's row. Tap a filled square to remove it. The speaker buttons silence individual rows. Clear and Starter both replace the current pattern and can be undone while Ensemble remains open.

Raga keeps one draft on this device, including tempo and muted rows. Leaving Ensemble stops the audio and discards the undo history. **Save WAV** exports one cycle of the unmuted rows as normalized 44.1 kHz stereo, with a warm-up cycle for ringing tails. Choose a new filename. The volume slider changes monitoring only. To use a loop in the decks or the Lab, save it to a local music folder and refresh that folder in Listen.

### Keyboard playing

Press **Space** to play or stop and **R** to start or finish a take. Play the selected part with **A S D G H J K L** (the first four keys for percussion). Add drums with **Z X C V B N** without changing parts. In order these trigger thunder, frame drum, barrel drum, shaker, tambourine and cymbal. In Ensemble, **V** plays the shaker. Press **2** for Visualize.

Use **↑ ↓** to choose a part and **← →** to move between steps. **Enter** toggles the focused step. For a phrase without live timing, hold **Shift** and play the selected part's keys. Each note replaces the current step and advances one square. While a slider has focus the arrows adjust that slider. Tab moves away from it.

**M** mutes or unmutes the selected row. **− / +** change tempo. **Command / Ctrl + Z** undoes an edit and **Command / Ctrl + S** exports a WAV. **?** shows the Ensemble shortcuts and **Escape** closes them.

### Offline sounds

The 32 mono one-shots in `raga/desktop/instruments/ensemble.pcm` were rendered from the six CC0 Fantasy Ensemble Synthesis Core packages. Their dedication is included in the instruments folder. No external code, accounts, MIDI devices or downloaded tracks are needed to play. The bank contains fixed articulations, with an eight-note harp, an eight-note D whistle and four strokes each for percussion, thunder drums, shaker and tambourine.

For maintainers who have the original sources, run `node /path/to/raga/desktop/instruments/render.cjs > ensemble.pcm` in a scratch directory alongside the six extracted `*-SynthesisCore` directories. The generator loads these source packages as code, so only use trusted copies. It writes little-endian 16-bit PCM at 24 kHz. Keep the bank order and durations in sync with `src/loopModel.ts`.

## Producer

Press **8** for Ensemble, then **P** to switch between Ensemble and Producer. Raga remembers which one you last used. Each has its own local draft. Switching stops playback. No controller, external synth or account is required.

**Start with a song.** Choose Song and press Space to hear the four-bar starter. Listen for the change when the pad enters on the second bar. Stop, choose Pattern A and select Grand piano. Tap **A, E and G** together for a C minor chord. Hold the keys for a longer note. Use **Q** to cycle through piano, plucked synth, warm pad, sub bass and the drum machine. Tone sets the brightness of the next notes on the selected melodic channel. The level sliders affect individual parts in the mix. The volume slider affects monitoring only.

**Make a beat.** Press **Z X C V B N M ,** to play the kick, snare, closed hat, open hat, clap, tom, crash and pedal hat, even when a melodic channel is selected. Room kit uses sampled drums. Club kit layers in synthesized drum bodies and shapes the transients. Select Drum kit to edit all eight rows. Try kick on steps 1, 5, 9 and 13, snare on 5 and 13, and closed hats on 3, 7, 11 and 15. Turn up Swing to delay alternate sixteenths. Stop playback before changing tempo or swing.

**Record or write.** Press R in Pattern mode, play a phrase, then press R to finish. A pattern lasts one bar with 16 steps. Different pitches can share a step. A new strike at the same pitch and step replaces the previous note. Use the arrow keys and Enter to toggle a cell, or hold Shift and play a note to write and advance. On melodic channels, use the bracket keys to shift octaves, minus and plus to set new note lengths, and Shift with the left or right arrow on the start of a note to resize it. Accent applies to new notes. Undo restores the previous take or edit while the view is open.

**Arrange and save.** Select one of four reusable patterns with L or Shift + L. Copy overwrites the next pattern, wrapping from D to A. Click a song bar to cycle its pattern, append the current pattern with the plus button or remove the last bar with minus. The song holds one to eight bars. Changes to a pattern affect every occurrence. O switches between Pattern and Song when stopped. Command or Ctrl + S exports the selected mode as a normalized stereo WAV. Save to a new file in a local playlist and refresh Listen to use the audio in the decks. The project format is internal to Raga.

The [instrument bank notes](../raga/desktop/instruments/PRODUCER.md) document the CC0 recordings and processing. The three synth voices and additional electronic percussion are generated locally with Web Audio.
