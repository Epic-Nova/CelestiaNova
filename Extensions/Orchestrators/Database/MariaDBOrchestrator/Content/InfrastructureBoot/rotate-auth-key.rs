//! Offline owner coordinator for the Auth database's Laravel encryption layer.
//! Build on Linux with rustc --edition 2021 -O rotate-auth-key.rs.
//! The host owns the deployment lock, writer isolation, key store and cutover.
//! The Auth adapter owns schema checks, transactions and authenticated encryption.
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::process::{self, Command, Stdio};

const INSTALL: &str = "/usr/local/lib/celestia-owner";
const MAX_REPLY: usize = 1024;
const MAX_SOURCE: u64 = 60 * 1024;
const BLOCKERS: &[&str] = &[
    "input",
    "configuration",
    "schema",
    "owner_activation",
    "device_login",
    "login_challenge",
    "encrypted_jobs",
    "unsupported_data",
    "unreadable",
    "verification",
    "unavailable",
];

#[derive(Debug, PartialEq, Eq)]
struct Failure(i32, &'static str);
type Result<T> = std::result::Result<T, Failure>;
const INPUT: Failure = Failure(2, "input");
const INSTALLATION: Failure = Failure(3, "installation");
const IO: Failure = Failure(4, "transport");
const PROTOCOL: Failure = Failure(5, "protocol");
const INCONSISTENT: Failure = Failure(5, "inconsistent");

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Action {
    Preflight,
    Migrate,
    Resume,
    Verify,
    Rollback,
}

impl Action {
    fn direction<'a>(self, old: &'a str, new: &'a str) -> (&'a str, &'a str) {
        if self == Self::Rollback {
            (new, old)
        } else {
            (old, new)
        }
    }

    fn parse(name: &str) -> Result<Self> {
        match name {
            "preflight" => Ok(Self::Preflight),
            "migrate" => Ok(Self::Migrate),
            "resume" => Ok(Self::Resume),
            "verify" => Ok(Self::Verify),
            "rollback" => Ok(Self::Rollback),
            _ => Err(INPUT),
        }
    }
}

fn valid_key(key: &str) -> bool {
    // Canonical base64 of exactly 32 bytes. Checking the alphabet also makes
    // interpolation into the fixed JSON request unambiguous.
    let bytes = key.as_bytes();
    bytes.len() == 51
        && bytes.starts_with(b"base64:")
        && bytes[50] == b'='
        && b"AEIMQUYcgkosw048".contains(&bytes[49])
        && bytes[7..49]
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || *b == b'+' || *b == b'/')
}

fn credentials(input: &str) -> Result<(&str, &str)> {
    let (old, new) = input
        .strip_suffix('\n')
        .and_then(|s| s.split_once('\n'))
        .ok_or(INPUT)?;
    if valid_key(old) && valid_key(new) && old != new {
        Ok((old, new))
    } else {
        Err(INPUT)
    }
}

fn valid_id(id: &str) -> bool {
    id.len() == 64
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn trusted_source(path: &Path) -> Result<String> {
    let info = fs::symlink_metadata(path).map_err(|_| INSTALLATION)?;
    if !info.is_file()
        || info.uid() != 0
        || info.nlink() != 1
        || info.mode() & 0o022 != 0
        || info.len() > MAX_SOURCE
    {
        return Err(INSTALLATION);
    }
    fs::read_to_string(path).map_err(|_| INSTALLATION)
}

fn assemble(class: &str, script: &str) -> Result<String> {
    let mut source = String::new();
    for file in [class, script] {
        let body = file.strip_prefix("<?php").ok_or(INSTALLATION)?;
        if body.trim().is_empty() || body.contains('\0') || body.contains("?>") {
            return Err(INSTALLATION);
        }
        source.push_str(body);
        source.push('\n');
    }
    Ok(source)
}

fn adapter() -> Result<String> {
    let directory = Path::new(INSTALL);
    let info = fs::symlink_metadata(directory).map_err(|_| INSTALLATION)?;
    if !info.is_dir()
        || info.uid() != 0
        || info.mode() & 0o022 != 0
        || directory.canonicalize().map_err(|_| INSTALLATION)? != directory
    {
        return Err(INSTALLATION);
    }
    assemble(
        &trusted_source(&directory.join("ApplicationKeyRotation.php"))?,
        &trusted_source(&directory.join("rotate-app-key.php"))?,
    )
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Counts {
    old: u64,
    new: u64,
    changed: u64,
}

fn number(text: &str) -> Result<u64> {
    if !text.bytes().all(|b| b.is_ascii_digit()) || (text.len() > 1 && text.starts_with('0')) {
        return Err(PROTOCOL);
    }
    text.parse().map_err(|_| PROTOCOL)
}

// The portable adapter emits a fixed compact JSON record. Accept only the
// agreed field order and shape. Never forward a child diagnostic or row value.
fn response(mode: &str, status: Option<i32>, bytes: &[u8]) -> Result<Counts> {
    match status {
        Some(0) | Some(1) => (),
        Some(124) | Some(137) | Some(143) => return Err(Failure(4, "timeout")),
        _ => return Err(IO),
    }
    let raw = std::str::from_utf8(bytes).map_err(|_| PROTOCOL)?;
    let line = raw.strip_suffix('\n').unwrap_or(raw);
    if status == Some(1) {
        if line.is_empty() {
            return Err(IO);
        }
        let code = line
            .strip_prefix(r#"{"ok":false,"blockers":[""#)
            .and_then(|s| s.strip_suffix(r#""]}"#))
            .ok_or(PROTOCOL)?;
        let reason = BLOCKERS
            .iter()
            .copied()
            .find(|&v| v == code)
            .ok_or(PROTOCOL)?;
        return Err(Failure(1, reason));
    }
    let fields = line
        .strip_prefix(r#"{"ok":true,"mode":""#)
        .and_then(|s| s.strip_prefix(mode))
        .and_then(|s| s.strip_prefix(r#"","old":"#))
        .and_then(|s| s.strip_suffix(r#","blockers":[]}"#))
        .ok_or(PROTOCOL)?;
    let (old, rest) = fields.split_once(r#","new":"#).ok_or(PROTOCOL)?;
    let (new, changed) = rest.split_once(r#","changed":"#).ok_or(PROTOCOL)?;
    Ok(Counts {
        old: number(old)?,
        new: number(new)?,
        changed: number(changed)?,
    })
}

fn exchange(mut command: Command, mode: &str, old: &str, new: &str) -> Result<Counts> {
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| IO)?;
    let result = (|| {
        // Close stdin before reading the reply. The keys never appear in argv,
        // inherited environment, temporary files or the public result.
        writeln!(
            child.stdin.take().ok_or(IO)?,
            r#"{{"mode":"{}","old":"{}","new":"{}"}}"#,
            mode,
            old,
            new
        )
        .map_err(|_| IO)?;
        let mut bytes = Vec::new();
        child
            .stdout
            .take()
            .ok_or(IO)?
            .take(MAX_REPLY as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| IO)?;
        if bytes.len() > MAX_REPLY {
            return Err(PROTOCOL);
        }
        Ok(bytes)
    })();
    if result.is_err() {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| IO)?;
    response(mode, status.code(), &result?)
}

fn docker(id: &str, source: &str) -> Command {
    // Bound the PHP process inside the pinned Alpine replica as well as the
    // Docker client. Killing a host-side docker exec alone can leave a writer.
    let mut cmd = Command::new("/usr/bin/timeout");
    cmd.env_clear().env("PATH", "/usr/bin:/bin").args([
        "--kill-after=5s",
        "120s",
        "/usr/bin/docker",
        "exec",
        "-i",
        "--user",
        "www-data",
        "--workdir",
        "/srv/auth",
        "--env",
        r#"LOG_CHANNEL="null""#,
        id,
        "/bin/busybox",
        "timeout",
        "-k",
        "5",
        "105",
        "/usr/local/bin/php",
        "-d",
        "display_errors=0",
        "-d",
        "log_errors=0",
        "-d",
        "zend.exception_ignore_args=1",
        "-r",
        source,
    ]);
    cmd
}

fn coordinate(action: Action, mut invoke: impl FnMut(&str) -> Result<Counts>) -> Result<u64> {
    if action == Action::Verify {
        let counts = invoke("verify")?;
        if counts.old != 0 || counts.changed != 0 {
            return Err(INCONSISTENT);
        }
        return Ok(counts.new);
    }
    let before = invoke("inspect")?;
    if before.changed != 0 {
        return Err(INCONSISTENT);
    }
    let total = before.old.checked_add(before.new).ok_or(INCONSISTENT)?;
    if action == Action::Preflight {
        return Ok(total);
    }
    if action == Action::Migrate && before.new != 0 {
        return Err(Failure(1, "mixed"));
    }

    // The database itself is the checkpoint. Resume re-inspects both keys,
    // then migrates only remaining old envelopes. Never replay a stale cursor.
    if before.old > 0 {
        let after = invoke("rotate")?;
        if after.old != 0 || after.new != total || after.changed != before.old {
            return Err(INCONSISTENT);
        }
    }
    let verified = invoke("verify")?;
    if verified.old != 0 || verified.new != total || verified.changed != 0 {
        return Err(INCONSISTENT);
    }
    Ok(total)
}

fn run() -> Result<u64> {
    let mut args = env::args_os().skip(1);
    let action = Action::parse(args.next().ok_or(INPUT)?.to_str().ok_or(INPUT)?)?;
    let id = args.next().ok_or(INPUT)?.into_string().map_err(|_| INPUT)?;
    if !valid_id(&id) || args.next().is_some() {
        return Err(INPUT);
    }
    let mut input = String::new();
    io::stdin()
        .take(105)
        .read_to_string(&mut input)
        .map_err(|_| INPUT)?;
    let (old, new) = credentials(&input)?;
    let (from, to) = action.direction(old, new);
    let source = adapter()?;
    coordinate(action, |mode| {
        exchange(docker(&id, &source), mode, from, to)
    })
}

fn main() {
    // All process exits use the bounded public protocol, including panics.
    std::panic::set_hook(Box::new(|_| {}));
    match std::panic::catch_unwind(run).unwrap_or(Err(IO)) {
        Ok(count) => println!("OK {}", count),
        Err(Failure(status, code)) => {
            println!("BLOCKED {}", code);
            process::exit(status);
        }
    }
}

#[cfg(test)]
#[path = "../../Tests/rotation.rs"]
mod tests;
