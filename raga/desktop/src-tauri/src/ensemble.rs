use std::fs::File;
use tauri::ipc::{InvokeBody, Request};
use tauri_plugin_dialog::DialogExt;

fn write_loop<W: std::io::Write + std::io::Seek>(out: W, bytes: &[u8]) -> Result<(), String> {
    let spec = hound::WavSpec {
        channels: 2,
        sample_rate: 44100,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut wav = hound::WavWriter::new(out, spec).map_err(|e| e.to_string())?;
    for pair in bytes.as_chunks::<2>().0 {
        wav.write_sample(i16::from_le_bytes(*pair))
            .map_err(|e| e.to_string())?;
    }
    wav.finalize().map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn ensemble_save(app: tauri::AppHandle, request: Request<'_>) -> Result<String, String> {
    let InvokeBody::Raw(bytes) = request.body() else {
        return Err("Expected stereo audio".into());
    };
    // 64 bars at 70 BPM plus a final held note and its release.
    if bytes.is_empty() || bytes.len() > 44100 * 4 * 225 || !bytes.len().is_multiple_of(4) {
        return Err("Invalid audio length".into());
    }
    let Some(file) = app
        .dialog()
        .file()
        .add_filter("Wave", &["wav"])
        .set_file_name("Ensemble.wav")
        .blocking_save_file()
    else {
        return Ok("Export cancelled".into());
    };
    let path = file.into_path().map_err(|e| e.to_string())?;
    let out = File::create_new(path).map_err(|e| format!("Choose a new filename. {e}"))?;
    write_loop(std::io::BufWriter::new(out), bytes)?;
    Ok("Saved as WAV".into())
}

#[test]
fn stereo_loop_round_trip() {
    let mut data = std::io::Cursor::new(Vec::new());
    write_loop(&mut data, &[1, 0, 255, 255, 0, 128, 255, 127]).unwrap();
    data.set_position(0);
    let mut r = hound::WavReader::new(data).unwrap();
    assert_eq!((r.spec().channels, r.spec().sample_rate), (2, 44100));
    assert_eq!(
        r.samples::<i16>().map(Result::unwrap).collect::<Vec<_>>(),
        [1, -1, -32768, 32767]
    );
}

// Files are user-selected. Project data never contains paths or captured audio.
const MAX_PROJECT: u64 = 6 * 1024 * 1024;
#[tauri::command]
pub async fn producer_project(
    app: tauri::AppHandle,
    data: Option<String>,
) -> Result<Option<String>, String> {
    use std::io::{Read, Write};
    let picker = app.dialog().file().add_filter("Raga project", &["raga"]);
    if let Some(score) = data {
        if score.len() as u64 > MAX_PROJECT {
            return Err("Project too large.".into());
        }
        let Some(file) = picker.set_file_name("Song.raga").blocking_save_file() else {
            return Ok(None);
        };
        let path = file
            .into_path()
            .map_err(|_| "Unsupported path")?
            .with_extension("raga");
        File::create_new(path)
            .and_then(|mut f| f.write_all(score.as_bytes()))
            .map_err(|_| "Could not save project. Choose a new filename.")?;
        return Ok(Some("Project saved".into()));
    }
    let Some(file) = picker.blocking_pick_file() else {
        return Ok(None);
    };
    let path = file.into_path().map_err(|_| "Unsupported path")?;
    if !path.is_file()
        || !path
            .extension()
            .is_some_and(|x| x.eq_ignore_ascii_case("raga"))
    {
        return Err("Choose a .raga project.".into());
    }
    let mut text = String::new();
    File::open(path)
        .and_then(|f| f.take(MAX_PROJECT + 1).read_to_string(&mut text))
        .map_err(|_| "Cannot read this project.")?;
    if text.len() as u64 > MAX_PROJECT {
        return Err("Project too large.".into());
    }
    Ok(Some(text))
}
