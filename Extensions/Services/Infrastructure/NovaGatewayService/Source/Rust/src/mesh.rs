//! Only a configured default host can reach the pinned control endpoint.
//! Operator verification and the one-use confirmation both belong to the primary.
use crate::{
    bearer, env, http, invalid, json_reply, parse_input, read_json, Fault, Reply, Req, Result,
};
use hyper::{header, Method, Request};
use std::path::Path;

pub const PATH: &str = "/gateway/v1/mesh/control";

pub struct Bridge {
    origin: String,
    client: http::Http,
}

impl Bridge {
    pub fn load(host: &str) -> Result<Option<Self>> {
        let url = env("GATEWAY_MESH_CONTROL_URL");
        let files = [
            "GATEWAY_MESH_CA_FILE",
            "GATEWAY_MESH_CERT_FILE",
            "GATEWAY_MESH_KEY_FILE",
        ]
        .map(env);
        if url.is_empty() && files.iter().all(String::is_empty) {
            return Ok(None);
        }
        let origin = url
            .strip_suffix(PATH)
            .filter(|s| http::origin_ok(s))
            .ok_or_else(invalid)?;
        if host.is_empty() || files.iter().any(|s| !Path::new(s).is_absolute()) {
            return Err(invalid());
        }
        let [ca, cert, key] = files;
        let tls = http::tls_identity(&ca, Some((&cert, &key)))?;
        Ok(Some(Self {
            origin: origin.to_owned(),
            client: http::build_client(tls, false)?,
        }))
    }

    pub async fn post(&self, req: &Req) -> Result<Reply> {
        if req.method() != Method::POST {
            return Err(Fault::new(
                405,
                "method_not_allowed",
                "Only POST is supported.",
            ));
        }
        let token = bearer(req)?;
        let input = parse_input(req)?;
        let upload = input["action"] == "dashboard" && input["op"] == "upload";
        if req.body().len() > if upload { 16_384 } else { 2048 } {
            return Err(Fault::new(
                413,
                "payload_too_large",
                "The control request is too large.",
            ));
        }
        if !matches!(
            input["action"].as_str(),
            Some("list" | "prepare" | "confirm" | "dashboard")
        ) {
            return Err(Fault::new(
                400,
                "invalid_action",
                "Unknown control request.",
            ));
        }
        // Never forward cookies, user-supplied identity headers or a target URL.
        let request = Request::post(PATH)
            .header(header::AUTHORIZATION, format!("Bearer {token}"))
            .header(header::CONTENT_TYPE, "application/json")
            .body(req.body().clone())
            .map_err(|_| invalid())?;
        // The dashboard also validates DNS and calls KeyForge after the primary's
        // live account check. Leave the existing traffic-only budget unchanged.
        let budget = if input["action"] == "dashboard" {
            6000
        } else {
            3500
        };
        let res = http::exchange(&self.client, &self.origin, request, budget, 65536).await?;
        let code = res.status().as_u16();
        let unavailable = || Fault::new(503, "control_unavailable", "The primary is unavailable.");
        let body = read_json(res.body()).map_err(|_| unavailable())?;
        if !matches!(code, 200 | 400 | 401 | 403 | 409 | 429 | 503) || !body.is_object() {
            return Err(unavailable());
        }
        Ok(json_reply(code, body))
    }
}
