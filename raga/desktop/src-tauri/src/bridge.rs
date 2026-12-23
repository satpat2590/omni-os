//! User-operated controllers. Only small, typed control messages cross the boundary.
use crate::perform::Stage;
use midir::{MidiOutput, MidiOutputConnection};
use reqwest::{redirect::Policy, Client};
use serde::Deserialize;
use std::time::Duration;
use tauri::State;

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum Control {
    Play,
    Cue,
    Sync,
    Loop,
    Exit,
    Fx,
    Volume,
    Low,
    Mid,
    High,
    Filter,
    Cross,
}

impl Control {
    fn binding(self) -> (&'static str, u8, bool) {
        match self {
            Self::Play => ("play_pause", 36, false),
            Self::Cue => ("hot_cue 1", 37, false),
            Self::Sync => ("sync", 38, false),
            Self::Loop => ("loop 4", 39, false),
            Self::Exit => ("loop_exit", 40, false),
            Self::Fx => ("effect_active 1", 41, false),
            Self::Volume => ("level", 16, true),
            Self::Low => ("eq_low", 17, true),
            Self::Mid => ("eq_mid", 18, true),
            Self::High => ("eq_high", 19, true),
            Self::Filter => ("filter", 20, true),
            Self::Cross => ("crossfader", 21, true),
        }
    }
}
#[derive(Deserialize)]
pub struct Gesture {
    side: u8,
    control: Control,
    value: u8,
}
impl Gesture {
    fn check(&self) -> Result<(), String> {
        if self.side > 1
            || self.value > 127
            || (matches!(self.control, Control::Cross) && self.side != 0)
        {
            return Err("Invalid deck control".into());
        }
        Ok(())
    }
    fn script(&self) -> String {
        let (verb, _, continuous) = self.control.binding();
        let mut s = if matches!(self.control, Control::Cross) {
            verb.to_owned()
        } else {
            format!("deck {} {verb}", self.side + 1)
        };
        if continuous {
            // MIDI center must be an exact neutral point for EQ, filter and crossfade.
            let percent = if self.value == 64 {
                50.
            } else {
                self.value as f32 * 100. / 127.
            };
            s.push_str(&format!(" {percent:.2}%"));
        }
        s
    }
    fn send(&self, out: &mut MidiOutputConnection) -> Result<(), String> {
        self.emit(|packet| {
            out.send(packet)
                .map_err(|_| "MIDI output disconnected".to_owned())
        })
    }
    fn emit(&self, mut output: impl FnMut(&[u8]) -> Result<(), String>) -> Result<(), String> {
        let (_, key, continuous) = self.control.binding();
        let mut write = |status, value| output(&[status | self.side, key, value]);
        if continuous {
            write(0xb0, self.value)
        } else {
            write(0x90, 127)?;
            write(0x80, 0)
        }
    }
}
fn outputs() -> Result<MidiOutput, String> {
    MidiOutput::new("Raga").map_err(|_| "MIDI is unavailable on this computer".into())
}
#[tauri::command]
pub fn bridge_ports() -> Result<Vec<(String, String)>, String> {
    let out = outputs()?;
    let mut ports = Vec::new();
    #[cfg(target_os = "macos")]
    ports.push(("virtual".into(), "Raga · virtual controller".into()));
    for p in out.ports() {
        ports.push((
            p.id(),
            out.port_name(&p).unwrap_or_else(|_| "MIDI output".into()),
        ))
    }
    Ok(ports)
}
fn midi(port: &str) -> Result<MidiOutputConnection, String> {
    let out = outputs()?;
    #[cfg(target_os = "macos")]
    if port == "virtual" {
        use midir::os::unix::VirtualOutput;
        return out
            .create_virtual("Raga")
            .map_err(|_| "Cannot create Raga MIDI source".into());
    }
    let p = out
        .find_port_by_id(port.to_owned())
        .ok_or("Select an available MIDI output")?;
    out.connect(&p, "Raga")
        .map_err(|_| "Cannot connect to this MIDI output".into())
}

#[derive(Clone)]
pub struct Network {
    client: Client,
    port: u16,
}
impl Network {
    fn new(port: u16) -> Result<Self, String> {
        if port < 1024 {
            return Err("Use a local port between 1024 and 65535".into());
        }
        let client = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .timeout(Duration::from_millis(1300))
            .retry(reqwest::retry::never())
            .build()
            .map_err(|_| "Cannot start the local controller")?;
        Ok(Self { client, port })
    }
    async fn request(&self, query: bool, script: String) -> Result<String, String> {
        let path = if query { "query" } else { "execute" };
        let mut req = self
            .client
            .post(format!("http://127.0.0.1:{}/{path}", self.port))
            .header("Content-Type", "text/plain")
            .body(script);
        if let Ok(token) = std::env::var("RAGA_VDJ_TOKEN") {
            if std::env::var("RAGA_VDJ_PORT")
                .ok()
                .and_then(|s| s.parse::<u16>().ok())
                != Some(self.port)
            {
                return Err("Port must match the configured VirtualDJ token".into());
            }
            req = req.bearer_auth(token)
        }
        let mut res = req
            .send()
            .await
            .map_err(|_| "No response. Check VirtualDJ Pro, Network Control and the port.")?;
        if !res.status().is_success() {
            return Err(format!(
                "VirtualDJ refused the request (HTTP {})",
                res.status().as_u16()
            ));
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = res.chunk().await.map_err(|_| "Incomplete control reply")? {
            if bytes.len() + chunk.len() > 64 {
                return Err("Unexpected control reply".into());
            }
            bytes.extend_from_slice(&chunk)
        }
        Ok(std::str::from_utf8(&bytes)
            .map_err(|_| "Invalid control reply")?
            .trim()
            .to_owned())
    }
    async fn read(&self, side: u8) -> Result<(bool, f32), String> {
        let deck = side + 1;
        let playing = match self
            .request(true, format!("deck {deck} play"))
            .await?
            .as_str()
        {
            "true" | "1" => true,
            "false" | "0" => false,
            _ => return Err("Expected VirtualDJ play state".into()),
        };
        let bpm = self.request(true, format!("deck {deck} get_bpm")).await?;
        let tempo = if bpm.is_empty() {
            0.
        } else {
            bpm.parse::<f32>()
                .ok()
                .filter(|n| (0.0..=999.).contains(n))
                .ok_or("Expected numeric BPM")?
        };
        Ok((playing, tempo))
    }
}
pub enum Bridge {
    Midi(MidiOutputConnection),
    Http(Network),
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Destination {
    Midi { port: String },
    Http { port: u16 },
}

#[tauri::command]
pub async fn bridge_connect(
    stage: State<'_, Stage>,
    epoch: usize,
    destination: Destination,
    local_files: bool,
) -> Result<(), String> {
    if !local_files {
        return Err("Choose local files in your DJ application first".into());
    }
    let connection = match destination {
        Destination::Midi { port } => Bridge::Midi(midi(&port)?),
        Destination::Http { port } => {
            let server = Network::new(port)?;
            server.read(0).await?;
            Bridge::Http(server)
        }
    };
    stage.lock().unwrap().attach(epoch, connection)
}

#[tauri::command]
pub async fn bridge_send(
    stage: State<'_, Stage>,
    epoch: usize,
    gesture: Gesture,
) -> Result<(), String> {
    gesture.check()?;
    let server = {
        let mut r = stage.lock().unwrap();
        match r.bridge(epoch)? {
            Bridge::Midi(out) => return gesture.send(out),
            Bridge::Http(server) => server.clone(),
        }
    };
    match server.request(false, gesture.script()).await?.as_str() {
        "true" => Ok(()),
        "false" => Err("Command declined. Check the loaded deck.".into()),
        _ => Err("Unexpected VirtualDJ response".into()),
    }
}

#[tauri::command]
pub async fn bridge_status(
    stage: State<'_, Stage>,
    epoch: usize,
    side: u8,
) -> Result<(bool, f32), String> {
    if side > 1 {
        return Err("Unknown deck".into());
    }
    let server = match stage.lock().unwrap().bridge(epoch)? {
        Bridge::Http(server) => server.clone(),
        _ => return Err("MIDI has no deck telemetry".into()),
    };
    server.read(side).await
}

#[tauri::command]
pub fn open_dj(app: String) -> Result<(), String> {
    let (name, url) = match app.as_str() {
        "djay" => ("djay", "https://www.algoriddim.com/spotify"),
        "rekordbox" => ("rekordbox", "https://rekordbox.com/"),
        "virtualdj" => ("VirtualDJ", "https://virtualdj.com/download/"),
        _ => return Err("Unknown DJ application".into()),
    };
    #[cfg(target_os = "macos")]
    if std::process::Command::new("/usr/bin/open")
        .args(["-a", name])
        .status()
        .is_ok_and(|s| s.success())
    {
        return Ok(());
    }
    let _ = name;
    open::that_detached(url).map_err(|_| "Could not open the official app page".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn midi_packets() {
        let mut packets = Vec::new();
        for (side, control, value) in [
            (1, Control::Cue, 127),
            (0, Control::Cross, 64),
            (1, Control::Filter, 0),
        ] {
            Gesture {
                side,
                control,
                value,
            }
            .emit(|p| {
                packets.push(p.to_vec());
                Ok(())
            })
            .unwrap();
        }
        assert_eq!(
            packets,
            [
                [0x91, 37, 127],
                [0x81, 37, 0],
                [0xb0, 21, 64],
                [0xb1, 20, 0]
            ]
        );
    }
    #[test]
    fn commands_have_no_free_text() {
        for (control, side, value, expected) in [
            (Control::Play, 1, 127, "deck 2 play_pause"),
            (Control::Cross, 0, 64, "crossfader 50.00%"),
            (Control::Low, 0, 0, "deck 1 eq_low 0.00%"),
            (Control::Volume, 1, 127, "deck 2 level 100.00%"),
        ] {
            let g = Gesture {
                control,
                side,
                value,
            };
            g.check().unwrap();
            assert_eq!(g.script(), expected)
        }
        assert!(Gesture {
            side: 2,
            value: 1,
            control: Control::Play
        }
        .check()
        .is_err());
        assert!(Gesture {
            side: 0,
            value: 192,
            control: Control::Volume
        }
        .check()
        .is_err());
        assert!(serde_json::from_str::<Control>("\"play & record\"").is_err());
        assert!(Network::new(80).is_err());
    }
    #[test]
    fn local_network_roundtrip() {
        use std::io::{BufRead, BufReader, Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let mock = std::thread::spawn(move || {
            for (route, body, answer) in [
                ("query", "deck 2 play", "true"),
                ("query", "deck 2 get_bpm", "124.50"),
                ("execute", "deck 2 loop 4", "true"),
                ("query", "deck 1 play", "bad"),
            ] {
                let (mut conn, _) = listener.accept().unwrap();
                conn.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
                let mut input = BufReader::new(&conn);
                let mut first = String::new();
                input.read_line(&mut first).unwrap();
                assert_eq!(first, format!("POST /{route} HTTP/1.1\r\n"));
                let mut length = 0;
                loop {
                    let mut line = String::new();
                    assert!(input.read_line(&mut line).unwrap() > 0);
                    if line == "\r\n" {
                        break;
                    }
                    if let Some(s) = line.to_lowercase().strip_prefix("content-length:") {
                        length = s.trim().parse().unwrap()
                    }
                }
                let mut data = vec![0; length];
                input.read_exact(&mut data).unwrap();
                assert_eq!(data, body.as_bytes());
                write!(
                    conn,
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}",
                    answer.len()
                )
                .unwrap();
            }
        });
        tauri::async_runtime::block_on(async {
            let net = Network::new(port).unwrap();
            assert_eq!(net.read(1).await.unwrap(), (true, 124.5));
            let cmd = Gesture {
                control: Control::Loop,
                side: 1,
                value: 127,
            };
            assert_eq!(net.request(false, cmd.script()).await.unwrap(), "true");
            assert!(net.read(0).await.is_err());
        });
        mock.join().unwrap();
    }
    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires a usable CoreMIDI session"]
    fn virtual_source_sends_real_midi() {
        use midir::os::unix::VirtualOutput;
        let name = format!("Raga test {}", std::process::id());
        let mut output = outputs().unwrap().create_virtual(&name).unwrap();
        let input = midir::MidiInput::new("Raga test receiver").unwrap();
        let port = (0..40)
            .find_map(|_| {
                std::thread::sleep(Duration::from_millis(25));
                input
                    .ports()
                    .into_iter()
                    .find(|p| input.port_name(p).is_ok_and(|v| v == name))
            })
            .expect("Raga MIDI source");
        let (tx, rx) = std::sync::mpsc::channel();
        let _rx = input
            .connect(
                &port,
                "test",
                move |_, bytes, _| {
                    let _ = tx.send(bytes.to_vec());
                },
                (),
            )
            .unwrap();
        Gesture {
            side: 1,
            control: Control::Play,
            value: 127,
        }
        .send(&mut output)
        .unwrap();
        Gesture {
            side: 0,
            control: Control::Cross,
            value: 64,
        }
        .send(&mut output)
        .unwrap();
        for expected in [[0x91, 36, 127], [0x81, 36, 0], [0xb0, 21, 64]] {
            assert_eq!(rx.recv_timeout(Duration::from_secs(2)).unwrap(), expected);
        }
    }
}
