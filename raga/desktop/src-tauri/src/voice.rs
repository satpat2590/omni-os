//! Short, opt-in microphone takes. Only pitch and level leave the input worker.
use rodio::cpal::{
    self,
    traits::{DeviceTrait, HostTrait, StreamTrait},
    FromSample, Sample, SampleFormat, SizedSample,
};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering::Relaxed},
        mpsc::{sync_channel, SyncSender},
        Arc, Mutex,
    },
    time::{Duration, Instant},
};
use tauri::{ipc::Channel, State};

#[derive(Default)]
pub struct Input(Mutex<Option<(String, Arc<AtomicBool>)>>);
enum Block {
    Samples(Vec<f32>),
    Failed,
}

#[tauri::command]
pub fn stop_voice(input: State<Input>, id: String) {
    let guard = input.0.lock().unwrap();
    if let Some((_, cancelled)) = guard.as_ref().filter(|(session, _)| *session == id) {
        cancelled.store(true, Relaxed);
    }
}

#[tauri::command]
pub async fn listen_voice(
    input: State<'_, Input>,
    id: String,
    meter: Channel<(u8, f32)>,
) -> Result<Vec<u8>, String> {
    let (tx, rx) = sync_channel(25);
    let cancelled = Arc::new(AtomicBool::new(false));
    {
        let mut guard = input.0.lock().unwrap();
        if guard.is_some() {
            return Err("A microphone take is already running.".into());
        }
        *guard = Some((id, cancelled.clone()));
    }
    let result = tauri::async_runtime::spawn_blocking(move || {
        if cancelled.load(Relaxed) {
            return Ok(Vec::new());
        }
        let device = cpal::default_host()
            .default_input_device()
            .ok_or("No default microphone found.")?;
        let config = device
            .default_input_config()
            .map_err(|_| "Check your default microphone and microphone permission.")?;
        let rate = config.sample_rate().0 as usize;
        if !(8000..=384000).contains(&rate) || config.channels() == 0 {
            return Err("Unsupported microphone configuration.".into());
        }
        let stride = (rate / 10000).max(1);
        let hz = rate as f32 / stride as f32;
        let hop = (hz / 50.).round() as usize;
        let stream = match config.sample_format() {
            SampleFormat::F32 => stream::<f32>,
            SampleFormat::I16 => stream::<i16>,
            SampleFormat::I32 => stream::<i32>,
            SampleFormat::U16 => stream::<u16>,
            _ => return Err("Unsupported microphone format.".into()),
        }(&device, &config.config(), stride, hop, tx)?;
        if cancelled.load(Relaxed) {
            return Ok(Vec::new());
        }
        stream
            .play()
            .map_err(|_| "Microphone unavailable. Allow access in system privacy settings.")?;
        let start = Instant::now();
        let mut window = vec![0.; hop * 3];
        let mut frames = Vec::new();
        while !cancelled.load(Relaxed)
            && start.elapsed() < Duration::from_secs(16)
            && frames.len() < 750
        {
            match rx.recv_timeout(Duration::from_secs(2)) {
                Ok(Block::Samples(block)) => {
                    window.rotate_left(hop);
                    window[hop * 2..].copy_from_slice(&block);
                    let (key, level) = detect(&window, hz);
                    frames.push(key);
                    if frames.len() % 3 == 1 && meter.send((key, level)).is_err() {
                        break;
                    }
                }
                _ => {
                    return Err(
                        "Microphone interrupted. Check your input and privacy settings.".into(),
                    )
                }
            }
        }
        Ok(frames)
    })
    .await;
    *input.0.lock().unwrap() = None;
    result.map_err(|_| "Microphone worker stopped.")?
}

// Average groups of samples before decimation. Keep pitch analysis and IPC off the audio thread.
fn stream<T: SizedSample>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    stride: usize,
    hop: usize,
    tx: SyncSender<Block>,
) -> Result<cpal::Stream, String>
where
    f32: FromSample<T>,
{
    let errors = tx.clone();
    let channels = config.channels as usize;
    let (mut sum, mut count) = (0., 0);
    let mut block = Vec::with_capacity(hop);
    let mut overrun = false;
    device
        .build_input_stream(
            config,
            move |samples: &[T], _| {
                if overrun {
                    let _ = tx.try_send(Block::Failed);
                    return;
                }
                for sample in samples.iter().step_by(channels) {
                    sum += f32::from_sample(*sample);
                    count += 1;
                    if count == stride {
                        block.push(sum / stride as f32);
                        (sum, count) = (0., 0);
                    }
                    if block.len() == hop {
                        let full = std::mem::replace(&mut block, Vec::with_capacity(hop));
                        if tx.try_send(Block::Samples(full)).is_err() {
                            overrun = true;
                            return;
                        }
                    }
                }
            },
            move |_| {
                let _ = errors.try_send(Block::Failed);
            },
            None,
        )
        .map_err(|_| {
            "Cannot open the microphone. Allow microphone access in system privacy settings.".into()
        })
}

// YIN cumulative mean normalized difference. Select the first strong periodic minimum
// so a harmonic-rich voice is not routinely assigned to its lower octave.
fn detect(x: &[f32], rate: f32) -> (u8, f32) {
    let rms = (x.iter().map(|v| v * v).sum::<f32>() / x.len() as f32).sqrt();
    if !rms.is_finite() || rms < 0.007 {
        return (0, 0.);
    }
    let level = (rms * 6.).min(1.);
    let max = (rate / 65.).ceil() as usize;
    let mut diff = vec![1.; max + 2];
    let mut sum = 0.;
    for lag in 1..=max + 1 {
        let d = x[..x.len() - max - 1]
            .iter()
            .zip(&x[lag..])
            .map(|(a, b)| (a - b) * (a - b))
            .sum::<f32>();
        sum += d;
        diff[lag] = d * lag as f32 / sum.max(f32::EPSILON);
        let j = lag - 1;
        if j >= (rate / 1100.) as usize
            && diff[j] < 0.16
            && diff[j] <= diff[j - 1]
            && diff[j] < diff[lag]
        {
            let offset = 0.5 * (diff[j - 1] - diff[lag]) / (diff[j - 1] + diff[lag] - 2. * diff[j]);
            let key = (69. + 12. * (rate / (j as f32 + offset) / 440.).log2()).round() as u8;
            if (36..=84).contains(&key) {
                return (key, level);
            }
        }
    }
    (0, level)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn identifies_periodic_input_and_rejects_silence_and_noise() {
        for rate in [8000., 11025., 12000.] {
            let mut x = vec![0.; (rate * 0.06) as usize];
            assert_eq!(detect(&x, rate).0, 0);
            let mut state = 7u32;
            for v in &mut x {
                state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                *v = state as f32 / u32::MAX as f32 - 0.5;
            }
            assert_eq!(detect(&x, rate).0, 0);
            for (i, v) in x.iter_mut().enumerate() {
                let phase = i as f32 * std::f32::consts::TAU * 220. / rate;
                *v = 0.14 * phase.sin() + 0.1 * (phase * 2.).sin();
            }
            assert_eq!(detect(&x, rate).0, 57);
        }
    }
}
