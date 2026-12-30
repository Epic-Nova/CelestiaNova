use celestia_sdk::{
    dependencies::Dependencies,
    valve::{Denial, Endpoint, Valve},
};
use std::{net::IpAddr, slice, sync::Mutex};

const POLICIES:&str="gateway-read\ngateway-write\nauth-attempt-limit\ngateway-probe\ngateway-command\ngateway-query\ngateway-expensive\ngateway-pressure\ngateway-worker\n";
static CALLS: Mutex<Vec<String>> = Mutex::new(Vec::new());

unsafe extern "C" fn policy(
    _: *const u8,
    _: usize,
    op: *const u8,
    m: usize,
    input: *const u8,
    n: usize,
    out: *mut u8,
    cap: usize,
) -> isize {
    // All buffers belong to the SDK for the duration of this call only.
    let op = unsafe { slice::from_raw_parts(op, m) };
    let request = String::from_utf8_lossy(unsafe { slice::from_raw_parts(input, n) });
    let reply = match op {
        b"valve.policies.v1" => POLICIES,
        b"valve.check.v1" => {
            CALLS.lock().unwrap().push(request.to_string());
            if request.starts_with("gateway-pressure\n") {
                "2"
            } else {
                "0"
            }
        }
        _ => return -2,
    };
    if cap < reply.len() {
        return -3;
    }
    unsafe { std::ptr::copy_nonoverlapping(reply.as_ptr(), out, reply.len()) };
    reply.len() as isize
}

unsafe extern "C" fn missing(
    _: *const u8,
    _: usize,
    _: *const u8,
    _: usize,
    _: *const u8,
    _: usize,
    _: *mut u8,
    _: usize,
) -> isize {
    0
}

#[test]
fn pressure_is_additive_and_never_uses_client_secrets() {
    // Both callbacks have static lifetime and may run on any worker.
    assert!(Valve::required(unsafe { Dependencies::new(missing) }).is_err());
    let valve = Valve::required(unsafe { Dependencies::new(policy) }).unwrap();
    let client: IpAddr = "2001:db8:0:1::a".parse().unwrap();
    assert_eq!(valve.admit(Endpoint::Query, client, true, false), Ok(()));
    assert_eq!(valve.admit(Endpoint::Command, client, false, false), Ok(()));
    assert_eq!(
        valve.admit(Endpoint::Command, client, true, false),
        Err(Denial::Retry(2))
    );
    assert_eq!(
        valve.admit(Endpoint::Credentials, client, true, true),
        Ok(())
    );
    assert_eq!(valve.admit(Endpoint::Probe, client, true, true), Ok(()));
    assert_eq!(
        *CALLS.lock().unwrap(),
        [
            "gateway-query\n2001:db8:0:1::",
            "gateway-command\n2001:db8:0:1::",
            "gateway-command\n2001:db8:0:1::",
            "gateway-pressure\n2001:db8:0:1::",
            "gateway-worker\nauth-attempt-limit",
            "gateway-probe\n2001:db8:0:1::",
        ]
    );
}
