//! Versioned workload operations using the local or shared revisioned store.
mod postgres;
// Use the same SHA-256 paths and record format as the original gateway.
use crate::{bearer, json_reply, parse_input, read_json, send, App, Fault, Reply, Req, Result};
use ring::{
    digest,
    rand::{SecureRandom, SystemRandom},
};
use serde_json::{json, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    sync::{Arc, LazyLock, Mutex},
};

const MAX_INTEGER: u64 = 9_007_199_254_740_991;
const GET: &str = "workload.config.get";
const SET: &str = "workload.config.set";
const VERIFY_PATH: &str = "/api/v1/internal/workload/verify";

fn object<const N: usize>(fields: [(&str, Value); N]) -> Value {
    let names = fields.each_ref().map(|(k, _)| *k);
    let properties: serde_json::Map<_, _> =
        fields.into_iter().map(|(k, v)| (k.into(), v)).collect();
    json!({"type":"object","properties":properties,"required":names.as_slice(),"additionalProperties":false})
}

fn integer(min: u64) -> Value {
    json!({"type":"integer","minimum":min,"maximum":MAX_INTEGER})
}

struct Operation {
    name: &'static str,
    path: &'static str,
    capability: &'static str,
    input: Value,
    output: Value,
}

static RECORD: LazyLock<Value> = LazyLock::new(|| {
    object([
        ("revision", integer(1)),
        (
            "configuration",
            object([("cpu_millicores", integer(1)), ("memory_bytes", integer(1))]),
        ),
    ])
});
static OPERATIONS: LazyLock<[Operation; 2]> = LazyLock::new(|| {
    [
        Operation {
            name: GET,
            path: "/gateway/v1/query",
            capability: "gateway.config.read",
            input: object([]),
            output: json!({"oneOf":[object([("revision",json!({"const":0})),("configuration",json!({"type":"null"}))]), *RECORD]}),
        },
        Operation {
            name: SET,
            path: "/gateway/v1/command",
            capability: "gateway.config.write",
            input: object([
                ("expected_revision", integer(0)),
                (
                    "configuration",
                    RECORD["properties"]["configuration"].clone(),
                ),
            ]),
            output: json!({"oneOf":[*RECORD]}),
        },
    ]
});

fn envelope(operation: Value, field: &str, payload: Value) -> Value {
    object([
        ("version", json!({"const":1})),
        ("schema_version", json!({"const":1})),
        ("operation", operation),
        (
            "shard_id",
            json!({"type":"string","maxLength":255,"pattern":r"^[A-Za-z0-9][A-Za-z0-9._:-]*(?![\s\S])"}),
        ),
        (field, payload),
    ])
}
static ENVELOPE: LazyLock<Value> = LazyLock::new(|| {
    envelope(
        json!({"type":"string","minLength":1,"maxLength":64}),
        "input",
        json!({"type":"object"}),
    )
});

pub fn schema() -> Value {
    let operations: Vec<_> = OPERATIONS
        .iter()
        .map(|op| {
            let interface = |name, value: &Value| {
                let mut schema = envelope(json!({"const":op.name}), name, value.clone());
                schema["$schema"] = json!("https://json-schema.org/draft/2020-12/schema");
                schema
            };
            json!({
                "operation":op.name,"kind":op.path.trim_start_matches("/gateway/v1/"),
                "path":op.path,"capability":op.capability,
                "request_schema":interface("input",&op.input),
                "response_schema":interface("data",&op.output)
            })
        })
        .collect();
    json!({"version":1,"schema_version":1,"operations":operations})
}

// JSON Schema treats 1.0 and 1 as the same integer. Keep the safe range for JS clients.
fn integral(value: &Value) -> Option<i64> {
    let n = value.as_f64()?;
    (n.is_finite() && n.fract() == 0. && n.abs() <= MAX_INTEGER as f64).then_some(n as i64)
}

// Only the schema vocabulary emitted above is accepted. No schema comes from a caller.
fn conforms(value: &Value, schema: &Value) -> bool {
    if let Some(constant) = schema.get("const") {
        return value == constant || (constant.is_number() && integral(value) == constant.as_i64());
    }
    if let Some(choices) = schema["oneOf"].as_array() {
        return choices.iter().filter(|test| conforms(value, test)).count() == 1;
    }
    match schema["type"].as_str() {
        Some("object") => value.as_object().is_some_and(|map| {
            schema["properties"].as_object().is_none_or(|fields| {
                fields.len() == map.len()
                    && fields
                        .iter()
                        .all(|(k, ty)| map.get(k).is_some_and(|v| conforms(v, ty)))
            })
        }),
        Some("integer") => {
            integral(value).is_some_and(|n| n >= schema["minimum"].as_i64().unwrap_or(0))
        }
        Some("null") => value.is_null(),
        Some("string") => value.as_str().is_some_and(|s| {
            (schema["minLength"].as_u64().unwrap_or(0)
                ..=schema["maxLength"].as_u64().unwrap_or(255))
                .contains(&(s.len() as u64))
                && (schema.get("pattern").is_none()
                    || (!s.is_empty()
                        && s.bytes().enumerate().all(|(i, b)| {
                            b.is_ascii_alphanumeric() || (i > 0 && b"._:-".contains(&b))
                        })))
        }),
        _ => false,
    }
}

fn operation(path: &str, body: &Value) -> Result<&'static Operation> {
    if ["version", "schema_version"]
        .iter()
        .any(|k| integral(&body[*k]).is_some_and(|n| n != 1))
    {
        return Err(Fault::new(
            400,
            "unsupported_version",
            "The request must use the supported API and schema versions.",
        ));
    }
    let invalid = || {
        Fault::new(
            400,
            "invalid_request",
            "The request does not match the operation schema.",
        )
    };
    if !conforms(body, &ENVELOPE) {
        return Err(invalid());
    }
    let op = OPERATIONS
        .iter()
        .find(|op| body["operation"] == op.name)
        .ok_or_else(|| Fault::new(404, "unknown_operation", "The operation does not exist."))?;
    if path != op.path {
        return Err(Fault::new(
            400,
            "wrong_operation_kind",
            "Use the endpoint declared in the operation mapping.",
        ));
    }
    if !conforms(&body["input"], &op.input) {
        return Err(invalid());
    }
    Ok(op)
}

fn state_fault() -> Fault {
    Fault::new(
        503,
        "state_unavailable",
        "Workload configuration state is unavailable.",
    )
}
fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn write_temp(directory: &Path, record: &[u8]) -> Result<PathBuf> {
    let mut random = [0u8; 16];
    SystemRandom::new()
        .fill(&mut random)
        .map_err(|_| state_fault())?;
    let temp = directory.join(format!(".gateway-{}.tmp", hex(&random)));
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options
        .write(true)
        .create_new(true)
        .open(&temp)
        .map_err(|_| state_fault())?;
    if file
        .write_all(record)
        .and_then(|_| file.sync_all())
        .is_err()
    {
        drop(file);
        let _ = fs::remove_file(temp);
        return Err(state_fault());
    }
    Ok(temp)
}

fn read_record(path: &Path) -> Result<Value> {
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    if path.is_symlink() {
        return Err(state_fault());
    }
    let file = match options.read(true).open(path) {
        Ok(file) => file,
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            return Ok(json!({"revision":0,"configuration":null}))
        }
        _ => return Err(state_fault()),
    };
    let meta = file.metadata().map_err(|_| state_fault())?;
    if !meta.is_file() || meta.len() > 4096 {
        return Err(state_fault());
    }
    let mut bytes = Vec::new();
    file.take(4097)
        .read_to_end(&mut bytes)
        .map_err(|_| state_fault())?;
    if bytes.len() > 4096 {
        return Err(state_fault());
    }
    let record = read_json(&bytes).map_err(|_| state_fault())?;
    if !conforms(&record, &RECORD) {
        return Err(state_fault());
    }
    Ok(record)
}

#[derive(Clone)]
pub struct State(Arc<Mutex<PathBuf>>);

impl State {
    pub fn new(directory: &str) -> Result<Self> {
        let path = Path::new(directory);
        if directory.is_empty() || path.is_symlink() {
            return Err(state_fault());
        }
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder
            .recursive(true)
            .create(path)
            .map_err(|_| state_fault())?;
        fs::remove_file(write_temp(path, &[])?).map_err(|_| state_fault())?;
        Ok(Self(Arc::new(Mutex::new(path.to_path_buf()))))
    }

    fn apply(&self, shard: &str, update: Option<&Value>) -> Result<Value> {
        let key = digest::digest(&digest::SHA256, shard.as_bytes());
        let directory = self.0.lock().map_err(|_| state_fault())?;
        let path = directory.join(format!("{}.json", hex(key.as_ref())));
        let current = read_record(&path)?;
        let Some(input) = update else {
            return Ok(current);
        };
        let revision = integral(&current["revision"]).ok_or_else(state_fault)?;
        if integral(&input["expected_revision"]) != Some(revision) {
            return Err(conflict(revision as u64));
        }
        let configuration = &input["configuration"];
        if ["cpu_millicores", "memory_bytes"]
            .iter()
            .all(|k| integral(&current["configuration"][*k]) == integral(&configuration[*k]))
        {
            return Ok(current);
        }
        if revision == MAX_INTEGER as i64 {
            return Err(exhausted());
        }
        let next = json!({"revision":revision+1,"configuration":configuration});
        let temp = write_temp(&directory, format!("{next}\n").as_bytes())?;
        if fs::rename(&temp, &path).is_err() {
            let _ = fs::remove_file(&temp);
            return Err(state_fault());
        }
        #[cfg(unix)]
        File::open(&*directory)
            .and_then(|f| f.sync_all())
            .map_err(|_| state_fault())?;
        Ok(next)
    }
}

fn conflict(current: u64) -> Fault {
    let mut fault = Fault::new(
        409,
        "revision_conflict",
        "The expected revision differs from the current revision.",
    );
    fault.details = json!({"current_revision":current});
    fault
}

fn exhausted() -> Fault {
    Fault::new(
        409,
        "revision_exhausted",
        "The configuration revision limit has been reached.",
    )
}

pub(crate) enum Store {
    Local(State),
    Shared(Arc<postgres::Shared>),
    Replica,
}

impl Store {
    pub(crate) fn new(shard: &str) -> Result<Self> {
        let cluster = crate::env("GATEWAY_WORKLOAD_CLUSTER");
        let path = crate::env("GATEWAY_WORKLOAD_PG_CONFIG");
        match crate::setting("GATEWAY_ROLE", "primary").as_str() {
            "shared" if !shard.is_empty() => {
                let slots = crate::number("GATEWAY_WORKLOAD_CONNECTIONS", 4, 1, 32)?;
                Ok(Self::Shared(postgres::Shared::new(
                    cluster,
                    Path::new(&path),
                    slots,
                )?))
            }
            _ if !cluster.is_empty() || !path.is_empty() => Err(crate::invalid()),
            "primary" => Ok(Self::Local(State::new(&crate::env(
                "GATEWAY_STATE_DIRECTORY",
            ))?)),
            "replica" => Ok(Self::Replica),
            _ => Err(crate::invalid()),
        }
    }

    pub(crate) async fn start(&self) {
        if let Self::Shared(pg) = self {
            pg.clone().start().await;
        }
    }

    pub(crate) fn identify(&self, headers: &mut hyper::HeaderMap) -> Result<()> {
        let role = match self {
            Self::Shared(pg) => {
                headers.insert(
                    "x-nova-workload-cluster",
                    pg.cluster.parse().map_err(|_| crate::invalid())?,
                );
                headers.insert(
                    "x-nova-workload-ready",
                    hyper::header::HeaderValue::from_static(if pg.ready() { "1" } else { "0" }),
                );
                "shared"
            }
            Self::Local(_) => "primary",
            Self::Replica => "replica",
        };
        headers.insert(
            "x-nova-gateway-role",
            hyper::header::HeaderValue::from_static(role),
        );
        Ok(())
    }

    fn check(&self, req: &Req) -> Result<()> {
        let cluster = match self {
            Self::Shared(pg) => Some(pg.cluster.as_bytes()),
            Self::Local(_) => None,
            Self::Replica => {
                return Err(Fault::new(
                    503,
                    "primary_required",
                    "Workload state is served by the primary gateway.",
                ))
            }
        };
        if !req
            .headers()
            .get_all("x-nova-workload-cluster")
            .iter()
            .map(|v| v.as_bytes())
            .eq(cluster)
        {
            return Err(state_fault());
        }
        Ok(())
    }
}

fn unavailable() -> Fault {
    Fault::new(
        503,
        "authority_unavailable",
        "Workload authorization is unavailable.",
    )
}

fn authorize(status: u16, body: &[u8]) -> Result<()> {
    let denied = || {
        Fault::new(
            403,
            "forbidden",
            "The workload is not authorized for this Shard and operation.",
        )
    };
    match status {
        401 | 403 | 422 => return Err(denied()),
        200 => {}
        _ => return Err(unavailable()),
    }
    let decision = read_json(body).map_err(|_| unavailable())?;
    match decision["allowed"].as_bool() {
        Some(false) => Err(denied()),
        Some(true) if decision["token_allowed"] == true && decision["profile_allowed"] == true => {
            Ok(())
        }
        _ => Err(unavailable()),
    }
}

pub async fn execute(app: &App, req: &Req) -> Result<Reply> {
    let token = bearer(req)?;
    app.workload.check(req)?;
    let body = parse_input(req)?;
    let op = operation(req.uri().path(), &body)?;
    let shard = body["shard_id"].as_str().ok_or_else(state_fault)?;
    let check = hyper::Request::post(VERIFY_PATH)
        .header("authorization", format!("Bearer {token}"))
        .header("x-infra-authority", &app.credential)
        .header("accept", "application/json")
        .header("content-type", "application/json")
        .body(
            json!({"shard_id":shard,"capability":op.capability})
                .to_string()
                .into_bytes(),
        )
        .map_err(|_| unavailable())?;
    let verdict = send(app, &app.authority, check, 3000, 2048)
        .await
        .map_err(|_| unavailable())?;
    authorize(verdict.status().as_u16(), verdict.body())?;
    let update = (op.name == SET).then_some(&body["input"]);
    let data = match &app.workload {
        Store::Shared(pg) => pg.apply(shard, update).await?,
        Store::Local(state) => {
            let state = state.clone();
            let key = shard.to_owned();
            let input = update.cloned();
            tokio::task::spawn_blocking(move || state.apply(&key, input.as_ref()))
                .await
                .map_err(|_| state_fault())??
        }
        Store::Replica => return Err(state_fault()),
    };
    Ok(json_reply(
        200,
        json!({"version":1,"schema_version":1,"operation":op.name,"shard_id":shard,"data":data}),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    const SHARD: &str = "infra.auth-api";
    fn request(name: &str, input: Value) -> Value {
        json!({"operation":name,"input":input,"version":1,"schema_version":1,"shard_id":SHARD})
    }
    fn update(revision: u64, cpu: u64) -> Value {
        json!({"expected_revision":revision,"configuration":{"cpu_millicores":cpu,"memory_bytes":536870912}})
    }

    #[test]
    fn published_schemas_match_dispatch_and_reject_malformed_requests() {
        let catalog = schema();
        assert_eq!(catalog["schema_version"], 1);
        let entries = catalog["operations"].as_array().unwrap();
        assert_eq!(entries.len(), 2);
        let query = request(GET, json!({}));
        let set = request(SET, update(0, 500));
        for (i, payload) in [&query, &set].into_iter().enumerate() {
            let row = &entries[i];
            let path = row["path"].as_str().unwrap();
            let op = operation(path, payload).ok().unwrap();
            assert!(conforms(payload, &row["request_schema"]));
            assert_eq!(row["capability"], op.capability);
            let mismatch = operation(entries[1 - i]["path"].as_str().unwrap(), payload)
                .err()
                .unwrap();
            assert_eq!(mismatch.code, "wrong_operation_kind");
            let mut output = payload.clone();
            output.as_object_mut().unwrap().remove("input");
            output["data"] = if i == 0 {
                json!({"revision":0,"configuration":null})
            } else {
                json!({"revision":1,"configuration":set["input"]["configuration"]})
            };
            assert!(conforms(&output, &row["response_schema"]));
        }
        let path = "/gateway/v1/query";
        for (key, value, reason) in [
            ("schema_version", json!(2), "unsupported_version"),
            ("version", json!("1"), "invalid_request"),
            ("shard_id", json!("../foreign"), "invalid_request"),
            ("operation", json!("unknown.operation"), "unknown_operation"),
            (
                "input",
                json!({"url":"https://unexpected.example"}),
                "invalid_request",
            ),
        ] {
            let mut bad = query.clone();
            bad[key] = value;
            assert_eq!(operation(path, &bad).err().unwrap().code, reason);
        }
        for cpu in [json!(0), json!(1.25), json!(MAX_INTEGER + 1)] {
            let mut body = set.clone();
            body["input"]["configuration"]["cpu_millicores"] = cpu;
            assert!(operation("/gateway/v1/command", &body).is_err());
        }
    }

    #[test]
    fn fail_closed_authorization_requires_both_claim_and_profile() {
        for status in [401, 403, 422] {
            assert_eq!(authorize(status, b"").err().unwrap().status, 403);
        }
        assert_eq!(authorize(503, b"").err().unwrap().status, 503);
        assert_eq!(
            authorize(200, br#"{"allowed":false}"#)
                .err()
                .unwrap()
                .status,
            403
        );
        assert_eq!(
            authorize(200, br#"{"allowed":true}"#).err().unwrap().status,
            503
        );
        assert!(authorize(
            200,
            br#"{"allowed":true,"token_allowed":true,"profile_allowed":false}"#
        )
        .is_err());
        assert!(authorize(
            200,
            br#"{"allowed":true,"token_allowed":true,"profile_allowed":true}"#
        )
        .is_ok());
    }

    #[test]
    fn concurrent_writes_persist_and_recover_legacy_records() {
        let mut bytes = [0u8; 16];
        SystemRandom::new().fill(&mut bytes).unwrap();
        let dir = std::env::temp_dir().join(format!("nova-gateway-{}", hex(&bytes)));
        let start = || State::new(dir.to_str().unwrap()).ok().unwrap();
        let state = start();
        let empty = json!({"revision":0,"configuration":null});
        assert_eq!(state.apply(SHARD, None).ok(), Some(empty.clone()));
        let mut results = std::thread::scope(|scope| {
            let writes = [500, 750].map(|cpu| {
                let state = state.clone();
                scope.spawn(move || state.apply(SHARD, Some(&update(0, cpu))))
            });
            writes.map(|t| t.join().unwrap())
        });
        results.sort_by_key(|r| r.is_err());
        let [first, second] = results;
        let stored = first.ok().unwrap();
        let conflict = second.err().unwrap();
        assert_eq!(conflict.status, 409);
        assert_eq!(conflict.code, "revision_conflict");
        assert_eq!(conflict.details["current_revision"], 1);
        let restarted = start();
        assert_eq!(restarted.apply(SHARD, None).ok(), Some(stored.clone()));
        assert_eq!(restarted.apply("infra.other", None).ok(), Some(empty));
        let unchanged = json!({"expected_revision":1,"configuration":stored["configuration"]});
        assert_eq!(restarted.apply(SHARD, Some(&unchanged)).ok(), Some(stored));
        assert_eq!(
            restarted.apply(SHARD, Some(&update(1, 1000))).ok().unwrap()["revision"],
            2
        );
        let file =
            dir.join("dae35704346ddd53af24d047dce0910a350f675ac6060c497b11544ebce30e39.json");
        assert!(file.is_file());
        fs::write(&file, b"{bad json").unwrap();
        assert_eq!(
            state.apply(SHARD, None).err().unwrap().code,
            "state_unavailable"
        );
        fs::write(&file, vec![b' '; 4097]).unwrap();
        assert!(state.apply(SHARD, None).is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}
