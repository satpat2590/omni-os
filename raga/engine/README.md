# Raga offline engine

Run `cargo run --release -- target/garden` from this directory to render Glass Garden. Use an empty destination. The renderer creates project.json, six sample WAVs and a 44.1 kHz stereo mix.wav. It refuses to overwrite files. Use `cargo run --release -- target/variation target/garden/project.json` to render an edited copy with the same generated sound set.

A project contains up to sixteen pads, eight tracks per pattern and a sequence of pattern indices. Steps are sixteenth notes. Each hit references a pad, a zero-based track and step, MIDI pitch (60 for original sample pitch), gate length in steps, probability, velocity and offset in steps. Odd steps are delayed by swing. The seed fixes probability decisions. Multiple events on one step form a chord.

Pad trim boundaries are fractions of source duration. The optional normalization, reverse and rate controls leave the original audio untouched. Stretch uses resampling and affects pitch. The renderer takes mono samples supplied by its caller. The bundled command regenerates the original synthetic sounds from source. It does not read arbitrary paths from a project file.

Glass Garden runs for 92 bars at 122 BPM. Its palette uses synthesized glass resonances, low percussion, filtered noise, wood clicks, bass and triangle chords. No third-party recordings or streaming inputs are used.

Verify with `cargo test --locked` and `cargo clippy --all-targets -- -D warnings`.
