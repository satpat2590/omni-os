//! Glass Garden. Original synthetic percussion, resonant glass and filtered rain.
use super::*;
pub fn sounds() -> Vec<Sample> {
    let mut seed = 291;
    (0..6)
        .map(|k| {
            let mut air = 0.;
            let mut previous = 0.;
            let seconds = [0.55, 0.35, 0.19, 1.5, 0.3, 8.][k];
            let mono = (0..(seconds * RATE as f32) as usize)
                .map(|i| {
                    let t = i as f32 / RATE as f32;
                    let noise = random(&mut seed) * 2. - 1.;
                    air += 0.06 * (noise - air);
                    let bright = noise - previous;
                    previous = noise;
                    let sine = |hz: f32| (TAU * t * hz).sin();
                    let y = match k {
                        0 => {
                            ((TAU * (51. * t + 2.3 * (1. - (-45. * t).exp()))).sin()
                                * (-8. * t).exp()
                                + 0.14 * noise * (-260. * t).exp())
                                * 0.91
                        }
                        1 => {
                            ((0.65 * noise + 0.19 * sine(181.)) * (-19. * t).exp())
                                + if t < 0.027 { noise * 0.3 } else { 0. }
                        }
                        2 => bright * 0.48 * (-44. * t).exp(),
                        3 => {
                            let f = 261.62555;
                            0.43 * (sine(f)
                                + 0.6 * sine(f * 2.006)
                                + 0.3 * sine(f * 3.02) * (-5. * t).exp()
                                + 0.21 * sine(f * 5.43) * (-15. * t).exp())
                                * (-3. * t).exp()
                        }
                        4 => {
                            (sine(530.) + 0.55 * sine(817.) + noise * 0.4) * (-35. * t).exp() * 0.55
                        }
                        _ => air * (0.6 + 0.24 * sine(0.23)) + noise * 0.025,
                    };
                    y * ((seconds - t) * 30.).min(1.)
                })
                .collect();
            Sample { rate: RATE, mono }
        })
        .collect()
}
pub fn project() -> Project {
    let mut pads = vec![];
    for (i, gain) in [0.87, 0.39, 0.21, 0.44, 0.28, 0.34].into_iter().enumerate() {
        let mut p = Pad {
            voice: Voice::Sample(i),
            gain,
            attack: 0.0003,
            release: 0.08,
            ..Pad::default()
        };
        if i == 3 {
            p.delay = 0.42;
            p.reverb = 0.6;
            p.pan = -0.34;
            p.release = 0.42;
        }
        if i == 4 {
            p.delay = 0.24;
            p.pan = 0.42
        }
        if i == 2 {
            p.pan = -0.19
        }
        if i == 1 {
            p.reverb = 0.21
        }
        if i == 5 {
            p.attack = 0.6;
            p.release = 1.;
            p.cutoff = 6400.;
            p.reverb = 0.65
        }
        pads.push(p)
    }
    pads.push(Pad {
        voice: Voice::Sine,
        gain: 0.48,
        drive: 0.4,
        attack: 0.012,
        release: 0.075,
        ..Pad::default()
    });
    pads.push(Pad {
        voice: Voice::Triangle,
        gain: 0.108,
        attack: 0.45,
        release: 1.1,
        cutoff: 1050.,
        reverb: 0.74,
        pan: 0.23,
        ..Pad::default()
    });
    let mut reverse = pads[3].clone();
    reverse.reverse = true;
    reverse.pan = 0.38;
    reverse.gain = 0.33;
    pads.push(reverse);
    let mut patterns = vec![];
    for phrase in 0..23 {
        let mut hits = vec![];
        let mut add = |pad: usize, step: u8, note: u8, length: f32, velocity: f32| {
            let mut h = Hit {
                pad,
                step,
                note,
                length,
                velocity,
                track: pad.min(7) as u8,
                probability: 1.,
                offset: 0.,
            };
            if pad == 2 || pad == 4 {
                h.offset = if step.is_multiple_of(3) { -0.07 } else { 0.045 };
            }
            if pad == 4 {
                h.probability = 0.77
            }
            hits.push(h);
        };
        let dance = matches!(phrase,3..=9|13..=20);
        let chords = [
            (38, [53, 57, 60, 64]),
            (34, [53, 57, 62, 65]),
            (41, [57, 60, 64, 67]),
            (36, [55, 58, 62, 64]),
        ];
        let (root, chord) = chords[phrase % 4];
        if phrase % 3 != 1 || !dance {
            add(5, 0, 60, 54., 0.78)
        }
        for note in chord {
            add(7, 0, note, 27., 0.85);
            add(7, 31, note, 24., 0.76)
        }
        for bar in 0..4 {
            let b = bar * 16;
            if dance {
                for step in [0, 4, 8, 12] {
                    if !(bar == 3 && phrase % 4 == 1 && step == 12) {
                        add(0, b + step, 60, 3.3, 0.89)
                    }
                }
                for step in [4, 12] {
                    add(1, b + step, 60, 1.8, 0.74)
                }
                for step in [2, 6, 10, 14] {
                    add(2, b + step, 60, 1., if step == 6 { 0.63 } else { 0.89 })
                }
                for (s, n, l) in [
                    (2, root, 3.2),
                    (7, root + 12, 0.85),
                    (10, root, 3.1),
                    (15, root + 7, 0.78),
                ] {
                    add(6, b + s, n, l, 0.77)
                }
            }
            if matches!(phrase,2..=9|12..=21) {
                for s in [1, 3, 7, 11, 14] {
                    add(4, b + s, if s == 7 { 65 } else { 58 }, 1.1, 0.55)
                }
                if phrase >= 6 {
                    for s in [3, 9, 15] {
                        add(2, b + s, 65, 0.7, 0.42)
                    }
                }
            }
            if phrase != 10 && phrase != 22 {
                let notes = [74, 81, 77, 76, 72, 69, 67, 74];
                for (j, s) in [0, 3, 7, 10, 13].into_iter().enumerate() {
                    if (j + phrase + bar as usize).is_multiple_of(4) || (!dance && j % 2 == 1) {
                        continue;
                    }
                    let n = notes[(j + bar as usize * 2 + phrase / 4) % 8];
                    add(3, b + s, n, 2.2, if j == 0 { 0.95 } else { 0.61 });
                }
            }
            if bar % 2 == 1 {
                add(8, b + 3, 65, 11., 0.78)
            }
        }
        patterns.push(Pattern { steps: 64, hits })
    }
    Project {
        name: "Glass Garden".into(),
        bpm: 122,
        swing: 0.075,
        seed: 122,
        pads,
        patterns,
        arrangement: (0..23).collect(),
    }
}
