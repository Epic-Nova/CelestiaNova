use crate::{Fault, Req, Result};
use serde::de::{DeserializeSeed, Deserializer, Error, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};
use std::fmt;
struct Tree(usize);
impl<'de> DeserializeSeed<'de> for Tree {
    type Value = Value;
    fn deserialize<D: Deserializer<'de>>(self, d: D) -> std::result::Result<Value, D::Error> {
        if self.0 > 32 {
            return Err(D::Error::custom("nesting limit"));
        }
        d.deserialize_any(self)
    }
}
impl<'de> Visitor<'de> for Tree {
    type Value = Value;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("valid JSON")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> std::result::Result<Value, A::Error> {
        let mut map = Map::new();
        while let Some(k) = a.next_key::<String>()? {
            if map.contains_key(&k) {
                return Err(A::Error::custom("duplicate key"));
            }
            map.insert(k, a.next_value_seed(Tree(self.0 + 1))?);
        }
        Ok(Value::Object(map))
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut a: A) -> std::result::Result<Value, A::Error> {
        let mut items = Vec::new();
        while let Some(v) = a.next_element_seed(Tree(self.0 + 1))? {
            items.push(v)
        }
        Ok(items.into())
    }
    fn visit_bool<E: Error>(self, b: bool) -> std::result::Result<Value, E> {
        Ok(b.into())
    }
    fn visit_str<E: Error>(self, s: &str) -> std::result::Result<Value, E> {
        Ok(s.into())
    }
    fn visit_i64<E: Error>(self, n: i64) -> std::result::Result<Value, E> {
        Ok(n.into())
    }
    fn visit_u64<E: Error>(self, n: u64) -> std::result::Result<Value, E> {
        Ok(n.into())
    }
    fn visit_f64<E: Error>(self, n: f64) -> std::result::Result<Value, E> {
        Ok(n.into())
    }
    fn visit_unit<E: Error>(self) -> std::result::Result<Value, E> {
        Ok(Value::Null)
    }
}
fn parse(bytes: &[u8], start: usize) -> Result<Value> {
    let mut parser = serde_json::Deserializer::from_slice(bytes);
    Tree(start)
        .deserialize(&mut parser)
        .and_then(|v| parser.end().map(|_| v))
        .map_err(|_| {
            Fault::new(
                400,
                "malformed_json",
                "Supply one UTF-8 JSON document with distinct keys.",
            )
        })
}
pub fn read_json(bytes: &[u8]) -> Result<Value> {
    parse(bytes, 0)
}
pub fn parse_input(req: &Req) -> Result<Value> {
    let headers = req.headers();
    let content = headers
        .get("content-type")
        .and_then(|s| s.to_str().ok())
        .unwrap_or_default();
    let mut fields = content.split(';').map(str::trim);
    if headers.get_all("content-type").iter().count() != 1
        || !fields
            .next()
            .is_some_and(|s| s.eq_ignore_ascii_case("application/json"))
        || fields
            .next()
            .is_some_and(|s| !s.eq_ignore_ascii_case("charset=utf-8"))
        || fields.next().is_some()
        || headers
            .get("content-encoding")
            .is_some_and(|v| !v.as_bytes().eq_ignore_ascii_case(b"identity"))
    {
        return Err(Fault::new(
            415,
            "unsupported_media_type",
            "Send an application/json request using UTF-8.",
        ));
    }
    parse(req.body(), 8)
}
pub fn bearer(req: &Req) -> Result<String> {
    let invalid = || Fault::new(401, "unauthenticated", "A valid bearer token is required.");
    let mut values = req.headers().get_all("authorization").iter();
    let header = values
        .next()
        .and_then(|h| h.to_str().ok())
        .ok_or_else(invalid)?;
    if values.next().is_some()
        || header.len() > 7800
        || !header
            .as_bytes()
            .get(..7)
            .is_some_and(|p| p.eq_ignore_ascii_case(b"Bearer "))
    {
        return Err(invalid());
    }
    let jwt = &header[7..];
    if jwt.split('.').count() != 3
        || !jwt.split('.').all(|s| {
            !s.is_empty()
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
        })
    {
        return Err(invalid());
    }
    Ok(jwt.into())
}
