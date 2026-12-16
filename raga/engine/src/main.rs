use raga_engine::{garden, wav, Project};
use std::{
    env,
    fs::{self, File},
    io::BufWriter,
    path::PathBuf,
};
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args_os().skip(1);
    let dir = PathBuf::from(
        args.next()
            .ok_or("Usage: raga-engine OUTPUT_DIRECTORY [PROJECT.json]")?,
    );
    fs::create_dir_all(&dir)?;
    let project: Project = if let Some(path) = args.next() {
        serde_json::from_slice(&fs::read(path)?)?
    } else {
        garden::project()
    };
    let samples = garden::sounds();
    let frames = project.render(&samples)?;
    let file = |name: &str| File::create_new(dir.join(name));
    serde_json::to_writer_pretty(file("project.json")?, &project)?;
    for (i, s) in samples.iter().enumerate() {
        let stereo: Vec<_> = s.mono.iter().map(|x| [*x, *x]).collect();
        wav(BufWriter::new(file(&format!("sample-{i}.wav"))?), &stereo)?;
    }
    wav(BufWriter::new(file("mix.wav")?), &frames)?;
    println!("Rendered {} frames for {}", frames.len(), project.name);
    Ok(())
}
