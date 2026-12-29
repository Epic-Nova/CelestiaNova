//! Private Auth-API invocations. The placement authority returns a host ID;
//! only the operator's roster can bind it to a TLS origin and credential.
use crate::{
    env, json_reply, origin_ok, parse_input, read_json, send_with_ca, App, Fault, Reply, Req,
    Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    fs::File,
    io::Read,
    sync::Mutex,
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;

pub const VERIFY_PATH: &str = "/providers/v1/verify";
pub const ACTION_PATH: &str = "/providers/v1/action";
const ENSURE: &str = "/providers/v1/ensure";
const HOST_VERIFY: &str = "/providers-host/v1/verify";
const HOST_ACTION: &str = "/providers-host/v1/action";
const PREFIX: &str = "com.epicnova.authentication_provider.";
const PASSWORD: &str = "com.epicnova.authentication_provider.password";
const TOTP: &str = "com.epicnova.authentication_provider.totp";
const PREPARE: &str = "credential.prepare";
const DOCUMENT: &str = "recovery.prepare_document";
const BEGIN: &str = "totp.enrollment.begin";
const CONFIRM: &str = "totp.enrollment.confirm";
const REPLY: usize = 2048;
const DOCUMENT_REPLY: usize = 6 * 1024 + 128;

fn invalid_config() -> Fault {
    Fault::new(
        503,
        "invalid_configuration",
        "Invalid Gateway authentication provider routing configuration.",
    )
}
fn unavailable() -> Fault {
    let mut fault = Fault::new(
        503,
        "provider_unavailable",
        "The authentication provider is temporarily unavailable.",
    );
    fault.headers.insert(
        hyper::header::RETRY_AFTER,
        hyper::header::HeaderValue::from_static("2"),
    );
    fault
}

fn read_file(path: &str, limit: usize) -> Result<Vec<u8>> {
    let file = File::open(path).map_err(|_| invalid_config())?;
    if !file
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() <= limit as u64)
    {
        return Err(invalid_config());
    }
    let mut bytes = Vec::new();
    file.take((limit + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| invalid_config())?;
    if bytes.len() > limit {
        return Err(invalid_config());
    }
    Ok(bytes)
}
fn token(value: &str) -> bool {
    value.len() == 43
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_' || c == b'-')
}
fn credential(path: &str) -> Result<String> {
    let mut value = String::from_utf8(read_file(path, 45)?).map_err(|_| invalid_config())?;
    if value.ends_with('\n') {
        value.pop();
    }
    if value.ends_with('\r') {
        value.pop();
    }
    if !token(&value) {
        return Err(invalid_config());
    }
    Ok(format!("Bearer {value}"))
}
fn valid_origin(url: &str, local: &str) -> bool {
    url.len() <= 255
        && (origin_ok(url) || (env("GATEWAY_ALLOW_INTERNAL_HTTP") == "true" && url == local))
}
fn identifier(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 128
        && id.bytes().enumerate().all(|(i, c)| {
            c.is_ascii_lowercase() || c.is_ascii_digit() || (i > 0 && b"._:-".contains(&c))
        })
}
fn digest(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn version(value: &str) -> bool {
    let (release, pre) = value
        .split_once('-')
        .map_or((value, None), |(v, p)| (v, Some(p)));
    value.len() <= 64
        && release.split('.').count() == 3
        && release
            .split('.')
            .all(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()))
        && pre.is_none_or(|p| {
            p.split(['.', '-'])
                .all(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_alphanumeric()))
        })
}
fn supports(value: &str, minimum: u8) -> bool {
    // Pre-release packages and noncanonical version numbers do not opt into new contracts.
    let mut it = value.split('.');
    let (Some("1"), Some(minor), Some(patch), None) = (it.next(), it.next(), it.next(), it.next())
    else {
        return false;
    };
    [minor, patch].into_iter().all(|n| {
        !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()) && (n == "0" || !n.starts_with('0'))
    }) && (minor.len() > 1 || minor.as_bytes()[0] >= b'0' + minimum)
}
fn fields(value: &Value, n: usize) -> bool {
    value.as_object().is_some_and(|o| o.len() == n)
}
fn password(value: &Value, limit: usize, empty: bool) -> bool {
    value
        .as_str()
        .is_some_and(|s| (empty || !s.is_empty()) && s.len() <= limit && !s.contains('\0'))
}
fn document(value: &Value, empty: bool) -> bool {
    value.as_str().is_some_and(|s| {
        (empty && s.is_empty())
            || (s.len() <= 1024 && read_json(s.as_bytes()).is_ok_and(|v| v.is_object()))
    })
}
fn code(value: &Value) -> bool {
    value
        .as_str()
        .is_some_and(|s| s.len() == 6 && s.bytes().all(|c| c.is_ascii_digit()))
}
fn verify_fields(id: &str, f: &Value) -> bool {
    if !identifier(id)
        || !id.starts_with(PREFIX)
        || id.len() == PREFIX.len()
        || !f.as_object().is_some_and(|o| (1..=12).contains(&o.len()))
        || f.to_string().len() > 8192
    {
        return false;
    }
    if f.get("contract_version").is_none() {
        return f.get("credential_document").is_none();
    }
    fields(f, 3)
        && f["contract_version"] == "credential.v1"
        && document(&f["credential_document"], true)
        && match id {
            PASSWORD => password(&f["password"], 2048, true),
            TOTP => code(&f["code"]),
            _ => false,
        }
}
fn action_fields(id: &str, action: &str, f: &Value) -> bool {
    match (id, action) {
        (TOTP, BEGIN | CONFIRM) => {
            f["enrollment_binding"].as_str().is_some_and(token)
                && if action == BEGIN {
                    fields(f, 2) && password(&f["account_label"], 64, false)
                } else {
                    fields(f, 3) && document(&f["pending_document"], false) && code(&f["code"])
                }
        }
        (PASSWORD, "recovery.issue") => fields(f, 0),
        (PASSWORD, PREPARE) => fields(f, 1) && password(&f["password"], 72, false),
        (PASSWORD, "recovery.digest") => fields(f, 1) && f["token"].as_str().is_some_and(token),
        (PASSWORD, "recovery.prepare" | DOCUMENT) => {
            fields(f, 3)
                && f["token"].as_str().is_some_and(token)
                && f["expected_digest"].as_str().is_some_and(digest)
                && password(&f["password"], 72, false)
        }
        _ => false,
    }
}
fn verified(id: &str, reply: &Value) -> bool {
    let Some(replacement) = reply.get("replacement_document") else {
        return false;
    };
    fields(reply, 2)
        && match reply["verified"].as_bool() {
            Some(false) => replacement.is_null(),
            Some(true) => (id == PASSWORD && replacement.is_null()) || document(replacement, false),
            _ => false,
        }
}
fn enrollment(reply: &Value) -> bool {
    let qr = &reply["qr"];
    let Some(width) = qr["size"].as_u64() else {
        return false;
    };
    fields(reply, 3)
        && document(&reply["pending_document"], false)
        && reply["expires_in"] == 900
        && fields(qr, 2)
        && (21..=69).contains(&width)
        && (width - 21) % 4 == 0
        && qr["modules"].as_str().is_some_and(|data| {
            data.len() == (width * width) as usize && data.bytes().all(|b| matches!(b, b'0' | b'1'))
        })
}
fn action_reply(action: &str, reply: &Value) -> bool {
    match action {
        BEGIN => enrollment(reply),
        CONFIRM => verified(TOTP, reply),
        "recovery.issue" => {
            fields(reply, 3)
                && reply["token"].as_str().is_some_and(token)
                && reply["token_digest"].as_str().is_some_and(digest)
                && reply["expires_in"] == 900
        }
        "recovery.digest" => fields(reply, 1) && reply["token_digest"].as_str().is_some_and(digest),
        PREPARE | DOCUMENT | "recovery.prepare" => {
            let contract = action != "recovery.prepare";
            let Some(replacement) = reply.get(if contract {
                "replacement_document"
            } else {
                "password_hash"
            }) else {
                return false;
            };
            fields(reply, 2)
                && match reply["valid"].as_bool() {
                    Some(false) => replacement.is_null(),
                    Some(true) if contract => document(replacement, false),
                    Some(true) => replacement
                        .as_str()
                        .and_then(|v| v.strip_prefix("$2y$12$"))
                        .is_some_and(|hash| {
                            hash.len() == 53
                                && hash
                                    .bytes()
                                    .all(|c| c.is_ascii_alphanumeric() || b"./".contains(&c))
                        }),
                    None => false,
                }
        }
        _ => false,
    }
}

struct Target {
    origin: String,
    authorization: String,
    ca: String,
}
impl Target {
    async fn post(&self, app: &App, path: &str, payload: Value, limit: usize) -> Result<Value> {
        let req = hyper::Request::post(path)
            .header("authorization", &self.authorization)
            .header("accept", "application/json")
            .header("content-type", "application/json")
            .body(payload.to_string().into_bytes())
            .map_err(|_| unavailable())?;
        let reply = send_with_ca(app, &self.origin, req, 1800, limit, &self.ca)
            .await
            .map_err(|_| unavailable())?;
        if reply.status() != 200 || reply.body().len() > limit {
            return Err(unavailable());
        }
        read_json(reply.body()).map_err(|_| unavailable())
    }
}
#[derive(Clone)]
struct Placement {
    host: String,
    version: String,
    sha: String,
    expires: Instant,
}

#[derive(Default)]
pub struct Provider {
    parent: String,
    primary: Option<Target>,
    hosts: HashMap<String, Target>,
    placements: Mutex<HashMap<String, Placement>>,
}
impl Provider {
    pub fn new() -> Result<Self> {
        let origin = env("GATEWAY_PROVIDER_PRIMARY_ORIGIN");
        if origin.is_empty() {
            return Ok(Self::default());
        }
        if !valid_origin(&origin, "http://celestia-primary:8093") {
            return Err(invalid_config());
        }
        let doc = read_json(&read_file(&env("GATEWAY_PROVIDER_HOSTS_FILE"), 32768)?)
            .map_err(|_| invalid_config())?;
        let rows = doc["hosts"].as_array().ok_or_else(invalid_config)?;
        if !fields(&doc, 2) || doc["schema_version"] != 1 || !(1..=64).contains(&rows.len()) {
            return Err(invalid_config());
        }
        let mut hosts = HashMap::new();
        for row in rows {
            let item = |field: &str| row[field].as_str().ok_or_else(invalid_config);
            let id = item("host_id")?;
            let url = item("origin")?;
            let ca = if row.get("ca_file").is_some() {
                item("ca_file")?
            } else {
                ""
            };
            if !fields(row, if row.get("ca_file").is_some() { 4 } else { 3 })
                || !identifier(id)
                || !valid_origin(url, "http://provider-host:8094")
                || hosts.contains_key(id)
            {
                return Err(invalid_config());
            }
            hosts.insert(
                id.to_owned(),
                Target {
                    origin: url.into(),
                    authorization: credential(item("token_file")?)?,
                    ca: ca.into(),
                },
            );
        }
        Ok(Self {
            parent: credential(&env("GATEWAY_PROVIDER_PARENT_TOKEN_FILE"))?,
            primary: Some(Target {
                origin,
                authorization: credential(&env("GATEWAY_PROVIDER_PRIMARY_TOKEN_FILE"))?,
                ca: env("GATEWAY_PROVIDER_PRIMARY_CA_FILE"),
            }),
            hosts,
            placements: Mutex::default(),
        })
    }

    async fn resolve(&self, app: &App, primary: &Target, id: &str) -> Result<Placement> {
        let now = Instant::now();
        if let Some(known) = self
            .placements
            .lock()
            .map_err(|_| unavailable())?
            .get(id)
            .filter(|p| p.expires > now)
            .cloned()
        {
            return Ok(known);
        }
        // Never hold the placement lock across network I/O.
        let row = primary
            .post(app, ENSURE, json!({"provider_id":id}), REPLY)
            .await?;
        let p = Placement {
            host: row["host_id"].as_str().ok_or_else(unavailable)?.to_owned(),
            version: row["version"].as_str().ok_or_else(unavailable)?.to_owned(),
            sha: row["sha256"].as_str().ok_or_else(unavailable)?.to_owned(),
            expires: now + Duration::from_secs(5),
        };
        if !fields(&row, 5)
            || row["state"] != "ready"
            || row["provider_id"] != id
            || !self.hosts.contains_key(&p.host)
            || !version(&p.version)
            || !digest(&p.sha)
        {
            return Err(unavailable());
        }
        let mut cache = self.placements.lock().map_err(|_| unavailable())?;
        cache.retain(|_, entry| entry.expires > now);
        if cache.len() < 128 {
            cache.insert(id.to_owned(), p.clone());
        }
        Ok(p)
    }

    async fn invoke(
        &self,
        app: &App,
        primary: &Target,
        id: &str,
        action: Option<&str>,
        input: &Value,
    ) -> Result<Value> {
        let p = self.resolve(app, primary, id).await?;
        let contract = if let Some(action) = action {
            matches!(action, PREPARE | DOCUMENT)
        } else {
            input.get("contract_version").is_some()
        };
        if (contract && !supports(&p.version, 3))
            || (matches!(action, Some(BEGIN | CONFIRM)) && !supports(&p.version, 4))
        {
            return Err(unavailable());
        }
        let host = self.hosts.get(&p.host).ok_or_else(unavailable)?;
        let mut body = json!({"parent_invoker":"auth-api","provider_id":id,"version":p.version,"sha256":p.sha,"fields":input});
        let path = if let Some(a) = action {
            body["action"] = json!(a);
            HOST_ACTION
        } else {
            HOST_VERIFY
        };
        let max = if action == Some(BEGIN) {
            6144
        } else if contract || action == Some(CONFIRM) {
            DOCUMENT_REPLY
        } else {
            REPLY
        };
        let reply = host.post(app, path, body, max).await?;
        let valid = match action {
            Some(a) => action_reply(a, &reply),
            None if contract => {
                verified(id, &reply)
                    && !(input["credential_document"] == "" && reply["verified"] == true)
            }
            None => {
                fields(&reply, 2)
                    && reply["verified"].is_boolean()
                    && reply
                        .get("timestep")
                        .is_some_and(|t| t.is_null() || t.is_i64() || t.is_u64())
            }
        };
        if !valid {
            return Err(unavailable());
        }
        Ok(reply)
    }
}

pub async fn execute(app: &App, req: &Req) -> Result<Reply> {
    let provider = &app.provider;
    let primary = provider
        .primary
        .as_ref()
        .ok_or_else(|| Fault::new(404, "unknown_route", "The endpoint does not exist."))?;
    let mut auth = req.headers().get_all("authorization").iter();
    if !auth
        .next()
        .is_some_and(|v| bool::from(v.as_bytes().ct_eq(provider.parent.as_bytes())))
        || auth.next().is_some()
    {
        return Err(Fault::new(
            401,
            "unauthenticated",
            "An authenticated parent invoker is required.",
        ));
    }
    let body = parse_input(req)?;
    let id = body["provider_id"].as_str().unwrap_or_default();
    let input = &body["fields"];
    let action = if req.uri().path() == ACTION_PATH {
        let a = body["action"].as_str().unwrap_or_default();
        if !fields(&body, 3) || !action_fields(id, a, input) {
            return Err(Fault::new(
                422,
                "invalid_provider_request",
                "The provider action invocation is invalid.",
            ));
        }
        Some(a)
    } else {
        if !fields(&body, 2) || !verify_fields(id, input) {
            return Err(Fault::new(
                422,
                "invalid_provider_request",
                "The provider invocation is invalid.",
            ));
        }
        None
    };
    match provider.invoke(app, primary, id, action, input).await {
        Ok(reply) => Ok(json_reply(200, reply)),
        Err(fault) => {
            if let Ok(mut cache) = provider.placements.lock() {
                cache.remove(id);
            }
            Err(fault)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn document_contracts_are_version_gated_and_strict() {
        assert!(version("1.3.0-rc.2"));
        assert!(!supports("1.3.0-rc.2", 3));
        assert!(!supports("1.2.9", 3));
        assert!(supports("1.3.0", 3));
        assert!(!supports("1.3.0", 4));
        assert!(supports("1.10.0", 4));
        assert!(!supports("2.0.0", 4));
        assert!(!verify_fields(
            PASSWORD,
            &json!({"credential_document":"{}","password":"fixture"})
        ));
        let fields =
            json!({"contract_version":"credential.v1","credential_document":"{}","code":"012345"});
        assert!(verify_fields(TOTP, &fields));
        assert!(!verify_fields(PASSWORD, &fields));
        assert!(!verified(
            TOTP,
            &json!({"verified":true,"replacement_document":null})
        ));
        assert!(verified(
            TOTP,
            &json!({"verified":true,"replacement_document":"{}"})
        ));
        assert!(!verified(
            PASSWORD,
            &json!({"verified":false,"replacement_document":"{}"})
        ));
        assert!(!verified(
            PASSWORD,
            &json!({"verified":true,"unexpected":null})
        ));
    }

    #[test]
    fn enrollment_qr_and_password_actions_have_bounded_shapes() {
        let begin = json!({"enrollment_binding":"b".repeat(43),"account_label":"ä".repeat(32)});
        assert!(action_fields(TOTP, BEGIN, &begin));
        assert!(!action_fields(PASSWORD, BEGIN, &begin));
        let mut qr = json!({"expires_in":900,"pending_document":"{}","qr":{"size":21,"modules":"0".repeat(21*21)}});
        assert!(action_reply(BEGIN, &qr));
        qr["qr"]["modules"] = json!("0");
        assert!(!action_reply(BEGIN, &qr));
        assert!(!action_fields(
            PASSWORD,
            PREPARE,
            &json!({"password":"ä".repeat(37)})
        ));
        assert!(action_fields(
            PASSWORD,
            PREPARE,
            &json!({"password":"ä".repeat(36)})
        ));
        assert!(!action_fields(
            PASSWORD,
            "recovery.issue",
            &json!({"unexpected":true})
        ));
    }
}
