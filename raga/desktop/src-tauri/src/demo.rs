//! Original procedural recordings. Render once into the application cache.
use std::{f32::consts::TAU, path::Path};
pub const SONGS: [(&str, u32); 3] = [
    ("Glass Garden", 122),
    ("Amber Current", 108),
    ("After the Rain", 94),
];
pub fn sample(t: f32, k: usize) -> f32 {
    let beat = t * SONGS[k].1 as f32 / 60.;
    let bar = beat / 4.;
    let p = beat.fract();
    let kick = (TAU * (27. * p + 1.8 * (1. - (-25. * p).exp()))).sin() * (-8. * p).exp();
    let seed = (t * 44100.) as u32;
    let noise = (seed
        .wrapping_mul(2654435769)
        .rotate_left(13)
        .wrapping_mul(1234567) as i32) as f32
        / 2147483648.;
    let hat = noise * (-35. * (p - 0.5).abs()).exp();
    let root = [146.832, 174.614, 130.813][k];
    let chord = [1., 0.75, 0.8, 0.89][(bar as usize / 2) % 4];
    let bass = (TAU * root * chord * 0.5 * t).sin() * (1. - (-10. * p).exp()) * (-1.9 * p).exp();
    let mut bell = 0.;
    for j in 0..5 {
        let b = beat * 2. - j as f32 * 0.75;
        if b < 0. {
            continue;
        }
        let n = b.floor() as usize;
        let octave = if n.is_multiple_of(5) { 2. } else { 1. };
        let f =
            root * octave * [2., 3., 2.375, 4., 3., 2.667, 3.56, 2.375][(n * 3 + n / 13 + k) % 8];
        let age = b.fract();
        let x = TAU * f * age * 30. / SONGS[k].1 as f32;
        bell += (x.sin() + 0.24 * (x * 2.005).sin())
            * (1. - (-80. * age).exp())
            * (-3. * age).exp()
            * 0.54f32.powi(j);
    }
    let groove = if (bar as usize) % 16 == 12 { 0. } else { 1. };
    (0.19 * bell + 0.24 * bass + groove * (0.38 * kick + 0.11 * hat))
        * ((64. - bar) * 2.).clamp(0., 1.)
        * (t * 4.).min(1.)
}
pub fn render(dir: &Path, k: usize) -> Result<std::path::PathBuf, String> {
    let path = dir.join(format!("original-{k}-v1.wav"));
    if path.is_file() {
        return Ok(path);
    }
    let tmp = path.with_extension("part");
    let spec = hound::WavSpec {
        channels: 1,
        sample_rate: 44100,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::create(&tmp, spec).map_err(|e| e.to_string())?;
    for i in 0..(44100 * 256 * 60 / SONGS[k].1) {
        writer
            .write_sample((sample(i as f32 / 44100., k) * 31000.) as i16)
            .map_err(|e| e.to_string())?;
    }
    writer.finalize().map_err(|e| e.to_string())?;
    std::fs::rename(tmp, &path).map_err(|e| e.to_string())?;
    Ok(path)
}
