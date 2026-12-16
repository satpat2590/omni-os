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
