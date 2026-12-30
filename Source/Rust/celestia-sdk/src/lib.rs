//! Versioned boundary to Celestia's native module factory. Pointers borrowed
//! during startup never become part of a running service.
use std::ffi::c_void;
use std::marker::PhantomData;

#[repr(C)]
pub struct HostV1 {
    pub version: u32,
    pub size: u32,
    pub health: unsafe extern "C" fn(*const u8, usize) -> i32,
    pub certificate: unsafe extern "C" fn(*const u8, usize, u32, *mut u8, usize) -> usize,
}

pub struct Host<'a>(&'a HostV1, PhantomData<*mut ()>);
impl Host<'_> {
    pub fn healthy(&self, dependency: &str) -> bool {
        // SAFETY: the C++ host borrows exactly these bytes during this call.
        unsafe { (self.0.health)(dependency.as_ptr(), dependency.len()) == 1 }
    }
    pub fn certificate(&self, name: &str, public: bool) -> Option<(String, String)> {
        let mut out = [0u8; 8192];
        // SAFETY: no host allocation crosses the ABI. Both slices outlive the call.
        let n = unsafe {
            (self.0.certificate)(
                name.as_ptr(),
                name.len(),
                public as u32,
                out.as_mut_ptr(),
                out.len(),
            )
        };
        let (chain, key) = std::str::from_utf8(out.get(..n)?).ok()?.split_once('\0')?;
        Some((chain.to_owned(), key.to_owned()))
    }
}

pub trait Service: Send + Sync + 'static {
    fn start(host: Host<'_>) -> Result<Self, String>
    where
        Self: Sized;
    fn health(&self) -> (bool, String);
    // Drop must stop all threads before the shared library unloads.
}

/// # Safety
/// Caller supplies a live v1 host for this call and exclusively owns the returned handle.
pub unsafe fn create<S: Service>(api: *const HostV1) -> *mut c_void {
    std::panic::catch_unwind(|| {
        // SAFETY: the host guarantees a readable HostV1 throughout start.
        let host = unsafe { api.as_ref() }?;
        if host.version != 1 || host.size as usize != std::mem::size_of::<HostV1>() {
            return None;
        }
        let service = S::start(Host(host, PhantomData)).ok()?;
        Some(Box::into_raw(Box::new(service)).cast())
    })
    .ok()
    .flatten()
    .unwrap_or(std::ptr::null_mut())
}

#[macro_export]
macro_rules! export_service {
    ($service:ty) => {
        /// # Safety
        /// Must be called by the v1 adapter with its HostV1 table.
        #[no_mangle]
        pub unsafe extern "C" fn nova_rust_start_v1(
            host: *const $crate::HostV1,
        ) -> *mut std::ffi::c_void {
            unsafe { $crate::create::<$service>(host) }
        }
        $crate::export_lifecycle!($service, $crate::Service);
    };
}
pub mod dependencies;
#[macro_export]
macro_rules! export_lifecycle {
    ($service:ty,$contract:path) => {
        /// # Safety
        /// The handle is live and dst is a writable region of len bytes.
        #[no_mangle]
        pub unsafe extern "C" fn nova_rust_health_v1(
            ptr: *const std::ffi::c_void,
            dst: *mut u8,
            len: usize,
        ) -> i32 {
            if ptr.is_null() || dst.is_null() || len == 0 {
                return -1;
            }
            std::panic::catch_unwind(|| {
                let (ready, msg) =
                    <$service as $contract>::health(unsafe { &*ptr.cast::<$service>() });
                if msg.len() >= len {
                    return -1;
                }
                unsafe {
                    std::ptr::copy_nonoverlapping(msg.as_ptr(), dst, msg.len());
                    *dst.add(msg.len()) = 0;
                }
                ready as i32
            })
            .unwrap_or(-1)
        }
        /// # Safety
        /// Called once per handle, after all calls have completed.
        #[no_mangle]
        pub unsafe extern "C" fn nova_rust_stop_v1(ptr: *mut std::ffi::c_void) {
            if !ptr.is_null() {
                let _ = std::panic::catch_unwind(|| {
                    drop(unsafe { Box::from_raw(ptr.cast::<$service>()) })
                });
            }
        }
    };
}
pub mod valve;
