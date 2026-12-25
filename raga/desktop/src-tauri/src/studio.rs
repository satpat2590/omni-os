use super::*;
use raga_engine::{garden, Pad, Project, Sample, Voice, RATE};
use std::sync::atomic::Ordering::SeqCst;
use tauri_plugin_dialog::DialogExt;

pub static GENERATION: AtomicUsize = AtomicUsize::new(0);
static RENDER: Mutex<()> = Mutex::new(());

#[tauri::command]
pub fn studio_default() -> Project {
    let mut p = garden::project();
    p.pads.resize(16, Pad::default());
    p
}

#[tauri::command]
pub fn studio_stop(output: State<Output>) {
    let mut guard = output.lock().unwrap();
    GENERATION.fetch_add(1, SeqCst);
    if let Some(player) = guard.as_mut().filter(|p| p.id == 0) {
        player.sink.stop();
    }
}

fn decode(file: File) -> Result<Sample, String> {
    let mut d = Decoder::try_from(file).map_err(|e| e.to_string())?;
    let rate = d.sample_rate();
    let channels = d.channels();
    if !(8000..=192000).contains(&rate) || !(1..=8).contains(&channels) {
        return Err("Unsupported sample format".into());
    }
    let mut mono = Vec::new();
    for _ in 0..(rate * 30).min(1_440_000) {
        let Some(mut v) = d.next() else { break };
        for _ in 1..channels {
            v += d.next().unwrap_or_default()
        }
        mono.push(v / channels as f32);
    }
    if mono.is_empty() {
        return Err("Empty sample".into());
    }
    Ok(Sample { rate, mono })
}

#[tauri::command]
pub async fn waveform(
    store: State<'_, Store>,
    index: usize,
    track: Option<i64>,
) -> Result<Vec<f32>, String> {
    let path = track.map(|id| resolve(&store, id)).transpose()?;
    tauri::async_runtime::spawn_blocking(move || {
        let sample = if let Some(path) = path {
            decode(File::open(path).map_err(|e| e.to_string())?)?
        } else {
            garden::sounds()
                .into_iter()
                .nth(index)
                .ok_or("Missing sound")?
        };
        Ok(sample
            .mono
            .chunks(sample.mono.len().div_ceil(256))
            .map(|chunk| chunk.iter().map(|v| v.abs()).fold(0., f32::max))
            .collect())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub fn studio_ticket() -> usize {
    GENERATION.fetch_add(1, SeqCst) + 1
}
// The engine validates every pad in its input. Detach unused file references
// from this render only, retaining pad indices and the editor's original bank.
fn project_for_render(mut project: Project) -> Project {
    let mut used = vec![false; project.pads.len()];
    for pattern in project
        .arrangement
        .iter()
        .filter_map(|&i| project.patterns.get(i))
    {
        for hit in &pattern.hits {
            if let Some(slot) = used.get_mut(hit.pad) {
                *slot = true;
            }
        }
    }
    for (pad, active) in project.pads.iter_mut().zip(used) {
        if !active && matches!(pad.voice, Voice::Sample(6..)) {
            pad.voice = Voice::Sine;
        }
    }
    project
}

#[tauri::command]
pub async fn studio(
    app: tauri::AppHandle,
    store: State<'_, Store>,
    output: State<'_, Output>,
    project: Project,
    tracks: [Option<i64>; 16],
    ticket: Option<usize>,
    volume: f32,
) -> Result<String, String> {
    let export = ticket.is_none();
    let ticket = ticket.unwrap_or_default();
    let destination = if export {
        let Some(file) = app
            .dialog()
            .file()
            .add_filter("Wave", &["wav"])
            .set_file_name("Raga.wav")
            .blocking_save_file()
        else {
            return Ok("Export cancelled".into());
        };
        Some(file.into_path().map_err(|e| e.to_string())?)
    } else {
        None
    };
    let project = project_for_render(project);
    let mut paths = Vec::new();
    for (i, track) in tracks.iter().enumerate() {
        let used = project
            .pads
            .iter()
            .any(|p| matches!(p.voice, Voice::Sample(n) if n==6+i));
        paths.push(if used {
            Some(resolve(
                &store,
                track.ok_or("Reconnect the sample folder")?,
            )?)
        } else {
            None
        });
    }
    let frames = tauri::async_runtime::spawn_blocking(move || -> Result<_, String> {
        let _permit = RENDER.lock().map_err(|e| e.to_string())?;
        if !export && GENERATION.load(SeqCst) != ticket {
            return Ok(None);
        }
        let mut bank = garden::sounds();
        for path in paths {
            bank.push(match path {
                Some(path) => decode(File::open(path).map_err(|e| e.to_string())?)?,
                None => Sample {
                    rate: RATE,
                    mono: vec![],
                },
            })
        }
        let frames = project.render(&bank)?;
        if let Some(path) = destination {
            let out = File::create_new(path).map_err(|e| format!("Choose a new filename. {e}"))?;
            raga_engine::wav(std::io::BufWriter::new(out), &frames).map_err(|e| e.to_string())?;
            return Ok(None);
        }
        Ok(Some(frames.into_iter().flatten().collect::<Vec<_>>()))
    })
    .await
    .map_err(|e| e.to_string())??;
    if let Some(samples) = frames {
        start_source(
            &output,
            0,
            volume,
            rodio::buffer::SamplesBuffer::new(2, RATE, samples),
            Some(ticket),
        )?;
    }
    Ok(if export { "WAV saved" } else { "" }.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn disconnected_samples_only_block_patterns_that_play_them() {
        let mut project = studio_default();
        project.pads[15].voice = Voice::Sample(6);
        project.patterns[1].hits[0].pad = 15;
        project.arrangement = vec![0];
        let bank = garden::sounds();
        assert!(project_for_render(project.clone()).render(&bank).is_ok());
        project.arrangement.push(1);
        assert_eq!(
            project_for_render(project).render(&bank).unwrap_err(),
            "Missing sample"
        );
    }

    #[test]
    fn stale_render_cannot_replace_playback() {
        let ticket = studio_ticket();
        studio_ticket();
        let output = Output::default();
        start_source(
            &output,
            0,
            0.,
            rodio::buffer::SamplesBuffer::new(2, RATE, vec![0.; 100]),
            Some(ticket),
        )
        .unwrap();
        assert!(output.lock().unwrap().is_none());
    }
    #[test]
    fn local_stereo_downmix_and_pad_count() {
        assert_eq!(studio_default().pads.len(), 16);
        let path = std::env::temp_dir().join(format!("raga-pad-{}.wav", std::process::id()));
        raga_engine::wav(File::create_new(&path).unwrap(), &[[0.8, -0.4]; 1000]).unwrap();
        let s = decode(File::open(&path).unwrap()).unwrap();
        std::fs::remove_file(path).unwrap();
        assert_eq!(s.mono.len(), 1000);
        assert!((s.mono[0] - 0.2).abs() < 0.001);
    }
}
