//! Only a hint to reread the entire authenticated local snapshot. Watching
//! the directory survives rename(2) publication. Timers cover lost events,
//! unavailable inotify, replaced directories and expiry with no writes.
use std::time::Duration;

#[cfg(target_os = "linux")]
mod linux {
    use std::{
        ffi::CString,
        io,
        os::{
            fd::{AsRawFd, FromRawFd, OwnedFd},
            unix::ffi::OsStrExt,
        },
        path::Path,
    };
    use tokio::io::unix::AsyncFd;

    pub struct Watch(AsyncFd<OwnedFd>);

    impl Watch {
        pub fn open(path: &str) -> Option<Watch> {
            let dir = CString::new(Path::new(path).parent()?.as_os_str().as_bytes()).ok()?;
            // SAFETY: this syscall takes only the flags. A successful descriptor
            // has a single owner and is closed even when registration fails.
            let raw = unsafe { libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC) };
            if raw < 0 {
                return None;
            }
            let fd = unsafe { OwnedFd::from_raw_fd(raw) };
            let mask = libc::IN_MOVED_TO
                | libc::IN_MOVED_FROM
                | libc::IN_CLOSE_WRITE
                | libc::IN_DELETE
                | libc::IN_ATTRIB
                | libc::IN_DELETE_SELF
                | libc::IN_MOVE_SELF
                | libc::IN_ONLYDIR
                | libc::IN_DONT_FOLLOW;
            // SAFETY: both the descriptor and terminated path outlive the syscall.
            if unsafe { libc::inotify_add_watch(fd.as_raw_fd(), dir.as_ptr(), mask) } < 0 {
                return None;
            }
            // SAFETY: AsyncFd takes exclusive ownership of the OwnedFd,
            // which is never replaced, transferred or closed while registered.
            let descriptor = unsafe { AsyncFd::register(fd) }.ok()?;
            Some(Watch(descriptor))
        }

        pub async fn changed(&self) -> io::Result<()> {
            let mut events = [0u8; 4096];
            loop {
                let mut ready = self.0.readable().await?;
                let read = ready.try_io(|inner| {
                    // SAFETY: the nonblocking file descriptor is borrowed. The
                    // kernel may write only into the supplied writable array.
                    let n = unsafe {
                        libc::read(inner.as_raw_fd(), events.as_mut_ptr().cast(), events.len())
                    };
                    if n > 0 {
                        Ok(())
                    } else {
                        Err(io::Error::last_os_error())
                    }
                });
                if let Ok(result) = read {
                    return result;
                }
            }
        }
    }
}

pub struct Changes {
    #[cfg(target_os = "linux")]
    watch: Option<linux::Watch>,
}

impl Changes {
    pub fn new(_path: &str) -> Self {
        Self {
            #[cfg(target_os = "linux")]
            watch: linux::Watch::open(_path),
        }
    }

    pub async fn wait(&mut self) -> bool {
        let interval = Duration::from_millis(200);
        #[cfg(target_os = "linux")]
        if let Some(watch) = &self.watch {
            match tokio::time::timeout(interval, watch.changed()).await {
                Ok(Ok(())) => {
                    // Bound reloads when multiple files change in the same commit.
                    tokio::time::sleep(Duration::from_millis(5)).await;
                    return true;
                }
                Ok(Err(_)) => self.watch = None,
                Err(_) => return false,
            }
        }
        tokio::time::sleep(interval).await;
        false
    }
}
