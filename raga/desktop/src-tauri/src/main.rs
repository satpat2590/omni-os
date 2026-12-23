#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod bridge;
mod buffer;
mod catalog;
mod demo;
mod ensemble;
mod perform;
mod remote;
mod studio;
use base64::Engine;
use catalog::{resolve, Store};
use lofty::file::TaggedFileExt;
use rodio::{Decoder, OutputStreamBuilder, Sink, Source};
use rustfft::{num_complex::Complex, FftPlanner};
use std::{
    fs::File,
    sync::{
        atomic::{AtomicU32, AtomicUsize, Ordering::Relaxed},
        Arc, Mutex,
    },
    time::Duration,
};
use tauri::{Manager, State};
const N: usize = 2048;
struct Meter {
    pos: AtomicUsize,
    buf: [AtomicU32; N],
}
struct Tap<S> {
    inner: S,
    meter: Arc<Meter>,
    ch: u16,
}
impl<S: Source> Iterator for Tap<S> {
    type Item = f32;
    fn next(&mut self) -> Option<f32> {
        let x = self.inner.next()?;
        if self.ch == 0 {
            let n = self.meter.pos.load(Relaxed);
            self.meter.buf[n % N].store(x.to_bits(), Relaxed);
            self.meter.pos.store(n.wrapping_add(1), Relaxed);
        }
        self.ch = (self.ch + 1) % self.channels();
        Some(x)
    }
}
impl<S: Source> Source for Tap<S> {
    fn current_span_len(&self) -> Option<usize> {
        self.inner.current_span_len()
    }
    fn channels(&self) -> u16 {
        self.inner.channels()
    }
    fn sample_rate(&self) -> u32 {
        self.inner.sample_rate()
    }
    fn total_duration(&self) -> Option<Duration> {
        self.inner.total_duration()
    }
    fn try_seek(&mut self, t: Duration) -> Result<(), rodio::source::SeekError> {
        self.inner.try_seek(t)
    }
}
struct Device {
    mixer: rodio::mixer::Mixer,
    _hold: std::sync::mpsc::Sender<()>,
}
impl Device {
    fn open() -> Result<Self, String> {
        let (ready, rx) = std::sync::mpsc::channel();
        let (hold, closed) = std::sync::mpsc::channel();
        std::thread::spawn(move || match OutputStreamBuilder::open_default_stream() {
            Ok(stream) => {
                let _ = ready.send(Ok(stream.mixer().clone()));
                let _ = closed.recv();
            }
            Err(e) => {
                let _ = ready.send(Err(e.to_string()));
            }
        });
        Ok(Self {
            mixer: rx.recv().map_err(|e| e.to_string())??,
            _hold: hold,
        })
    }
}
struct Player {
    failed: Arc<std::sync::atomic::AtomicBool>,
    sink: Sink,
    _stream: Device,
    meter: Arc<Meter>,
    fft: Arc<dyn rustfft::Fft<f32>>,
    id: i64,
    rate: u32,
}
type Output = Mutex<Option<Player>>;
#[derive(serde::Serialize)]
struct Status {
    failed: bool,
    id: i64,
    position: f64,
    paused: bool,
    ended: bool,
    bands: Vec<f32>,
    trace: Vec<f32>,
}
#[tauri::command]
async fn play(
    store: State<'_, Store>,
    output: State<'_, Output>,
    id: i64,
    volume: f32,
) -> Result<(), String> {
    let file = File::open(resolve(&store, id)?).map_err(|e| e.to_string())?;
    let source = Decoder::try_from(file).map_err(|e| format!("Cannot decode this track: {e}"))?;
    start_source(&output, id, volume, source, None)
}
fn start_source(
    output: &Output,
    id: i64,
    volume: f32,
    source: impl Source + Send + 'static,
    ticket: Option<usize>,
) -> Result<(), String> {
    use std::sync::atomic::Ordering::SeqCst;
    let guard = output.lock().unwrap();
    if let Some(ticket) = ticket {
        if studio::GENERATION.load(SeqCst) != ticket {
            return Ok(());
        }
    } else {
        studio::GENERATION.fetch_add(1, SeqCst);
    }
    play_source(guard, id, volume, source)
}
fn play_source(
    mut guard: std::sync::MutexGuard<'_, Option<Player>>,
    id: i64,
    volume: f32,
    source: impl Source + Send + 'static,
) -> Result<(), String> {
    let stream = if let Some(old) = guard.take() {
        old.sink.stop();
        old._stream
    } else {
        Device::open()?
    };
    let sink = Sink::connect_new(&stream.mixer);
    let meter = Arc::new(Meter {
        pos: AtomicUsize::new(0),
        buf: std::array::from_fn(|_| AtomicU32::new(0)),
    });
    let rate = source.sample_rate();
    sink.set_volume(volume.clamp(0., 1.));
    let buffered = buffer::Buffered::new(source);
    let failed = buffered.failed.clone();
    sink.append(Tap {
        inner: buffered,
        meter: meter.clone(),
        ch: 0,
    });
    *guard = Some(Player {
        failed,
        sink,
        _stream: stream,
        meter,
        fft: FftPlanner::new().plan_fft_forward(N),
        id,
        rate,
    });
    Ok(())
}
#[tauri::command]
async fn control(output: State<'_, Output>, action: String, value: f64) -> Result<(), String> {
    let guard = output.lock().unwrap();
    let p = guard.as_ref().ok_or("Select a track first")?;
    if p.id == 0 {
        return Ok(());
    }
    match action.as_str() {
        "volume" => p.sink.set_volume(value.clamp(0., 1.) as f32),
        "seek" => p
            .sink
            .try_seek(Duration::try_from_secs_f64(value).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?,
        "pause" => p.sink.pause(),
        "resume" => p.sink.play(),
        "stop" => p.sink.stop(),
        _ => return Err("Unknown action".into()),
    }
    Ok(())
}
#[tauri::command]
fn status(output: State<Output>) -> Option<Status> {
    let guard = output.try_lock().ok()?;
    let p = guard.as_ref()?;
    let pos = p.meter.pos.load(Relaxed);
    let mut buf: Vec<_> = (0..N)
        .map(|i| {
            let x = f32::from_bits(p.meter.buf[(pos + i) % N].load(Relaxed));
            Complex::new(
                x * (std::f32::consts::PI * i as f32 / N as f32).sin().powi(2),
                0.,
            )
        })
        .collect();
    p.fft.process(&mut buf);
    let mut bands = vec![0f32; 32];
    for (i, b) in buf.iter().enumerate().take(N / 2).skip(1) {
        let hz = i as f32 * p.rate as f32 / N as f32;
        let bin = ((hz / 30.).log2() * 3.4) as usize;
        if bin < 32 {
            bands[bin] = bands[bin].max((b.norm() * 0.1).ln_1p() / 3.5).min(1.)
        }
    }
    Some(Status {
        id: p.id,
        position: p.sink.get_pos().as_secs_f64(),
        paused: p.sink.is_paused(),
        ended: p.sink.empty(),
        failed: p.failed.load(std::sync::atomic::Ordering::Acquire),
        trace: (0..256)
            .map(|i| f32::from_bits(p.meter.buf[(pos + i * 8) % N].load(Relaxed)))
            .collect(),
        bands,
    })
}
#[tauri::command]
async fn details(store: State<'_, Store>, id: i64) -> Result<(Vec<f32>, Option<String>), String> {
    let path = resolve(&store, id)?;
    tauri::async_runtime::spawn_blocking(move || {
        let art = lofty::read_from_path(&path).ok().and_then(|f| {
            let pic = f
                .primary_tag()
                .or_else(|| f.first_tag())?
                .pictures()
                .first()?;
            let mime = pic.mime_type()?.as_str();
            if !matches!(mime, "image/jpeg" | "image/png" | "image/webp")
                || pic.data().len() > 8_000_000
            {
                return None;
            }
            Some(format!(
                "data:{mime};base64,{}",
                base64::engine::general_purpose::STANDARD.encode(pic.data())
            ))
        });
        let decoder = Decoder::try_from(File::open(path).map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        let count = (decoder
            .total_duration()
            .unwrap_or(Duration::from_secs(180))
            .as_secs_f64()
            * decoder.sample_rate() as f64
            * decoder.channels() as f64) as usize;
        let mut peaks = vec![0f32; 360];
        for (i, x) in decoder.enumerate() {
            let j = (i * 360 / count.max(1)).min(359);
            peaks[j] = peaks[j].max(x.abs());
        }
        Ok((peaks, art))
    })
    .await
    .map_err(|e| e.to_string())?
}
fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            app.manage(Mutex::new(catalog::Catalog::open(
                app.path().app_data_dir()?,
            )?));
            Ok(())
        })
        .manage(Output::default())
        .manage(perform::Stage::default())
        .invoke_handler(tauri::generate_handler![
            remote::spotify_open,
            remote::remote,
            remote::remote_ticket,
            remote::remote_play,
            remote::remote_stop,
            bridge::bridge_ports,
            bridge::bridge_connect,
            bridge::bridge_send,
            bridge::bridge_status,
            bridge::open_dj,
            perform::deck,
            perform::mix,
            perform::midi,
            perform::strike,
            perform::chime,
            perform::crate_export,
            perform::reset_stage,
            perform::live,
            studio::studio,
            ensemble::ensemble_save,
            studio::studio_default,
            studio::studio_stop,
            studio::studio_ticket,
            studio::waveform,
            catalog::library,
            play,
            control,
            status,
            details
        ])
        .run(tauri::generate_context!())
        .expect("Raga failed to start");
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn render_decode_seek_and_meter() {
        let dir = std::env::temp_dir().join(format!("raga-render-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = demo::render(&dir, 0).unwrap();
        let mut d = Decoder::try_from(File::open(&path).unwrap()).unwrap();
        assert_eq!(d.sample_rate(), 44100);
        assert!(d.total_duration().unwrap().as_secs() > 120);
        d.try_seek(Duration::from_secs(5)).unwrap();
        let meter = Arc::new(Meter {
            pos: AtomicUsize::new(0),
            buf: std::array::from_fn(|_| AtomicU32::new(0)),
        });
        let tap = Tap {
            inner: d,
            meter: meter.clone(),
            ch: 0,
        };
        assert_eq!(tap.take(N).count(), N);
        assert_eq!(meter.pos.load(Relaxed), N);
        assert!(meter
            .buf
            .iter()
            .any(|x| f32::from_bits(x.load(Relaxed)).abs() > 0.05));
        std::fs::remove_dir_all(dir).unwrap();
    }
    #[test]
    #[ignore = "requires a physical output device"]
    fn native_output() {
        let device = Device::open().unwrap();
        let sink = Sink::connect_new(&device.mixer);
        sink.set_volume(0.);
        sink.append(rodio::source::SineWave::new(220.).take_duration(Duration::from_secs(3)));
        std::thread::sleep(Duration::from_millis(350));
        assert!(sink.get_pos() > Duration::ZERO);
        sink.pause();
        assert!(sink.is_paused());
        sink.play();
        assert!(!sink.is_paused());
        sink.stop();
    }
}
