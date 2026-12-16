//! Offline stereo sampler and pattern engine. All timing uses absolute sample offsets.
use serde::{Deserialize, Serialize};
use std::{
    f32::consts::TAU,
    io::{Seek, Write},
};

pub mod garden;
pub const RATE: u32 = 44100;
type Frame = [f32; 2];
#[derive(Serialize, Deserialize, Clone, Copy)]
pub enum Voice {
    Sine,
    Triangle,
    Saw,
    Square,
    Sample(usize),
}
#[derive(Serialize, Deserialize, Clone)]
pub struct Pad {
    pub voice: Voice,
    pub gain: f32,
    pub pan: f32,
    pub attack: f32,
    pub release: f32,
    pub cutoff: f32,
    pub drive: f32,
    pub delay: f32,
    pub reverb: f32,
    pub reverse: bool,
    pub trim: [f32; 2],
    pub stretch: f32,
    pub normalize: bool,
}
impl Default for Pad {
    fn default() -> Self {
        Self {
            voice: Voice::Sine,
            gain: 0.4,
            pan: 0.,
            attack: 0.004,
            release: 0.1,
            cutoff: 16000.,
            drive: 0.,
            delay: 0.,
            reverb: 0.,
            reverse: false,
            trim: [0., 1.],
            stretch: 1.,
            normalize: false,
        }
    }
}
#[derive(Serialize, Deserialize, Clone)]
pub struct Hit {
    pub track: u8,
    pub pad: usize,
    pub step: u8,
    pub note: u8,
    pub length: f32,
    pub velocity: f32,
    pub probability: f32,
    pub offset: f32,
}
#[derive(Serialize, Deserialize, Clone)]
pub struct Pattern {
    pub steps: u8,
    pub hits: Vec<Hit>,
}
#[derive(Serialize, Deserialize, Clone)]
pub struct Project {
    pub name: String,
    pub bpm: u16,
    pub swing: f32,
    pub seed: u32,
    pub pads: Vec<Pad>,
    pub patterns: Vec<Pattern>,
    pub arrangement: Vec<usize>,
}
pub struct Sample {
    pub rate: u32,
    pub mono: Vec<f32>,
}
pub(crate) fn random(seed: &mut u32) -> f32 {
    *seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
    (*seed >> 8) as f32 / 16777216.
}
fn osc(voice: Voice, phase: f32) -> f32 {
    let p = phase.fract();
    match voice {
        Voice::Sine => (TAU * p).sin(),
        Voice::Triangle => 1. - 4. * (p - 0.5).abs(),
        Voice::Saw => 2. * p - 1.,
        Voice::Square => {
            if p < 0.5 {
                1.
            } else {
                -1.
            }
        }
        Voice::Sample(_) => unreachable!(),
    }
}
fn valid(v: f32, min: f32, max: f32) -> bool {
    (min..=max).contains(&v)
}
impl Project {
    pub fn render(&self, samples: &[Sample]) -> Result<Vec<Frame>, String> {
        if !(30..=300).contains(&self.bpm)
            || !valid(self.swing, 0., 0.45)
            || self.pads.len() > 16
            || self.arrangement.is_empty()
        {
            return Err("Invalid tempo, swing, pad count or arrangement".into());
        }
        let step = RATE as f64 * 15. / self.bpm as f64;
        let mut total = 0u32;
        let mut cost = 0.;
        for &idx in &self.arrangement {
            let p = self.patterns.get(idx).ok_or("Missing pattern")?;
            if !matches!(p.steps, 16 | 32 | 64) {
                return Err("Unsupported pattern length".into());
            }
            total += p.steps as u32;
            if total as f64 * step > RATE as f64 * 600. {
                return Err("Render exceeds ten minutes".into());
            }
            for h in &p.hits {
                let pad = self.pads.get(h.pad).ok_or("Missing pad")?;
                if h.track >= 8
                    || h.step >= p.steps
                    || h.note > 127
                    || !valid(h.length, 0.01, 64.)
                    || !valid(h.offset, -0.5, 0.5)
                    || !valid(h.probability, 0., 1.)
                    || !valid(h.velocity, 0., 1.)
                {
                    return Err("Invalid step".into());
                }
                cost += h.length as f64 * step + pad.release as f64 * RATE as f64;
            }
        }
        let mut gains = vec![];
        for pad in &self.pads {
            if !valid(pad.trim[0], 0., 1.)
                || !valid(pad.trim[1], pad.trim[0], 1.)
                || !valid(pad.pan, -1., 1.)
                || !valid(pad.gain, 0., 2.)
                || !valid(pad.stretch, 0.125, 16.)
                || !valid(pad.attack, 0., 8.)
                || !valid(pad.release, 0., 10.)
                || !valid(pad.cutoff, 20., 20000.)
                || !valid(pad.drive, 0., 10.)
                || !valid(pad.delay, 0., 1.)
                || !valid(pad.reverb, 0., 1.)
            {
                return Err("Invalid pad setting".into());
            }
            let mut gain = pad.gain;
            if let Voice::Sample(i) = pad.voice {
                let s = samples.get(i).ok_or("Missing sample")?;
                if s.mono.is_empty() || s.rate == 0 || !s.mono.iter().all(|v| v.is_finite()) {
                    return Err("Invalid sample".into());
                }
                if pad.normalize {
                    gain /= s.mono.iter().map(|x| x.abs()).fold(0.001, f32::max)
                }
            }
            gains.push(gain);
        }
        let len = (step * total as f64).round() as usize;
        if cost > len as f64 * 64. {
            return Err("Arrangement exceeds voice budget".into());
        }
        let mut mix = vec![[0.; 2]; len];
        let mut delay = mix.clone();
        let mut room = mix.clone();
        let mut seed = self.seed;
        let mut base = 0;
        for &idx in &self.arrangement {
            let pattern = &self.patterns[idx];
            for hit in &pattern.hits {
                if random(&mut seed) >= hit.probability {
                    continue;
                }
                let pos = base + hit.step as usize;
                let offset = hit.offset + if pos % 2 == 1 { self.swing } else { 0. };
                let start = ((pos as f64 + offset as f64) * step).round() as usize;
                let pad = &self.pads[hit.pad];
                let pitch = 2f32.powf((hit.note as f32 - 60.) / 12.);
                let freq = 261.62555 * pitch;
                let gate = step as f32 * hit.length / RATE as f32;
                let env = (gate + pad.release) * RATE as f32;
                let gain = hit.velocity * gains[hit.pad];
                let angle = (1. + pad.pan) * TAU / 8.;
                let pan = [gain * angle.cos(), gain * angle.sin()];
                let alpha = 1. - (-TAU * pad.cutoff / RATE as f32).exp();
                let mut low = 0.;
                for i in start..len.min(start + env as usize) {
                    let t = (i - start) as f32 / RATE as f32;
                    let x = match pad.voice {
                        Voice::Sample(index) => {
                            let s = &samples[index];
                            let n = s.mono.len() as f32;
                            let a = (pad.trim[0] * n) as usize;
                            let b = ((pad.trim[1] * n) as usize).min(s.mono.len());
                            let cursor = t * s.rate as f32 * pitch / pad.stretch;
                            let j = cursor as usize;
                            if j >= b.saturating_sub(a) {
                                break;
                            }
                            let get =
                                |k: usize| s.mono[if pad.reverse { b - 1 - k } else { a + k }];
                            let v = get(j);
                            v + (get((j + 1).min(b - a - 1)) - v) * cursor.fract()
                        }
                        v => osc(v, t * freq),
                    };
                    let level = (t / pad.attack.max(0.0001)).min(1.)
                        * (1. - (t - gate).max(0.) / pad.release.max(0.0001)).max(0.);
                    low += alpha * (x - low);
                    let value = if pad.drive > 0. {
                        (low * (1. + pad.drive)).tanh()
                    } else {
                        low
                    };
                    for c in 0..2 {
                        let y = value * level * pan[c];
                        mix[i][c] += y;
                        delay[i][c] += y * pad.delay;
                        room[i][c] += y * pad.reverb;
                    }
                }
            }
            base += pattern.steps as usize;
        }
        let echo = (step * 3.).round() as usize;
        let mut combs = [1493, 1601, 1867, 1999, 2143, 2341].map(|n| vec![0f32; n]);
        for i in 0..len {
            for c in 0..2 {
                if i >= echo {
                    let y = delay[i - echo][1 - c];
                    delay[i][c] += y * 0.43;
                    mix[i][c] += y;
                    room[i][c] += y * 0.24;
                }
            }
            for (k, comb) in combs.iter_mut().enumerate() {
                let j = i % comb.len();
                let old = comb[j];
                comb[j] = room[i][k % 2] + old * 0.81;
                mix[i][1 - k % 2] += old * 0.19;
            }
            let fade = ((len - i) as f32 / (RATE as f32 * 1.5)).min(1.);
            for x in &mut mix[i] {
                *x = (*x * 1.32).tanh() * 0.94 * fade
            }
        }
        Ok(mix)
    }
}
pub fn wav(out: impl Write + Seek, frames: &[Frame]) -> Result<(), hound::Error> {
    let mut w = hound::WavWriter::new(
        out,
        hound::WavSpec {
            channels: 2,
            sample_rate: RATE,
            bits_per_sample: 16,
            sample_format: hound::SampleFormat::Int,
        },
    )?;
    for x in frames.iter().flatten() {
        w.write_sample((x.clamp(-1., 1.) * 32767.).round() as i16)?
    }
    w.finalize()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn arrangement_round_trip_is_deterministic() {
        let mut project = garden::project();
        project.arrangement = vec![3];
        let samples = garden::sounds();
        let frames = project.render(&samples).unwrap();
        assert_eq!(
            frames.len(),
            (RATE as f64 * 60. * 16. / 122.).round() as usize
        );
        assert!(frames.iter().any(|f| (f[0] - f[1]).abs() > 0.05));
        assert!(frames.iter().flatten().all(|v| v.abs() <= 0.94));
        let restored: Project =
            serde_json::from_str(&serde_json::to_string(&project).unwrap()).unwrap();
        assert_eq!(frames, restored.render(&samples).unwrap());
    }
    #[test]
    fn reject_missing_media_and_out_of_range_edits() {
        let mut project = garden::project();
        assert!(project.render(&[]).is_err());
        project.patterns[0].hits[0].step = 64;
        assert!(project.render(&garden::sounds()).is_err());
        project.arrangement = vec![usize::MAX];
        assert!(project.render(&[]).is_err());
    }
    #[test]
    fn muted_steps_and_stereo_export() {
        let mut project = garden::project();
        project.arrangement = vec![0];
        for hit in &mut project.patterns[0].hits {
            hit.probability = 0.
        }
        let frames = project.render(&garden::sounds()).unwrap();
        assert!(frames.iter().all(|v| v == &[0., 0.]));
        let mut out = std::io::Cursor::new(Vec::new());
        wav(&mut out, &frames).unwrap();
        out.set_position(0);
        let reader = hound::WavReader::new(out).unwrap();
        assert_eq!(reader.spec().channels, 2);
        assert_eq!(reader.duration() as usize, frames.len());
    }
}
