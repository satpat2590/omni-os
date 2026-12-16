//! Explicitly paired Omni hosts only. No provider traffic or bearer token in the webview.
use super::*;
use reqwest::{
    blocking::{Client, RequestBuilder, Response},
    redirect::Policy,
    Url,
};
use serde_json::{json, Value};
use std::io::{self, Read, Seek, SeekFrom};
use uuid::Uuid;
const REMOTE: i64 = i64::MIN;
const LIMIT: u64 = 8 * 1024 * 1024;
static EPOCH: AtomicUsize = AtomicUsize::new(0);
static ACCESS: Mutex<()> = Mutex::new(());

fn endpoint(raw: &str) -> Result<String, String> {
    let url = Url::parse(raw).map_err(|_| "Enter the HTTPS origin of your Omni host")?;
    if !(url.scheme() == "https"
        || url.scheme() == "http" && matches!(url.host_str(), Some("127.0.0.1" | "[::1]")))
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("Use an HTTPS origin without a path or credentials".into());
    }
    Ok(format!("{}api/raga/v1", url.as_str()))
}
fn client() -> Result<Client, String> {
    Client::builder()
        .redirect(Policy::none())
        .timeout(Duration::from_secs(20))
        .build()
        .map_err(|_| "Could not initialize TLS".into())
}
fn entry() -> Result<keyring::Entry, String> {
    keyring::Entry::new("org.omnios.raga", "paired-host")
        .map_err(|_| "System credential store unavailable".into())
}
fn auth() -> Result<(String, String), String> {
    let secret = entry()?
        .get_password()
        .map_err(|_| "Pair a host or unlock your system credential store")?;
    let (url, token) = secret.split_once('\n').ok_or("Pair again")?;
    Ok((endpoint(url)?, token.to_string()))
}
fn request(req: RequestBuilder) -> Result<Response, String> {
    let res = req
        .send()
        .map_err(|_| "Omni host unreachable. Check the connection and certificate.")?;
    match res.status().as_u16() {
        200..=299 => Ok(res),
        401 => Err("Invalid invitation or revoked device. Pair again.".into()),
        403 => Err("This device lacks that permission".into()),
        409 => {
            Err("Revision conflict. Your local edits are intact. Refresh before retrying.".into())
        }
        n => Err(format!("Host returned HTTP {n}")),
    }
}
fn read_json(req: RequestBuilder) -> Result<Value, String> {
    let mut bytes = Vec::new();
    request(req)?
        .take(LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "Interrupted response")?;
    if bytes.len() as u64 > LIMIT {
        return Err("Host response too large".into());
    }
    serde_json::from_slice(&bytes).map_err(|_| "Unexpected host response".into())
}
fn uuid(v: &Value) -> Result<Uuid, String> {
    Uuid::parse_str(v.as_str().unwrap_or_default()).map_err(|_| "Invalid identifier".into())
}
fn spotify_url(raw: &str) -> Result<String, String> {
    if raw.is_empty() {
        return Ok("https://open.spotify.com/".into());
    }
    let id = raw
        .strip_prefix("spotify:track:")
        .or_else(|| raw.strip_prefix("https://open.spotify.com/track/"))
        .unwrap_or_default()
        .split('?')
        .next()
        .unwrap_or_default();
    if id.len() != 22 || !id.bytes().all(|b| b.is_ascii_alphanumeric()) {
        return Err("Enter an official Spotify track link or URI".into());
    }
    Ok(format!("https://open.spotify.com/track/{id}"))
}
#[tauri::command]
pub fn remote_stop(output: State<Output>) {
    let guard = output.lock().unwrap();
    EPOCH.fetch_add(1, Relaxed);
    if let Some(p) = guard.as_ref().filter(|p| p.id == REMOTE) {
        p.sink.stop()
    }
}
#[tauri::command]
pub fn remote_ticket() -> usize {
    EPOCH.fetch_add(1, Relaxed) + 1
}

#[tauri::command]
pub fn spotify_open(output: State<Output>, link: String) -> Result<(), String> {
    let url = spotify_url(&link)?;
    let guard = output.lock().unwrap();
    if let Some(player) = guard.as_ref() {
        player.sink.stop()
    }
    open::that_detached(url).map_err(|_| "Could not open Spotify".into())
}

#[tauri::command]
pub async fn remote(
    app: tauri::AppHandle,
    action: String,
    args: Value,
    origin: Option<String>,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let _permit = ACCESS.lock().map_err(|_| "Host busy")?;
        if action == "forget" {
            if let Some(expected) = origin {
                if endpoint(&expected)? != auth()?.0 {
                    return Err("Paired host changed. Reconnect first.".into());
                }
            }
            entry()?
                .delete_credential()
                .map_err(|_| "Could not remove the device credential")?;
            return Ok(Value::Null);
        }
        let c = client()?;
        if action == "pair" {
            let origin = args["origin"].as_str().ok_or("Missing host")?;
            let url = endpoint(origin)?;
            let result = read_json(
                c.post(format!("{url}/pair"))
                    .json(&json!({"code":args["code"],"name":"Raga desktop"})),
            )?;
            let token = result["token"]
                .as_str()
                .filter(|v| {
                    !v.is_empty()
                        && v.len() <= 100
                        && v.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
                })
                .ok_or("Invalid pairing response")?;
            let canonical = url.strip_suffix("/api/raga/v1").unwrap();
            entry()?
                .set_password(&format!("{canonical}\n{token}"))
                .map_err(|_| "Could not save the pairing in the system credential store")?;
            return Ok(json!({"origin":canonical}));
        }
        let (url, token) = auth()?;
        if (action != "health" || origin.is_some())
            && url.strip_suffix("/api/raga/v1") != origin.as_deref()
        {
            return Err("Paired host changed. Disconnect and reconnect.".into());
        }
        let get = |path: &str| c.get(format!("{url}/{path}")).bearer_auth(&token);
        match action.as_str() {
            "health" => {
                let mut response = read_json(get("health"))?;
                if !response["changes"].is_object() || response["version"] != 1 {
                    return Err("Invalid host response".into());
                }
                response["origin"] = json!(url.strip_suffix("/api/raga/v1"));
                Ok(response)
            }
            "library" | "projects" => read_json(get(&action)),
            "read" => read_json(get(&format!("projects/{}", uuid(&args["id"])?))),
            "save" => {
                let id = if args["id"].is_null() {
                    Uuid::new_v4()
                } else {
                    uuid(&args["id"])?
                };
                read_json(
                    c.put(format!("{url}/projects/{id}"))
                        .bearer_auth(&token)
                        .json(&json!({"base":args["base"],"data":args["data"]})),
                )
            }
            "download" => {
                use sha2::{Digest, Sha256};
                use std::io::Write;
                use tauri_plugin_dialog::DialogExt;
                let id = args
                    .as_str()
                    .filter(|v| v.len() == 64 && v.bytes().all(|b| b.is_ascii_hexdigit()))
                    .ok_or("Invalid asset ID")?;
                let mut bytes = Vec::new();
                request(get(&format!("assets/{id}")))?
                    .take(32 * 1024 * 1024 + 1)
                    .read_to_end(&mut bytes)
                    .map_err(|_| "Download interrupted")?;
                if bytes.len() > 32 * 1024 * 1024
                    || !bytes.starts_with(b"RIFF")
                    || bytes.get(8..12) != Some(b"WAVE")
                    || format!("{:x}", Sha256::digest(&bytes)) != id
                {
                    return Err("Invalid WAV or checksum".into());
                }
                let Some(file) = app
                    .dialog()
                    .file()
                    .add_filter("Wave", &["wav"])
                    .set_file_name("Raga-sample.wav")
                    .blocking_save_file()
                else {
                    return Ok(Value::Null);
                };
                let path = file
                    .into_path()
                    .map_err(|_| "Unsupported path")?
                    .with_extension("wav");
                File::create_new(path)
                    .and_then(|mut f| f.write_all(&bytes))
                    .map_err(|_| "Cannot save WAV. Choose a new filename.")?;
                Ok(json!(true))
            }
            "upload" => {
                use tauri_plugin_dialog::DialogExt;
                let Some(file) = app
                    .dialog()
                    .file()
                    .add_filter("Wave", &["wav"])
                    .blocking_pick_file()
                else {
                    return Ok(Value::Null);
                };
                let path = file.into_path().map_err(|_| "Unsupported path")?;
                if !path.is_file()
                    || !path
                        .extension()
                        .is_some_and(|x| x.eq_ignore_ascii_case("wav"))
                {
                    return Err("Choose a WAV file".into());
                }
                let mut bytes = Vec::new();
                File::open(path)
                    .and_then(|file| file.take(32 * 1024 * 1024 + 1).read_to_end(&mut bytes))
                    .map_err(|_| "Cannot read WAV")?;
                if bytes.len() > 32 * 1024 * 1024
                    || !bytes.starts_with(b"RIFF")
                    || bytes.get(8..12) != Some(b"WAVE")
                {
                    return Err("Choose a WAV under 32 MiB".into());
                }
                read_json(
                    c.post(format!("{url}/assets"))
                        .bearer_auth(token)
                        .header("Content-Type", "audio/wav")
                        .body(bytes),
                )
            }
            _ => Err("Unknown host command".into()),
        }
    })
    .await
    .map_err(|_| "Host operation failed")?
}

// A single bounded chunk lives on the decoder thread. Every refill rechecks the grant.
struct Stream {
    client: Client,
    url: String,
    token: String,
    pos: u64,
    len: u64,
    start: u64,
    buf: Vec<u8>,
}
impl Read for Stream {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if out.is_empty() || self.pos >= self.len {
            return Ok(0);
        }
        if self.pos < self.start || self.pos - self.start >= self.buf.len() as u64 {
            let end = self.pos.saturating_add(262143).min(self.len - 1);
            let res = request(
                self.client
                    .get(&self.url)
                    .bearer_auth(&self.token)
                    .header("Range", format!("bytes={}-{end}", self.pos)),
            )
            .map_err(io::Error::other)?;
            if res.status() != 206
                || res
                    .headers()
                    .get("Content-Range")
                    .and_then(|h| h.to_str().ok())
                    != Some(&format!("bytes {}-{end}/{}", self.pos, self.len))
            {
                return Err(io::Error::other("Invalid range"));
            }
            let mut buf = Vec::new();
            res.take(262145).read_to_end(&mut buf)?;
            if buf.len() as u64 != end - self.pos + 1 {
                return Err(io::Error::other("Incomplete audio"));
            }
            self.start = self.pos;
            self.buf = buf;
        }
        let data = &self.buf[(self.pos - self.start) as usize..];
        let n = out.len().min(data.len());
        out[..n].copy_from_slice(&data[..n]);
        self.pos += n as u64;
        Ok(n)
    }
}
impl Seek for Stream {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        self.pos = match to {
            SeekFrom::Start(n) => Some(n),
            SeekFrom::End(n) => self.len.checked_add_signed(n),
            SeekFrom::Current(n) => self.pos.checked_add_signed(n),
        }
        .ok_or(io::ErrorKind::InvalidInput)?;
        Ok(self.pos)
    }
}
#[tauri::command]
pub async fn remote_play(
    app: tauri::AppHandle,
    id: String,
    origin: String,
    size: u64,
    volume: f32,
    ticket: usize,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let id = uuid(&Value::String(id))?;
        let (url, token) = auth()?;
        if endpoint(&origin)? != url {
            return Err("Paired host changed".into());
        }
        let source = Stream {
            client: client()?,
            url: format!("{url}/tracks/{id}/stream"),
            token,
            pos: 0,
            len: size,
            start: 0,
            buf: vec![],
        };
        let decoder = Decoder::builder()
            .with_data(source)
            .with_byte_len(size)
            .with_seekable(true)
            .build()
            .map_err(|_| "Stream unavailable. Check access and audio format.")?;
        let output = app.state::<Output>();
        let guard = output.lock().unwrap();
        if EPOCH.load(Relaxed) != ticket {
            return Ok(());
        }
        play_source(guard, REMOTE, volume, decoder)
    })
    .await
    .map_err(|_| "Stream failed")?
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn range_seek_and_revocation() {
        use std::io::Write;
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/track", listener.local_addr().unwrap());
        let mock = std::thread::spawn(move || {
            for status in ["206 Partial Content", "401 Unauthorized"] {
                let (mut conn, _) = listener.accept().unwrap();
                let mut buf = Vec::new();
                while !buf.ends_with(b"\r\n\r\n") {
                    let mut b = [0];
                    conn.read_exact(&mut b).unwrap();
                    buf.push(b[0])
                }
                let req = String::from_utf8(buf).unwrap().to_lowercase();
                assert!(req.contains("authorization: bearer fixture"));
                if status.starts_with("206") {
                    assert!(req.contains("range: bytes=4-7"))
                }
                write!(conn,"HTTP/1.1 {status}\r\nContent-Length: 4\r\nContent-Range: bytes 4-7/8\r\nConnection: close\r\n\r\nWAVE").unwrap()
            }
        });
        let mut audio = Stream {
            client: Client::builder().no_proxy().build().unwrap(),
            url,
            token: "fixture".into(),
            pos: 0,
            len: 8,
            start: 0,
            buf: vec![],
        };
        audio.seek(SeekFrom::End(-4)).unwrap();
        let mut bytes = [0; 4];
        audio.read_exact(&mut bytes).unwrap();
        assert_eq!(&bytes, b"WAVE");
        audio.seek(SeekFrom::Current(-2)).unwrap();
        assert_eq!(audio.read(&mut bytes).unwrap(), 2);
        audio.rewind().unwrap();
        assert!(audio.read(&mut bytes).is_err());
        mock.join().unwrap();
    }
    #[test]
    fn origins_and_spotify_links() {
        assert_eq!(
            endpoint("https://music.example").unwrap(),
            "https://music.example/api/raga/v1"
        );
        for origin in [
            "http://music.example",
            "https://a:b@music.example",
            "https://music.example/?redirect=evil",
            "file:///",
        ] {
            assert!(endpoint(origin).is_err())
        }
        assert!(
            spotify_url("https://open.spotify.com/track/0000000000000000000000?si=123").is_ok()
        );
        assert!(spotify_url("https://open.spotify.com.evil/track/0000000000000000000000").is_err());
    }
}
