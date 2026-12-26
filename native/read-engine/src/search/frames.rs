//! The pictures that a video keeps of itself, one per scene (`scene_frames.py`).

use std::fs;
use std::io::ErrorKind;
use std::path::Path;
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;

use crate::protocol::Reason;

/// How they are filed (`read_engine_search_state._frames`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Frames {
    /// The kind of a file that has them.
    pub kind: String,
    /// What the name of their folder adds to the name of the video.
    folder: String,
}

/// One of them, as a hit names it.
#[derive(Debug, Clone, PartialEq)]
pub struct Scene {
    pub file: String,
    /// Where it stands in the video, in seconds.
    pub time: Option<f64>,
    /// The page that describes it.
    pub page: String,
}

impl Frames {
    /// `scene_frames.nearest_frame`: the picture nearest to a moment of the video at `video`. Of two as near, Python
    /// takes the one that its folder lists first, so they refuse. One whose page is `replaced` is passed over.
    pub fn nearest(
        &self,
        root: &Path,
        video: &str,
        at: f64,
        replaced: impl Fn(&str) -> bool,
    ) -> Result<Option<Scene>, Reason> {
        let folder = format!("{video}{}", self.folder);
        let files = match fs::read_dir(root.join(&folder)) {
            Ok(files) => files,
            Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => return Ok(None),
            Err(_) => return Err(Reason::VaultLayout),
        };
        let mut best: Option<(f64, Scene)> = None;
        let mut alike = false;
        for file in files {
            let name = file.map_err(|_| Reason::VaultLayout)?.file_name();
            let Some((name, time)) = name.to_str().and_then(|name| Some((name, moment(name)?))) else { continue };
            let far = (time - at).abs();
            if best.as_ref().is_some_and(|(least, _)| far > *least) {
                continue;
            }
            let file = format!("{folder}/{name}");
            // The sidecar page of a file is its name with `.md` (`originals.sidecar_path`).
            let page = format!("{file}.md");
            if replaced(&page) {
                continue;
            }
            alike = best.as_ref().is_some_and(|(least, _)| far == *least);
            best = Some((far, Scene { file, time: Some(time), page }));
        }
        if alike { Err(Reason::PageUnported) } else { Ok(best.map(|(_, scene)| scene)) }
    }
}

/// `scene_frames.parse_frame_ts`.
fn moment(name: &str) -> Option<f64> {
    static NAME: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^scene-[0-9]{3,}-t([0-9]+)ms\.jpe?g$").expect("a constant pattern"));
    NAME.captures(name)?.get(1)?.as_str().parse::<f64>().ok().map(|time| time / 1000.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A file of another kind, or the wrong unit of time, shows another moment than the one that was found.
    #[test]
    fn the_nearest_picture_is_known_by_the_time_in_its_name() {
        assert_eq!(moment("scene-004-t61500ms.JPG"), Some(61.5));
        assert!(["scene-004-t61500ms.jpg.md", "scene-04-t1ms.jpg", "scene-004-tms.jpg"].iter().all(|name| moment(name).is_none()));
        let root = std::env::temp_dir().join(format!("frames-{}", std::process::id()));
        let folder = root.join("a/clip.mp4.frames");
        fs::create_dir_all(&folder).unwrap();
        for name in ["scene-001-t0ms.jpg", "scene-002-t10000ms.jpg", "scene-002-t10000ms.jpg.md", "scene-003-t20000ms.jpg"] {
            fs::write(folder.join(name), "").unwrap();
        }
        let frames = Frames { kind: "video".to_owned(), folder: ".frames".to_owned() };
        let left = |at, replaced: &[&str]| {
            let replaced = |page: &str| replaced.iter().any(|name| page == format!("a/clip.mp4.frames/{name}.jpg.md"));
            frames.nearest(&root, "a/clip.mp4", at, replaced).map(|scene| scene.and_then(|scene| scene.time))
        };
        assert_eq!(left(14.0, &[]), Ok(Some(10.0)));
        assert_eq!(left(15.0, &[]), Err(Reason::PageUnported));
        assert_eq!(frames.nearest(&root, "a/other.mp4", 1.0, |_| false), Ok(None));
        // A replaced picture is not shown, and it is not as near as another one either.
        assert_eq!(left(14.0, &["scene-002-t10000ms"]), Ok(Some(20.0)));
        assert_eq!(left(15.0, &["scene-002-t10000ms"]), Ok(Some(20.0)));
        assert_eq!(left(14.0, &["scene-001-t0ms", "scene-002-t10000ms", "scene-003-t20000ms"]), Ok(None));
        fs::remove_dir_all(&root).unwrap();
    }
}
