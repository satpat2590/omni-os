//! Decoder thread and bounded PCM queue. The audio callback never opens, reads
//! or seeks a file. Generation tags discard pre-seek samples without blocking.
use rodio::{source::SeekError, Source};
use std::{
    sync::mpsc::{sync_channel, Receiver, SyncSender, TryRecvError},
    time::Duration,
};

const BLOCK: usize = 1024;
struct Chunk {
    generation: u64,
    samples: [f32; BLOCK],
    len: usize,
}
pub struct Buffered {
    queue: Receiver<Chunk>,
    seek: SyncSender<(u64, Duration)>,
    generation: u64,
    block: Chunk,
    index: usize,
    channels: u16,
    rate: u32,
    duration: Option<Duration>,
}
impl Buffered {
    pub fn new(mut source: impl Source + Send + 'static) -> Self {
        let (tx, queue) = sync_channel(24);
        let (seek, requests) = sync_channel::<(u64, Duration)>(8);
        let channels = source.channels();
        let rate = source.sample_rate();
        let duration = source.total_duration();
        std::thread::spawn(move || {
            let mut generation = 0;
            let mut ended = false;
            loop {
                let request = if ended {
                    match requests.recv() {
                        Ok(value) => Some(value),
                        Err(_) => break,
                    }
                } else {
                    requests.try_recv().ok()
                };
                if let Some((g, time)) = request {
                    generation = g;
                    if source.try_seek(time).is_err() {
                        let _ = tx.send(Chunk {
                            generation,
                            samples: [0.; BLOCK],
                            len: 0,
                        });
                        break;
                    }
                }
                let mut chunk = Chunk {
                    generation,
                    samples: [0.; BLOCK],
                    len: 0,
                };
                for x in source.by_ref().take(BLOCK) {
                    chunk.samples[chunk.len] = x;
                    chunk.len += 1
                }
                ended = chunk.len == 0;
                if tx.send(chunk).is_err() {
                    break;
                }
            }
        });
        Self {
            queue,
            seek,
            generation: 0,
            block: Chunk {
                generation: 0,
                samples: [0.; BLOCK],
                len: 0,
            },
            index: 0,
            channels,
            rate,
            duration,
        }
    }
}
impl Iterator for Buffered {
    type Item = f32;
    fn next(&mut self) -> Option<f32> {
        while self.index >= self.block.len {
            match self.queue.try_recv() {
                Ok(chunk) if chunk.generation != self.generation => continue,
                Ok(chunk) if chunk.len == 0 => return None,
                Ok(chunk) => {
                    self.block = chunk;
                    self.index = 0
                }
                Err(TryRecvError::Empty) => return Some(0.),
                Err(TryRecvError::Disconnected) => return None,
            }
        }
        let value = self.block.samples[self.index];
        self.index += 1;
        Some(value)
    }
}
impl Source for Buffered {
    fn current_span_len(&self) -> Option<usize> {
        None
    }
    fn channels(&self) -> u16 {
        self.channels
    }
    fn sample_rate(&self) -> u32 {
        self.rate
    }
    fn total_duration(&self) -> Option<Duration> {
        self.duration
    }
    fn try_seek(&mut self, time: Duration) -> Result<(), SeekError> {
        let next = self.generation.wrapping_add(1);
        self.seek
            .try_send((next, time))
            .map_err(|_| SeekError::NotSupported {
                underlying_source: "decoder unavailable",
            })?;
        self.generation = next;
        self.block.len = 0;
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn seek_discards_buffered_audio_and_stops_at_eof() {
        let mut source = Buffered::new(rodio::buffer::SamplesBuffer::new(
            1,
            1024,
            [vec![1.; 1024], vec![2.; 1024]].concat(),
        ));
        source.try_seek(Duration::from_secs(1)).unwrap();
        let mut count = 0;
        let start = std::time::Instant::now();
        for sample in source {
            assert!(start.elapsed() < Duration::from_secs(2));
            if sample != 0. {
                assert_eq!(sample, 2.);
                count += 1
            }
        }
        assert_eq!(count, 1024)
    }
}
