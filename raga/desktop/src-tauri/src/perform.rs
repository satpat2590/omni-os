//! Local two-deck mixer. The live pattern syntax carries data only.
use super::*;
use midir::{MidiInput, MidiInputConnection};
use raga_engine::{garden, Hit, Pattern, RATE};
use rodio::buffer::SamplesBuffer;
use std::io::Write;
use tauri::Emitter;
use tauri_plugin_dialog::DialogExt;

struct Channel {
    sink: Sink,
    position: Arc<std::sync::atomic::AtomicU64>,
    samples_per_second: f64,
    failed: Arc<std::sync::atomic::AtomicBool>,
}
fn sink_time(seconds: f64, speed: f32) -> Result<Duration, String> {
    Duration::try_from_secs_f64(seconds / speed as f64).map_err(|e| e.to_string())
}
#[derive(Default)]
pub struct Rig {
    bridge: Option<bridge::Bridge>,
    epoch: usize,
    device: Option<Device>,
    decks: [Option<Channel>; 2],
    gains: [f32; 2],
    live: Option<Sink>,
    midi: Option<MidiInputConnection<()>>,
    pads: Vec<SamplesBuffer>,
    voices: Vec<Sink>,
}
pub type Stage = Mutex<Rig>;
impl Rig {
    fn mixer(&mut self) -> Result<&rodio::mixer::Mixer, String> {
        if self.device.is_none() {
            self.device = Some(Device::open()?)
        }
        Ok(&self.device.as_ref().unwrap().mixer)
    }
    pub fn attach(&mut self, epoch: usize, bridge: bridge::Bridge) -> Result<(), String> {
        self.check(epoch)?;
        if self.device.is_some() || self.midi.is_some() {
            return Err("Close the local session first".into());
        }
        self.bridge = Some(bridge);
        Ok(())
    }
    pub fn bridge(&mut self, epoch: usize) -> Result<&mut bridge::Bridge, String> {
        self.bridge
            .as_mut()
            .filter(|_| self.epoch == epoch)
            .ok_or_else(|| "Controller disconnected".into())
    }
    fn check(&self, epoch: usize) -> Result<(), String> {
        if self.epoch != epoch || self.bridge.is_some() {
            return Err("Performance closed".into());
        }
        Ok(())
    }
}
#[tauri::command]
pub fn reset_stage(stage: State<Stage>) -> usize {
    let mut r = stage.lock().unwrap();
    let epoch = r.epoch.wrapping_add(1);
    *r = Rig {
        epoch,
        ..Rig::default()
    };
    epoch
}
fn levels(x: f32) -> [f32; 2] {
    let angle = x.clamp(0., 1.) * std::f32::consts::FRAC_PI_2;
    [angle.cos().max(0.), angle.sin()]
}
#[tauri::command]
pub async fn deck(
    store: State<'_, Store>,
    stage: State<'_, Stage>,
    epoch: usize,
    side: usize,
    action: String,
    value: f64,
    id: Option<i64>,
) -> Result<(), String> {
    if side > 1 || !value.is_finite() {
        return Err("Invalid deck value".into());
    }
    let source = if action == "load" {
        let path = resolve(&store, id.ok_or("Select a track")?)?;
        Some(
            tauri::async_runtime::spawn_blocking(move || {
                Decoder::try_from(File::open(path).map_err(|e| e.to_string())?)
                    .map_err(|e| e.to_string())
            })
            .await
            .map_err(|e| e.to_string())??,
        )
    } else {
        None
    };
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    if let Some(source) = source {
        let sink = Sink::connect_new(r.mixer()?);
        sink.pause();
        sink.set_volume(r.gains[side]);
        let source = buffer::Buffered::new(source);
        let position = source.position.clone();
        let failed = source.failed.clone();
        let samples_per_second = source.channels() as f64 * source.sample_rate() as f64;
        sink.append(source);
        r.decks[side] = Some(Channel {
            sink,
            position,
            failed,
            samples_per_second,
        });
    } else {
        let s = &r.decks[side].as_ref().ok_or("Load a deck first")?.sink;
        match action.as_str() {
            "play" => s.play(),
            "pause" => s.pause(),
            "seek" => s
                .try_seek(sink_time(value, s.speed())?)
                .map_err(|e| e.to_string())?,
            "rate" => s.set_speed(value.clamp(0.5, 2.) as f32),
            _ => return Err("Unknown deck action".into()),
        }
    }
    Ok(())
}
#[tauri::command]
pub fn mix(
    stage: State<Stage>,
    epoch: usize,
    cross: f32,
    volume: f32,
) -> Result<[(f64, bool, bool, bool); 2], String> {
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    let mut result = [(0., false, true, false); 2];
    for (i, level) in levels(cross).iter().enumerate() {
        r.gains[i] = level * volume.clamp(0., 1.) * 0.65;
        if let Some(d) = &r.decks[i] {
            let s = &d.sink;
            s.set_volume(r.gains[i]);
            result[i] = (
                d.position.load(Relaxed) as f64 / d.samples_per_second,
                !s.is_paused() && !s.empty(),
                s.empty(),
                d.failed.load(Relaxed),
            )
        }
    }
    Ok(result)
}
fn parse(code: &str) -> Result<Pattern, String> {
    if code.len() > 2048 {
        return Err("Pattern exceeds 2048 bytes".into());
    }
    let mut hits = vec![];
    for (row, line) in code.lines().enumerate() {
        let mut tokens = line.split_whitespace();
        let Some(name) = tokens.next() else { continue };
        let pad = [
            "kick", "clap", "hat", "glass", "rim", "rain", "bass", "keys",
        ]
        .iter()
        .position(|n| *n == name)
        .ok_or_else(|| format!("Line {} · unknown instrument", row + 1))?;
        let steps = tokens
            .next()
            .filter(|s| s.len() == 16 && s.is_ascii())
            .ok_or("Use 16 steps per line")?;
        let note = tokens
            .next()
            .unwrap_or("60")
            .parse::<u8>()
            .ok()
            .filter(|n| *n <= 127)
            .ok_or("MIDI note must be 0–127")?;
        if tokens.next().is_some() {
            return Err("Expected instrument, steps and optional MIDI note".into());
        }
        for (step, c) in steps.bytes().enumerate() {
            let velocity = match c {
                b'.' => continue,
                b'x' => 0.7,
                b'X' => 1.,
                b'o' => 0.35,
                _ => return Err("Use . x X o for steps".into()),
            };
            hits.push(Hit {
                step: step as u8,
                track: pad as u8,
                pad,
                note,
                length: if pad >= 3 { 3. } else { 1. },
                offset: 0.,
                velocity,
                probability: 1.,
            })
        }
    }
    if hits.is_empty() || hits.len() > 128 {
        return Err("Use between 1 and 128 hits".into());
    }
    Ok(Pattern { steps: 16, hits })
}
fn bar(code: &str, bpm: u16) -> Result<SamplesBuffer, String> {
    if !(60..=200).contains(&bpm) {
        return Err("Tempo must be 60–200".into());
    }
    let mut p = garden::project();
    p.bpm = bpm;
    p.patterns = vec![parse(code)?];
    p.arrangement = vec![0; 4];
    // Take an interior bar so delay and reverb have time to settle before looping.
    let frames = p.render(&garden::sounds())?;
    let len = frames.len() / 4;
    let samples = frames[len..2 * len]
        .iter()
        .flatten()
        .copied()
        .collect::<Vec<_>>();
    Ok(SamplesBuffer::new(2, RATE, samples))
}
#[tauri::command]
pub async fn live(
    stage: State<'_, Stage>,
    epoch: usize,
    code: Option<String>,
    bpm: u16,
    volume: f32,
) -> Result<(), String> {
    let audio = if let Some(code) = code {
        Some(
            tauri::async_runtime::spawn_blocking(move || bar(&code, bpm))
                .await
                .map_err(|e| e.to_string())??,
        )
    } else {
        None
    };
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    r.live = if let Some(audio) = audio {
        let s = Sink::connect_new(r.mixer()?);
        s.set_volume(volume.clamp(0., 1.) * 0.45);
        s.append(audio.repeat_infinite());
        Some(s)
    } else {
        None
    };
    Ok(())
}
fn note_on(msg: &[u8]) -> Option<(usize, u8)> {
    match msg {
        [status, n @ 36..=41, v @ 1..=127] if status & 0xf0 == 0x90 => {
            Some(((n - 36) as usize, *v))
        }
        _ => None,
    }
}
#[tauri::command]
pub async fn midi(
    app: tauri::AppHandle,
    stage: State<'_, Stage>,
    epoch: usize,
    port: Option<String>,
) -> Result<Vec<(String, String)>, String> {
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    r.midi = None;
    let input = MidiInput::new("Raga").map_err(|e| e.to_string())?;
    let ports = input
        .ports()
        .iter()
        .map(|p| {
            (
                p.id(),
                input.port_name(p).unwrap_or_else(|_| "MIDI input".into()),
            )
        })
        .collect();
    if let Some(id) = port {
        let p = input.find_port_by_id(id).ok_or("MIDI input disconnected")?;
        r.midi = Some(
            input
                .connect(
                    &p,
                    "Raga pads",
                    move |_, msg, _| {
                        if let Some((pad, velocity)) = note_on(msg) {
                            let _ = app.emit("raga-pad", (epoch, pad, velocity));
                        }
                    },
                    (),
                )
                .map_err(|e| e.to_string())?,
        )
    }
    Ok(ports)
}
#[tauri::command]
pub async fn strike(
    stage: State<'_, Stage>,
    epoch: usize,
    pad: usize,
    volume: f32,
) -> Result<(), String> {
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    if r.pads.is_empty() {
        r.pads = garden::sounds()
            .into_iter()
            .map(|s| SamplesBuffer::new(1, s.rate, s.mono))
            .collect()
    }
    let sample = r.pads.get(pad).ok_or("Invalid pad")?.clone();
    voice(&mut r, sample, volume)
}
fn voice(r: &mut Rig, sample: SamplesBuffer, volume: f32) -> Result<(), String> {
    r.voices.retain(|s| !s.empty());
    if r.voices.len() >= 12 {
        r.voices.remove(0);
    }
    let sink = Sink::connect_new(r.mixer()?);
    sink.set_volume(volume.clamp(0., 1.) * 0.5);
    sink.append(sample);
    r.voices.push(sink);
    Ok(())
}
fn playlist(paths: &[std::path::PathBuf]) -> Result<String, String> {
    let mut list = String::from("#EXTM3U\n");
    for path in paths {
        let s = path
            .to_str()
            .filter(|s| !s.contains(['\r', '\n']))
            .ok_or("Unsupported playlist filename")?;
        if let Some(unc) = s.strip_prefix(r"\\?\UNC\") {
            list.push_str(r"\\");
            list.push_str(unc);
        } else {
            list.push_str(s.strip_prefix(r"\\?\").unwrap_or(s));
        }
        list.push('\n');
    }
    Ok(list)
}
#[tauri::command]
pub async fn crate_export(
    app: tauri::AppHandle,
    store: State<'_, Store>,
    ids: Vec<i64>,
) -> Result<bool, String> {
    if ids.is_empty() || ids.len() > 5000 {
        return Err("Choose between 1 and 5000 tracks".into());
    }
    let paths = ids
        .iter()
        .map(|id| resolve(&store, *id))
        .collect::<Result<Vec<_>, _>>()?;
    let list = playlist(&paths)?;
    let Some(file) = app
        .dialog()
        .file()
        .add_filter("M3U8", &["m3u8"])
        .set_file_name("Raga.m3u8")
        .blocking_save_file()
    else {
        return Ok(false);
    };
    let path = file
        .into_path()
        .map_err(|_| "Unsupported destination")?
        .with_extension("m3u8");
    File::create_new(path)
        .and_then(|mut file| file.write_all(list.as_bytes()))
        .map_err(|e| e.to_string())?;
    Ok(true)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn patterns_are_data_only() {
        assert!(parse("kick X...x...x...x...").is_ok());
        assert!(parse("hat ................").is_err());
        assert!(parse("exec X...............").is_err());
        assert!(parse("bass x............... 128").is_err());
        assert!(parse("rain X............... 36 extra").is_err());
        let b = bar("kick X...x...x...x...", 120).unwrap();
        assert_eq!(b.total_duration().unwrap().as_secs_f64(), 2.);
        assert!(b.into_iter().any(|x| x.abs() > 0.01));
    }
    #[test]
    fn midi_and_fader() {
        assert_eq!(sink_time(30., 1.25).unwrap().as_secs_f64(), 24.);
        assert_eq!(sink_time(30., 0.75).unwrap().as_secs_f64(), 40.);
        assert_eq!(note_on(&[0x92, 41, 64]), Some((5, 64)));
        assert_eq!(note_on(&[0x90, 36, 0]), None);
        assert_eq!(note_on(&[0x80, 36, 1]), None);
        for x in [0., 0.5, 1.] {
            let [a, b] = levels(x);
            assert!((a * a + b * b - 1.).abs() < 0.0001)
        }
    }
    #[test]
    fn crate_paths() {
        let win = playlist(&[
            r"\\?\C:\Music\a.wav".into(),
            r"\\?\UNC\server\music\b.wav".into(),
        ])
        .unwrap();
        assert_eq!(
            win.lines().skip(1).collect::<Vec<_>>(),
            [r"C:\Music\a.wav", r"\\server\music\b.wav"]
        );
        assert_eq!(
            playlist(&["música.wav".into()]).unwrap(),
            "#EXTM3U\nmúsica.wav\n"
        );
        assert!(playlist(&["a\nb".into()]).is_err())
    }
}

// A struck glass voice with a detuned pair, inharmonic partial and two stereo taps.
fn bloom(note: usize, light: f32, space: f32) -> Result<SamplesBuffer, String> {
    let semitone = *[0, 3, 5, 7, 10, 12, 15, 17]
        .get(note)
        .ok_or("Unknown key")?;
    let hz = 293.665 * 2_f32.powf(semitone as f32 / 12.);
    let mut samples = Vec::with_capacity(4 * RATE as usize);
    for frame in 0..(2 * RATE) as usize {
        let t = frame as f32 / RATE as f32;
        let phase = t * hz * std::f32::consts::TAU;
        let envelope = (t * 250.).min(1.) * (-4. * t).exp() * (100. * (2. - t)).min(1.);
        let dry = envelope
            * (0.38 * phase.sin()
                + 0.18 * (phase * 1.004).sin()
                + 0.24 * light * (phase * 2.71).sin() * (-6. * t).exp());
        let tap = |delay: usize| frame.checked_sub(delay).map_or(0., |i| samples[i * 2]);
        let left = dry + space * 0.29 * tap(RATE as usize / 5);
        let right = dry + space * 0.36 * tap(RATE as usize * 3 / 10);
        samples.extend([left, right]);
    }
    Ok(SamplesBuffer::new(2, RATE, samples))
}
#[tauri::command]
pub async fn chime(
    stage: State<'_, Stage>,
    epoch: usize,
    note: usize,
    light: f32,
    space: f32,
    volume: f32,
) -> Result<(), String> {
    stage.lock().unwrap().check(epoch)?;
    let sample = tauri::async_runtime::spawn_blocking(move || {
        bloom(note, light.clamp(0., 1.), space.clamp(0., 1.))
    })
    .await
    .map_err(|_| "Voice unavailable")??;
    let mut r = stage.lock().unwrap();
    r.check(epoch)?;
    voice(&mut r, sample, volume)
}
#[test]
fn bloom_voice_has_a_stereo_tail() {
    let data: Vec<_> = bloom(0, 1., 1.).unwrap().collect();
    assert_eq!(data.len(), 4 * RATE as usize);
    assert!(data.iter().all(|s| s.is_finite() && s.abs() < 1.));
    assert!(data
        .as_chunks::<2>()
        .0
        .iter()
        .any(|p| (p[0] - p[1]).abs() > 0.04));
    assert!(data.iter().rev().take(1000).all(|s| s.abs() < 0.01));
    assert!(bloom(8, 0., 0.).is_err());
}
