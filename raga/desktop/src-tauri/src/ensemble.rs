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
    // Eight bars at the slowest Producer tempo (70 BPM) last just under 28 seconds.
    if bytes.is_empty() || bytes.len() > 44100 * 4 * 28 || !bytes.len().is_multiple_of(4) {
        return Err("Invalid loop length".into());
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
    Ok("Loop saved as WAV".into())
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
