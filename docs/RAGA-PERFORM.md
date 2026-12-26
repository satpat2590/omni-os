# Performing in Raga

Choose Perform to start a private session. Select a local track on each deck, press Play A and Play B, and move the crossfader. Center gives equal power. Set cue remembers the current file position until you reload the deck. The return button seeks back to it. Rate changes speed and pitch together. Leave Perform to stop both decks, the loop and MIDI input.

Use **+ Crate** on either side to collect tracks in order. Press a title to remove it. **Export M3U8** writes a new UTF-8 playlist containing absolute paths. Keep it private and keep the audio files in place. The crate lasts for this session.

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

## Live Studio

Choose **Perform → Live Studio**. Run the pattern and try A, G, K, J on the keyboard, or click the glass keys. Bloom plays D minor pentatonic notes from D4 to G5. Light adds a bright partial and Space adds stereo echoes. Editing the pattern temporarily takes the keyboard away from Bloom. The flower responds to the last note and the two sound settings.

Raga Native and Live Studio share playback. The crate and draft pattern survive until you leave Perform.

## Ensemble

Open Ensemble with **8**. Press **Play loop** to hear the two-bar starter. Drag across the harp strings, or play **A G J H** on the keyboard. Pick the **Tin whistle** row to answer the harp in the same D minor pentatonic scale. The four percussion rows offer four different strokes apiece.

Press **Record** while the loop plays and tap a phrase. The nearest eighth note on the chosen row takes your new sound, replacing any hit already there. **Finish take** returns to auditioning without stopping the loop. **Undo** reverses a continuous take as a group. A grid or tempo edit starts a separate undo group.

For precise edits, tap a sound above the grid and then an empty square on that instrument's row. Tap a filled square to remove it. The speaker buttons silence individual rows. Clear and Starter both replace the current pattern and can be undone while Ensemble remains open.

Raga keeps one draft on this device, including tempo and muted rows. Leaving Ensemble stops the audio and discards the undo history. **Save WAV** exports one cycle of the unmuted rows as normalized 44.1 kHz stereo, with a warm-up cycle for ringing tails. Choose a new filename. The volume slider changes monitoring only. To use a loop in the decks or the Lab, save it to a local music folder and refresh that folder in Listen.

### Keyboard playing

Press **Space** to play or stop and **R** to start or finish a take. Play the selected part with **A S D G H J K L** (the first four keys for percussion). Add drums with **Z X C V B N** without changing parts. In order these trigger thunder, frame drum, barrel drum, shaker, tambourine and cymbal. In Ensemble, **V** plays the shaker. Press **2** for Visualize. **Still Garden** is full-screen art with no audio input. **Pulse Lattice** is the heavy local audio-reactive scene. Neither scene talks to Spotify.

Use **↑ ↓** to choose a part and **← →** to move between steps. **Enter** toggles the focused step. For a phrase without live timing, hold **Shift** and play the selected part's keys. Each note replaces the current step and advances one square. While a slider has focus the arrows adjust that slider. Tab moves away from it.

**M** mutes or unmutes the selected row. **− / +** change tempo. **Command / Ctrl + Z** undoes an edit and **Command / Ctrl + S** exports a WAV. **?** shows the Ensemble shortcuts and **Escape** closes them.

### Offline sounds

The 32 mono one-shots in `raga/desktop/instruments/ensemble.pcm` were rendered from the six CC0 Fantasy Ensemble Synthesis Core packages. Their dedication is included in the instruments folder. No external code, accounts, MIDI devices or downloaded tracks are needed to play. The bank contains fixed articulations, with an eight-note harp, an eight-note D whistle and four strokes each for percussion, thunder drums, shaker and tambourine.

For maintainers who have the original sources, run `node /path/to/raga/desktop/instruments/render.cjs > ensemble.pcm` in a scratch directory alongside the six extracted `*-SynthesisCore` directories. The generator loads these source packages as code, so only use trusted copies. It writes little-endian 16-bit PCM at 24 kHz. Keep the bank order and durations in sync with `src/loopModel.ts`.

## Producer

Producer opens on launch. Press **6** for Producer or **8** for Ensemble. **P** switches between them. Each has its own local draft. Switching stops playback.

**Choose a sound.** Start with the blank piano roll or load Starter. Pick one of four melodic channels and change its instrument above the roll. Each channel can play grand piano, Prism synth, warm pad, sub bass, harp, tin whistle, electric piano, drawbar organ, strings or marimba. Changing the instrument affects that channel across the song. Tone controls brightness, the sliders on the left set the mix and Volume sets your listening level.

**Sing a part.** Stop playback, select a melodic channel and a starting pattern, then choose **Voice to notes → Start microphone**. Hum or sing one steady pitch at a time near the default microphone. Watch the note and input level. Choose **Finish take** within 15 seconds. The detector works locally, discards raw audio, trims leading silence and snaps notes to the current tempo and swing. It expects one melody in the C2–C6 range. Chords, beatboxing, room noise and background playback can give unreliable results.

Choose a sound and **Preview** the take. **Retake** starts over. **Add** layers the notes onto up to four consecutive patterns, stopping at P. A matching pitch and step takes the new length. Select Replace to clear only that channel across the indicated patterns first. Undo reverses the take and the instrument change together. Reusing a pattern in the song repeats every edit to it.

**Make a beat.** Press **Z X C V B N M ,** to play the kick, snare, closed hat, open hat, clap, tom, crash and pedal hat, even when a melodic channel is selected. Room kit uses sampled drums. Club kit layers in synthesized drum bodies and shapes the transients. Select Drum kit to edit all eight rows. Try kick on steps 1, 5, 9 and 13, snare on 5 and 13, and closed hats on 3, 7, 11 and 15. Turn up Swing to delay alternate sixteenths. Stop playback before changing tempo or swing.

**Record or write.** Press R in Pattern mode, play a phrase, then press R to finish. A pattern lasts one bar with 16 steps. Different pitches can share a step. A new strike at the same pitch and step replaces the previous note. Use the arrow keys and Enter to toggle a cell, or hold Shift and play a note to write and advance. On melodic channels, use the bracket keys to shift octaves, minus and plus to set new note lengths, and Shift with the left or right arrow on the start of a note to resize it. Accent applies to new notes. Undo restores the previous take or edit while the view is open.

**Arrange a song.** L and Shift + L move between patterns. Add patterns up to P. Copy overwrites the next pattern and wraps to A. On the Song row, append the selected pattern with plus, click a bar to cycle its pattern or use minus to remove the last bar. A song can contain 1–64 bars. Press O to switch modes. Space loops the selected pattern or plays the song once.

**Keep an editable copy.** Raga autosaves the current draft locally. Use **Save project as…** to keep a separate `.raga` file with the notes, instruments, mix and arrangement. Choose a fresh filename each time. Copy the file to another computer running this version and select **Open project**. Opening replaces the draft and can be undone until you leave Producer. Pairing with Omni does not automatically synchronize drafts.

**Export audio.** Command or Ctrl + S saves a normalized stereo WAV. Pattern export loops seamlessly with a warm-up pass. Song export starts from silence and allows the last notes to decay. Save to a new file in a local playlist and refresh Listen to use the audio in the decks.

The [instrument bank notes](../raga/desktop/instruments/PRODUCER.md) document the piano and drum recordings. Harp and whistle use the Ensemble bank above. Other voices use Web Audio.
