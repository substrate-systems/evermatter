//! The mount that a file stands on. A folder that is bound to a second place keeps its file system's device number, so
//! `st_dev` does not show it. Python opens a vault's files with `RESOLVE_NO_XDEV`, which stops at every mount.
//!
//! A mount stands at one place, so a file that shares the root's mount has no other mount on its way, links aside.

use std::ffi::CStr;
use std::os::fd::AsRawFd;

/// The mount of an open file, or none when the system does not tell.
pub fn of(file: &impl AsRawFd) -> Option<u64> {
    at(file, c"")
}

/// The mount of an entry of an open folder, by the entry itself. The empty name is the folder.
#[cfg(target_os = "linux")]
pub fn at(folder: &impl AsRawFd, name: &CStr) -> Option<u64> {
    let flags = libc::AT_EMPTY_PATH | libc::AT_SYMLINK_NOFOLLOW | libc::AT_NO_AUTOMOUNT;
    // The C library that the wheel is built for has no `statx` of its own, so this asks the kernel.
    // SAFETY: `libc::statx` is plain data that the call fills, and the name is a C string that outlives the call.
    unsafe {
        let mut found: libc::statx = std::mem::zeroed();
        let to: *mut libc::statx = &mut found;
        let failed =
            libc::syscall(libc::SYS_statx, folder.as_raw_fd(), name.as_ptr(), flags, libc::STATX_MNT_ID, to) != 0;
        (!failed && found.stx_mask & libc::STATX_MNT_ID != 0).then_some(found.stx_mnt_id)
    }
}

/// The other systems bind no folder to a second place, so the device number tells their mounts apart.
#[cfg(not(target_os = "linux"))]
pub fn at(_folder: &impl AsRawFd, _name: &CStr) -> Option<u64> {
    Some(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;

    #[test]
    fn a_file_shares_the_mount_of_its_folder_and_not_that_of_another_file_system() {
        let folder = std::env::temp_dir().join(format!("evermatter-mount-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("a"), "x").unwrap();
        let open = File::open(&folder).unwrap();
        let own = of(&open);
        assert!(own.is_some());
        assert_eq!(at(&open, c"a"), own);
        assert_eq!(of(&File::open(folder.join("a")).unwrap()), own);
        if cfg!(target_os = "linux") {
            assert_eq!(at(&open, c"b"), None, "a name that is not there");
            assert_ne!(of(&File::open("/proc").unwrap()), own);
        }
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
