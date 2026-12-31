//! Ownership: request and callback result are borrowed. The caller releases the
//! returned JSON string via nova_canvas_free. No Rust objects cross the ABI.
use super::{collection, screen};
use serde_json::Value;
use std::{
    ffi::{CStr, CString, c_char, c_void},
    panic::catch_unwind,
    ptr,
};

type Tick = unsafe extern "C" fn(*mut c_void, *const c_char) -> *const c_char;

#[unsafe(no_mangle)]
unsafe extern "C" fn nova_canvas_run(
    model: *const c_char,
    context: *mut c_void,
    tick: Option<Tick>,
) -> *mut c_char {
    catch_unwind(|| {
        if model.is_null() {
            return None;
        }
        // SAFETY: RunCanvas holds its null-terminated request through this call.
        let bytes = unsafe { CStr::from_ptr(model) }.to_bytes();
        let data: Value = serde_json::from_slice(bytes).ok()?;
        if !data.is_object() {
            return None;
        }
        let mut failed = false;
        let mut update = |event: &Value| {
            let Some(callback) = tick else {
                return Value::Null;
            };
            let response = (|| {
                let request = CString::new(event.to_string()).ok()?;
                // SAFETY: callback and context are owned by this synchronous
                // call. The reply is valid until the next callback.
                let reply = unsafe { callback(context, request.as_ptr()) };
                if reply.is_null() {
                    return None;
                }
                // SAFETY: the C++ adapter returns context.reply.c_str().
                serde_json::from_slice::<Value>(unsafe { CStr::from_ptr(reply) }.to_bytes()).ok()
            })();
            response.unwrap_or_else(|| {
                failed = true;
                serde_json::json!({"exit":"esc"})
            })
        };
        let result = if data["kind"] == "collection" {
            collection::run(data, &mut update)
        } else {
            screen(data, &mut update)
        }
        .ok()?;
        if failed {
            return None;
        }
        Some(CString::new(result.to_string()).ok()?.into_raw())
    })
    .ok()
    .flatten()
    .unwrap_or(ptr::null_mut())
}
#[unsafe(no_mangle)]
unsafe extern "C" fn nova_canvas_free(p: *mut c_char) {
    if !p.is_null() {
        // SAFETY: unique_ptr in RunCanvas drops this allocation exactly once.
        unsafe { drop(CString::from_raw(p)) };
    }
}
