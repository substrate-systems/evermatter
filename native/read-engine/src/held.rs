//! A vault's files as Python's held files open them (`_held_fs_posix._linux_openat2`): from the vault's root, and never
//! across a link or a mount. A folder that is bound to a second place keeps its device number, so only the kernel tells.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

/// The open root of a vault, or an open folder below it.
pub struct Root(File);

impl Root {
    pub fn open(root: &Path) -> io::Result<Self> {
        OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY).open(root).map(Self)
    }

    /// Where the root is now.
    #[cfg(target_os = "linux")]
    pub fn path(&self) -> io::Result<PathBuf> {
        fs::read_link(path_of(&self.0))
    }

    /// Open `path`, which is relative to the root. A mount at the path or on the way to it is an error. So is a kernel
    /// without `openat2`, on which Python opens nothing either.
    #[cfg(target_os = "linux")]
    pub fn file(&self, path: &str, flags: libc::c_int) -> io::Result<File> {
        use std::os::fd::FromRawFd;

        let path = std::ffi::CString::new(path)?;
        // SAFETY: `open_how` is plain data that is valid as zeros. It and the path outlive the call, and the descriptor
        // that the call gives belongs to the file alone.
        unsafe {
            let mut how: libc::open_how = std::mem::zeroed();
            how.flags = (flags | libc::O_NOFOLLOW | libc::O_CLOEXEC) as u64;
            how.resolve =
                libc::RESOLVE_BENEATH | libc::RESOLVE_NO_SYMLINKS | libc::RESOLVE_NO_MAGICLINKS | libc::RESOLVE_NO_XDEV;
            let how: *const libc::open_how = &how;
            let size = std::mem::size_of::<libc::open_how>();
            let found = libc::syscall(libc::SYS_openat2, self.0.as_raw_fd(), path.as_ptr(), how, size);
            if found < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(File::from_raw_fd(found as libc::c_int))
        }
    }

    /// Find what is at `path` without opening it for reading: its metadata, or the same errors as `file`.
    #[cfg(target_os = "linux")]
    pub fn look(&self, path: &str) -> io::Result<fs::Metadata> {
        self.file(path, libc::O_PATH)?.metadata()
    }

    /// The folder at `path`, to open what is in it. The empty path is the root itself.
    pub fn folder(&self, path: &str) -> io::Result<Root> {
        self.file(if path.is_empty() { "." } else { path }, libc::O_DIRECTORY).map(Root)
    }

    pub fn metadata(&self) -> io::Result<fs::Metadata> {
        self.0.metadata()
    }

    /// Python has no held files on the other systems.
    #[cfg(not(target_os = "linux"))]
    pub fn file(&self, _path: &str, _flags: libc::c_int) -> io::Result<File> {
        Err(io::ErrorKind::Unsupported.into())
    }

    #[cfg(not(target_os = "linux"))]
    pub fn look(&self, _path: &str) -> io::Result<fs::Metadata> {
        Err(io::ErrorKind::Unsupported.into())
    }

    /// The entries of the folder at `path`. They are read from the open folder, so that no mount can come between.
    pub fn list(&self, path: &str) -> io::Result<fs::ReadDir> {
        let folder = self.file(path, libc::O_DIRECTORY)?;
        // A system without `/proc` must not look like a folder that is not there.
        fs::read_dir(path_of(&folder)).map_err(io::Error::other)
    }
}

/// A path to an open file or folder, wherever it is moved to and whatever is mounted over it.
pub fn path_of(open: &File) -> String {
    format!("/proc/self/fd/{}", open.as_raw_fd())
}

/// The bytes of the regular file at `path`, and none where there is nothing or anything else, such as a link or a pipe.
/// A file can turn into one after its folder was read, and a plain open of a pipe waits for a writer without an end.
pub fn plain(path: &Path) -> io::Result<Option<Vec<u8>>> {
    let mut file = match OpenOptions::new().read(true).custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW).open(path) {
        Ok(file) => file,
        // The second is for a link, the third for a socket.
        Err(error) if matches!(error.raw_os_error(), Some(libc::ENOENT | libc::ELOOP | libc::ENXIO)) => return Ok(None),
        Err(error) => return Err(error),
    };
    if !file.metadata()?.is_file() {
        return Ok(None);
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes)?;
    Ok(Some(bytes))
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;

    /// `/proc` is a mount on each Linux system, so this needs no right to make one.
    #[test]
    fn no_file_opens_across_a_mount_or_a_link() {
        let code = |found: io::Result<fs::Metadata>| found.err().and_then(|error| error.raw_os_error());
        let root = Root::open(Path::new("/")).unwrap();
        for path in ["proc", "proc/version"] {
            assert_eq!(code(root.look(path)), Some(libc::EXDEV), "{path}");
        }
        assert_eq!(root.list("proc").err().and_then(|error| error.raw_os_error()), Some(libc::EXDEV));

        let folder = std::env::temp_dir().join(format!("evermatter-held-{}", std::process::id()));
        fs::create_dir_all(folder.join("kit/inner")).unwrap();
        fs::write(folder.join("kit/a.txt"), "a").unwrap();
        std::os::unix::fs::symlink("kit", folder.join("link")).unwrap();
        let root = Root::open(&folder).unwrap();
        assert_eq!(root.file("kit/a.txt", libc::O_NONBLOCK).unwrap().metadata().unwrap().len(), 1);
        assert_eq!(code(root.look("link/a.txt")), Some(libc::ELOOP));
        assert_eq!(code(root.look("../a.txt")), Some(libc::EXDEV), "outside the root");
        assert_eq!(root.look("gone").unwrap_err().kind(), io::ErrorKind::NotFound);
        let mut names: Vec<_> = root.list("kit").unwrap().map(|entry| entry.unwrap().file_name()).collect();
        names.sort();
        assert_eq!(names, ["a.txt", "inner"]);
        assert_eq!(root.list("gone").unwrap_err().kind(), io::ErrorKind::NotFound);
        let kit = root.folder("kit").unwrap();
        assert!(kit.metadata().unwrap().is_dir());
        assert_eq!(kit.look("a.txt").unwrap().len(), 1);
        assert_eq!(kit.list(".").unwrap().count(), 2);
        assert!(root.look("link").unwrap().is_symlink(), "a look tells of the link itself");
        assert_eq!(code(root.folder("link").and_then(|folder| folder.metadata())), Some(libc::ENOTDIR));
        assert_eq!(code(kit.look("../link")), Some(libc::EXDEV), "outside the folder");
        assert_eq!(root.folder("").unwrap().list(".").unwrap().count(), 2);
        fs::remove_dir_all(&folder).unwrap();
    }

    /// Catches a read that waits for a writer of a pipe, or that follows a link.
    #[test]
    fn only_a_regular_file_is_read() {
        let folder = std::env::temp_dir().join(format!("evermatter-plain-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        fs::write(folder.join("file"), "a").unwrap();
        std::os::unix::fs::symlink("file", folder.join("link")).unwrap();
        let _socket = std::os::unix::net::UnixListener::bind(folder.join("socket")).unwrap();
        let pipe = std::ffi::CString::new(folder.join("pipe").to_str().unwrap()).unwrap();
        // SAFETY: the path outlives the call.
        assert_eq!(unsafe { libc::mkfifo(pipe.as_ptr(), 0o600) }, 0);
        assert_eq!(plain(&folder.join("file")).unwrap().as_deref(), Some(&b"a"[..]));
        for name in ["link", "socket", "pipe", "gone", ""] {
            let (tell, told) = std::sync::mpsc::channel();
            let path = folder.join(name);
            std::thread::spawn(move || tell.send(plain(&path).unwrap()));
            assert_eq!(told.recv_timeout(std::time::Duration::from_secs(60)), Ok(None), "{name}");
        }
        assert!(plain(&folder.join("file/below")).is_err());
        // An open of the root waits for no writer either.
        assert!(Root::open(&folder.join("pipe")).is_err());
        fs::remove_dir_all(&folder).unwrap();
    }
}
