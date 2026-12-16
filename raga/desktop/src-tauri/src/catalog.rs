use crate::demo;
use lofty::{
    file::{AudioFile, TaggedFileExt},
    prelude::Accessor,
};
use notify::Watcher;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::Mutex,
};
use tauri::{AppHandle, Emitter, State};
use tauri_plugin_dialog::DialogExt;
use walkdir::WalkDir;
#[derive(Serialize, Deserialize, Clone)]
pub struct Track {
    pub id: i64,
    title: String,
    artist: String,
    album: String,
    format: String,
    seconds: f64,
    rate: u32,
    roots: Vec<i64>,
    error: bool,
}
#[derive(Serialize)]
struct Folder {
    id: i64,
    name: String,
    online: bool,
}
#[derive(Serialize)]
pub struct Library {
    folders: Vec<Folder>,
    tracks: Vec<Track>,
}
pub struct Catalog {
    db: Connection,
    dir: PathBuf,
    paths: HashMap<i64, PathBuf>,
    watcher: Option<notify::RecommendedWatcher>,
}
type Result<T> = std::result::Result<T, String>;
fn err(e: impl ToString) -> String {
    e.to_string()
}
pub type Store = Mutex<Catalog>;
impl Catalog {
    pub fn open(dir: PathBuf) -> Result<Self> {
        std::fs::create_dir_all(&dir).map_err(err)?;
        let db = Connection::open(dir.join("catalog.sqlite")).map_err(err)?;
        db.execute_batch("CREATE TABLE IF NOT EXISTS roots(id INTEGER PRIMARY KEY AUTOINCREMENT,path TEXT UNIQUE);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,path TEXT UNIQUE,stamp TEXT,tags TEXT);").map_err(err)?;
        Ok(Self {
            db,
            dir,
            paths: HashMap::new(),
            watcher: None,
        })
    }
    fn add(&self, p: &Path) -> Result<()> {
        let p = p.canonicalize().map_err(err)?;
        self.db
            .execute(
                "INSERT OR IGNORE INTO roots(path) VALUES(?)",
                [p.to_str().ok_or("Unsupported folder name")?],
            )
            .map_err(err)?;
        Ok(())
    }
    fn scan(&mut self, app: Option<AppHandle>) -> Result<Library> {
        let mut folders = vec![];
        let mut tracks: Vec<Track> = demo::SONGS
            .iter()
            .enumerate()
            .map(|(i, (name, bpm))| Track {
                id: -(i as i64) - 1,
                title: name.to_string(),
                artist: "Raga".into(),
                album: "Room Studies".into(),
                format: "WAV".into(),
                seconds: 256. * 60. / (*bpm as f64),
                rate: 44100,
                roots: vec![0],
                error: false,
            })
            .collect();
        let mut paths = HashMap::new();
        let mut seen = HashMap::<PathBuf, usize>::new();
        let mut watcher = app
            .map(|handle| {
                notify::recommended_watcher(move |event: notify::Result<notify::Event>| {
                    if event.is_ok_and(|e| !matches!(e.kind, notify::EventKind::Access(_))) {
                        let _ = handle.emit("library-changed", ());
                    }
                })
            })
            .transpose()
            .map_err(err)?;
        let tx = self.db.transaction().map_err(err)?;
        let roots = tx
            .prepare("SELECT id,path FROM roots ORDER BY id")
            .map_err(err)?
            .query_map([], |r| {
                Ok((r.get::<_, i64>(0)?, PathBuf::from(r.get::<_, String>(1)?)))
            })
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        let mut names = HashSet::new();
        for (id, root) in roots {
            let mut name = root
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            if name.is_empty() || !names.insert(name.clone()) {
                name = root.display().to_string()
            }
            let online = root.read_dir().is_ok();
            folders.push(Folder { id, name, online });
            if !online {
                continue;
            }
            if let Some(w) = &mut watcher {
                let _ = w.watch(&root, notify::RecursiveMode::Recursive);
            }
            for entry in WalkDir::new(&root)
                .follow_root_links(false)
                .into_iter()
                .filter_map(|e| e.ok())
            {
                if !entry.file_type().is_file() {
                    continue;
                }
                let path = entry.into_path();
                let format = path
                    .extension()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_uppercase();
                if !matches!(
                    format.as_str(),
                    "FLAC" | "WAV" | "MP3" | "M4A" | "AAC" | "OGG" | "OGA"
                ) {
                    continue;
                }
                if let Some(idx) = seen.get(&path) {
                    tracks[*idx].roots.push(id);
                    continue;
                }
                let Some(key) = path.to_str() else { continue };
                let Ok(m) = path.metadata() else { continue };
                let stamp = format!("{}:{:?}", m.len(), m.modified());
                tx.execute("INSERT OR IGNORE INTO files(path) VALUES(?)", [key])
                    .map_err(err)?;
                let (fid, cached): (i64, Option<String>) = tx
                    .query_row(
                        "SELECT id,CASE WHEN stamp=? THEN tags END FROM files WHERE path=?",
                        params![stamp, key],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .map_err(err)?;
                let mut track =
                    if let Some(t) = cached.and_then(|s| serde_json::from_str::<Track>(&s).ok()) {
                        t
                    } else {
                        let file = lofty::read_from_path(&path).ok();
                        let tag = file
                            .as_ref()
                            .and_then(|f| f.primary_tag().or_else(|| f.first_tag()));
                        let props = file.as_ref().map(|f| f.properties());
                        let t = Track {
                            id: fid,
                            title: tag
                                .and_then(|t| t.title())
                                .unwrap_or_else(|| {
                                    path.file_stem().unwrap_or_default().to_string_lossy()
                                })
                                .into_owned(),
                            artist: tag
                                .and_then(|t| t.artist())
                                .unwrap_or("Unknown artist".into())
                                .into_owned(),
                            album: tag.and_then(|t| t.album()).unwrap_or_default().into_owned(),
                            format,
                            seconds: props.map_or(0., |p| p.duration().as_secs_f64()),
                            rate: props.and_then(|p| p.sample_rate()).unwrap_or(0),
                            roots: vec![],
                            error: file.is_none(),
                        };
                        tx.execute(
                            "UPDATE files SET stamp=?,tags=? WHERE id=?",
                            params![stamp, serde_json::to_string(&t).map_err(err)?, fid],
                        )
                        .map_err(err)?;
                        t
                    };
                track.roots.push(id);
                seen.insert(path.clone(), tracks.len());
                paths.insert(fid, path);
                tracks.push(track);
            }
        }
        tx.commit().map_err(err)?;
        self.watcher = watcher;
        self.paths = paths;
        Ok(Library { folders, tracks })
    }
    fn resolve(&self, id: i64) -> Result<PathBuf> {
        if (-3..=-1).contains(&id) {
            return demo::render(&self.dir, (-1 - id) as usize);
        }
        let p = self.paths.get(&id).ok_or("Track unavailable")?;
        if p.canonicalize().map_err(err)? != *p {
            return Err("File moved. Refresh the library.".into());
        }
        Ok(p.clone())
    }
}
pub fn resolve(store: &Store, id: i64) -> Result<PathBuf> {
    store.lock().map_err(err)?.resolve(id)
}
#[tauri::command]
pub async fn library(
    app: AppHandle,
    store: State<'_, Store>,
    pick: bool,
    remove: Option<i64>,
) -> Result<Library> {
    let folders = if pick {
        app.dialog()
            .file()
            .blocking_pick_folders()
            .unwrap_or_default()
    } else {
        vec![]
    };
    let mut catalog = store.lock().map_err(err)?;
    for folder in folders {
        catalog.add(&folder.into_path().map_err(err)?)?
    }
    if let Some(id) = remove {
        catalog
            .db
            .execute("DELETE FROM roots WHERE id=?", [id])
            .map_err(err)?;
    }
    catalog.scan(Some(app))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overlapping_roots_and_removal() {
        let dir = std::env::temp_dir().join(format!("raga-test-{}", std::process::id()));
        let nested = dir.join("music/sub");
        std::fs::create_dir_all(&nested).unwrap();
        std::fs::write(nested.join("bad.mp3"), b"broken").unwrap();
        let mut c = Catalog::open(dir.clone()).unwrap();
        c.add(&dir.join("music")).unwrap();
        c.add(&nested).unwrap();
        c.add(&nested).unwrap();
        let lib = c.scan(None).unwrap();
        assert_eq!(lib.folders.len(), 2);
        assert_eq!(lib.tracks.len(), 4);
        assert_eq!(lib.tracks[3].roots.len(), 2);
        assert!(lib.tracks[3].error);
        std::fs::rename(&nested, dir.join("offline")).unwrap();
        let lib = c.scan(None).unwrap();
        assert!(!lib.folders[1].online);
        assert_eq!(lib.tracks.len(), 3);
        assert!(c.resolve(1).is_err());
        drop(c);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
