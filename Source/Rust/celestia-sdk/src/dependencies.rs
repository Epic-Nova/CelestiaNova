//! Optional v2 call table. The host checks both dependency and operation.
//! The table contains only a function pointer, never native object addresses.
use std::ffi::c_void;
pub type Invoke = unsafe extern "C" fn(
    *const u8,
    usize,
    *const u8,
    usize,
    *const u8,
    usize,
    *mut u8,
    usize,
) -> isize;

#[derive(Clone, Copy)]
#[repr(C)]
pub struct Dependencies {
    version: u32,
    size: u32,
    invoke: Invoke,
}

#[derive(Debug, PartialEq, Eq)]
pub enum CallError {
    Unavailable,
    Invalid,
    TooLarge,
    Rejected,
}

impl Dependencies {
    /// # Safety
    /// The callback is owned by this extension, remains valid through unload
    /// and may be used on multiple threads until the service has joined them.
    pub unsafe fn new(invoke: Invoke) -> Self {
        Self {
            version: 2,
            size: std::mem::size_of::<Self>() as u32,
            invoke,
        }
    }
    pub fn call(
        &self,
        dependency: &str,
        operation: &str,
        payload: &[u8],
        capacity: usize,
    ) -> Result<Vec<u8>, CallError> {
        if self.version != 2
            || self.size as usize != std::mem::size_of::<Self>()
            || [dependency, operation].iter().any(|s| {
                s.is_empty()
                    || s.len() > 128
                    || !s
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
            })
        {
            return Err(CallError::Invalid);
        }
        if payload.len() > 1024 * 1024 || capacity > 1024 * 1024 {
            return Err(CallError::TooLarge);
        }
        // Single dispatch, even if an operation changes the provider's state.
        let mut result = vec![0; capacity];
        let n = unsafe {
            (self.invoke)(
                dependency.as_ptr(),
                dependency.len(),
                operation.as_ptr(),
                operation.len(),
                payload.as_ptr(),
                payload.len(),
                result.as_mut_ptr(),
                capacity,
            )
        };
        match n {
            -1 => Err(CallError::Unavailable),
            -2 => Err(CallError::Rejected),
            _ if n < 0 || n as usize > capacity => Err(CallError::TooLarge),
            _ => {
                result.truncate(n as usize);
                Ok(result)
            }
        }
    }
}

pub trait Extension: Send + Sync + 'static {
    fn start(host: Dependencies) -> Result<Self, String>
    where
        Self: Sized;
    fn health(&self) -> (bool, String);
    fn invoke(&self, _caller: &str, _operation: &str, _payload: &[u8]) -> Option<Vec<u8>> {
        None
    }
}

/// # Safety
/// Caller owns a valid v2 table and must join all service threads before unload.
pub unsafe fn create<S: Extension>(host: *const Dependencies) -> *mut c_void {
    std::panic::catch_unwind(|| {
        let api = unsafe { host.as_ref() }?;
        if api.version != 2 || api.size as usize != std::mem::size_of::<Dependencies>() {
            return None;
        }
        Some(Box::into_raw(Box::new(S::start(*api).ok()?)).cast())
    })
    .ok()
    .flatten()
    .unwrap_or(std::ptr::null_mut())
}

#[macro_export]
macro_rules! export_extension {
    ($service:ty) => {
        #[no_mangle]
        pub unsafe extern "C" fn nova_rust_start_v2(
            host: *const $crate::dependencies::Dependencies,
        ) -> *mut std::ffi::c_void {
            unsafe { $crate::dependencies::create::<$service>(host) }
        }
        #[no_mangle]
        pub unsafe extern "C" fn nova_rust_call_v2(
            handle: *const std::ffi::c_void,
            caller: *const u8,
            clen: usize,
            op: *const u8,
            olen: usize,
            input: *const u8,
            n: usize,
            output: *mut u8,
            cap: usize,
        ) -> isize {
            if handle.is_null()
                || caller.is_null()
                || op.is_null()
                || input.is_null()
                || output.is_null()
                || clen > 128
                || olen > 128
                || n > 1048576
                || cap > 1048576
            {
                return -2;
            }
            std::panic::catch_unwind(|| {
                let svc = unsafe { &*handle.cast::<$service>() };
                let Ok(c) =
                    std::str::from_utf8(unsafe { std::slice::from_raw_parts(caller, clen) })
                else {
                    return -2;
                };
                let Ok(o) = std::str::from_utf8(unsafe { std::slice::from_raw_parts(op, olen) })
                else {
                    return -2;
                };
                let Some(v) =
                    <$service as $crate::dependencies::Extension>::invoke(svc, c, o, unsafe {
                        std::slice::from_raw_parts(input, n)
                    })
                else {
                    return -2;
                };
                if v.len() > cap {
                    return -3;
                }
                unsafe { std::ptr::copy_nonoverlapping(v.as_ptr(), output, v.len()) };
                v.len() as isize
            })
            .unwrap_or(-2)
        }
        $crate::export_lifecycle!($service, $crate::dependencies::Extension);
    };
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};
    static CALLS: AtomicU32 = AtomicU32::new(0);
    struct Reader;
    impl Extension for Reader {
        fn start(_host: Dependencies) -> Result<Self, String> {
            Ok(Self)
        }
        fn health(&self) -> (bool, String) {
            (true, "live".to_owned())
        }
        fn invoke(&self, caller: &str, op: &str, data: &[u8]) -> Option<Vec<u8>> {
            (caller == "gateway" && op == "lookup.v1").then(|| data.to_vec())
        }
    }
    crate::export_extension!(Reader);

    unsafe extern "C" fn echo(
        _: *const u8,
        _: usize,
        _: *const u8,
        _: usize,
        input: *const u8,
        n: usize,
        out: *mut u8,
        cap: usize,
    ) -> isize {
        CALLS.fetch_add(1, Ordering::Relaxed);
        if n > cap {
            return -3;
        }
        unsafe { std::ptr::copy_nonoverlapping(input, out, n) };
        n as isize
    }
    #[test]
    fn bounded_buffer_never_repeats_a_call() {
        let api = unsafe { Dependencies::new(echo) };
        assert_eq!(
            api.call("demo", "lookup.v1", b"data", 4),
            Ok(b"data".to_vec())
        );
        assert_eq!(
            api.call("demo", "lookup.v1", b"data", 3),
            Err(CallError::TooLarge)
        );
        assert_eq!(
            api.call("demo", "lookup\0.v1", b"", 3),
            Err(CallError::Invalid)
        );
        assert_eq!(CALLS.load(Ordering::Relaxed), 2);
    }
    #[test]
    fn lifecycle_checks_abi_caller_action_and_capacity() {
        let mut api = unsafe { Dependencies::new(echo) };
        api.version = 1;
        unsafe {
            assert!(nova_rust_start_v2(&api).is_null());
            api.version = 2;
            let instance = nova_rust_start_v2(&api);
            assert!(!instance.is_null());
            let mut out = [0u8; 32];
            assert_eq!(nova_rust_health_v1(instance, out.as_mut_ptr(), 32), 1);
            assert_eq!(&out[..5], b"live\0");
            for (who, op, n, expected) in [
                ("gateway", "lookup.v1", 4, 4),
                ("other", "lookup.v1", 4, -2),
                ("gateway", "bad", 4, -2),
                ("gateway", "lookup.v1", 2, -3),
            ] {
                assert_eq!(
                    nova_rust_call_v2(
                        instance,
                        who.as_ptr(),
                        who.len(),
                        op.as_ptr(),
                        op.len(),
                        b"data".as_ptr(),
                        4,
                        out.as_mut_ptr(),
                        n
                    ),
                    expected
                );
            }
            nova_rust_stop_v1(instance);
        }
    }
}
