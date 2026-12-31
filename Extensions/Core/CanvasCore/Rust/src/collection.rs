//! Schema-driven collection editor. Only the owner can approve a candidate.
//! Navigation holds JSON pointers, never references into a mutable array.
use serde_json::{Value, json};
use std::io;

const HELP: &str = "Follow the breadcrumb to see which entry you are editing. Enter opens the selected row. In lists, a adds and x removes an entry. Esc goes up one level. Press s to validate all changes or q to discard the draft. Only y or Confirm approves the displayed decision.";
type Show<'a> = dyn FnMut(Value) -> io::Result<Value> + 'a;

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "Invalid collection schema or document",
    )
}

struct Page<'a> {
    path: String,
    title: String,
    schema: &'a Value,
    index: usize,
}

fn resolve<'a>(root: &'a Value, field: &'a Value) -> io::Result<&'a Value> {
    let Some(reference) = field.get("$ref") else {
        return Ok(field);
    };
    let key = reference
        .as_str()
        .and_then(|s| s.strip_prefix("#/$defs/"))
        .ok_or_else(invalid)?;
    root["$defs"].get(key).ok_or_else(invalid)
}

fn required(schema: &Value) -> impl Iterator<Item = &str> {
    schema["required"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
}

fn path(parent: &str, key: &str) -> String {
    format!("{parent}/{}", key.replace('~', "~0").replace('/', "~1"))
}

fn secret(field: &Value) -> bool {
    field["writeOnly"] == true || field["format"] == "password"
}

fn preview(field: &Value, value: &Value) -> String {
    if value.is_null() {
        "…".into()
    } else if secret(field) {
        "••••".into()
    } else if let Some(array) = value.as_array() {
        format!("[{}]", array.len())
    } else if let Some(object) = value.as_object() {
        format!("{} fields", object.len())
    } else if let Some(s) = value.as_str() {
        s.chars().take(100).collect()
    } else {
        value.to_string()
    }
}

fn confirm(show: &mut Show, title: &str, question: &str, explanation: &str) -> io::Result<bool> {
    let answer = show(json!({
        "kind":"form", "title":title, "subtitle":question, "notice":explanation,
        "help":HELP, "keys":["y","n"], "items":[
            {"id":"n", "label":"Go back"},
            {"id":"confirm", "label":"Confirm", "description":question}
        ]
    }))?;
    Ok(answer["id"] == "y" || answer["id"] == "confirm")
}

fn parse(field: &Value, s: &str) -> Result<Value, &'static str> {
    if let Some(choices) = field["enum"].as_array() {
        return choices
            .iter()
            .find(|value| *value == s)
            .cloned()
            .ok_or("Choose one of the listed values.");
    }
    match field["type"].as_str() {
        Some("integer") => {
            let number = s.parse::<i64>().map_err(|_| "Enter a whole number.")?;
            if number < field["minimum"].as_i64().unwrap_or(i64::MIN)
                || number > field["maximum"].as_i64().unwrap_or(i64::MAX)
            {
                return Err("Check the numeric range.");
            }
            Ok(Value::from(number))
        }
        Some("boolean") => s
            .parse::<bool>()
            .map(Value::from)
            .map_err(|_| "Enter true or false."),
        Some("object") => serde_json::from_str::<Value>(s)
            .ok()
            .filter(Value::is_object)
            .ok_or("Enter a JSON object."),
        _ => Ok(Value::from(s)),
    }
}

// None cancels, JSON null clears an optional field.
fn edit_value(
    show: &mut Show,
    title: &str,
    key: &str,
    field: &Value,
    value: &Value,
    mandatory: bool,
) -> io::Result<Option<Value>> {
    let mut entry = match value {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        v => v.to_string(),
    };
    let mut notice = "";
    loop {
        let mut item = json!({"id":"entry", "label":key, "type":"input", "submit":true,
            "value":entry, "secret":secret(field), "placeholder":"Value"});
        if let Some(options) = field["enum"].as_array() {
            let mut labels = vec![""];
            labels.extend(options.iter().filter_map(Value::as_str));
            item["type"] = "select".into();
            item["options"] = json!(labels);
        }
        let answer = show(json!({
            "kind":"form", "title":title, "subtitle":"Enter accept    Esc cancel    Empty clears an optional field",
            "items":[item], "notice":notice, "help":HELP
        }))?;
        if answer["id"] != "entry" {
            return Ok(None);
        }
        entry = answer["values"]["entry"]
            .as_str()
            .ok_or_else(invalid)?
            .into();
        if entry.is_empty() {
            if !mandatory {
                return Ok(Some(Value::Null));
            }
            notice = "A value is required.";
        } else {
            match parse(field, &entry) {
                Ok(value) => return Ok(Some(value)),
                Err(error) => notice = error,
            }
        }
    }
}

fn edit(
    mut model: Value,
    tick: &mut dyn FnMut(&Value) -> Value,
    show: &mut Show,
) -> io::Result<Value> {
    let mut draft = model["draft"].take();
    let schema = &model["schema"];
    let field = model["field"].as_str().ok_or_else(invalid)?;
    let title = model["title"].as_str().unwrap_or("Schema editor");
    let definition = resolve(schema, &schema["properties"][field])?;
    if definition["type"] != "array" || !draft[field].is_array() {
        return Err(invalid());
    }
    let mut pages = vec![Page {
        path: path("", field),
        title: field.into(),
        schema: definition,
        index: 0,
    }];
    let mut notice = String::new();
    loop {
        let crumb = pages
            .iter()
            .map(|p| p.title.as_str())
            .collect::<Vec<_>>()
            .join("  ›  ");
        let nested = pages.len() > 1;
        let page = pages.last_mut().ok_or_else(invalid)?;
        let data = draft.pointer_mut(&page.path).ok_or_else(invalid)?;
        let mut rows = vec![];
        let mut fields = vec![];
        let array = data.is_array();
        let hints = if let Some(list) = data.as_array() {
            let item = resolve(schema, &page.schema["items"])?;
            for (index, record) in list.iter().enumerate() {
                let text = if record.is_object() {
                    let mut values = vec![];
                    for key in required(item) {
                        values.push(preview(
                            resolve(schema, &item["properties"][key])?,
                            &record[key],
                        ));
                    }
                    values.join("  ")
                } else {
                    preview(item, record)
                };
                rows.push(json!({"id":"open", "label":format!("{}   {}",index+1,text)}));
            }
            "Enter open   a add   x remove   Esc back"
        } else {
            let props = page.schema["properties"].as_object().ok_or_else(invalid)?;
            fields.extend(required(page.schema));
            for key in props.keys() {
                if !fields.contains(&key.as_str()) {
                    fields.push(key)
                }
            }
            for key in &fields {
                let property = resolve(schema, props.get(*key).ok_or_else(invalid)?)?;
                let hint = if data.get(*key).is_none() && property.get("default").is_some() {
                    format!("default {}", preview(property, &property["default"]))
                } else {
                    preview(property, &data[*key])
                };
                rows.push(json!({"id":"open","label":format!("{key}   {hint}")}));
            }
            "Enter edit   Esc back"
        };
        page.index = page.index.min(rows.len().saturating_sub(1));
        if array {
            rows.push(json!({"id":"a","label":"Add entry"}));
        }
        rows.push(json!({"id":"s","label":"Validate and save"}));
        rows.push(json!({"id":"q","label":"Discard draft"}));
        let answer = show(json!({
            "kind":"form","title":title,"subtitle":crumb, "help":HELP,
            "notice":format!("{notice}   {hints}    s validate and save   q cancel"),
            "keys":["a","x","s","q"], "items":rows,"index":page.index
        }))?;
        let pos = answer["index"].as_u64().unwrap_or(0) as usize;
        page.index = pos;
        notice.clear();
        match answer["id"].as_str().unwrap_or_default() {
            "s" => {
                let check = tick(&json!({"id":"validate", "draft":draft}));
                if check["exit"].is_string() {
                    return Ok(json!({"id":"cancel"}));
                }
                if check["valid"] == true {
                    if confirm(
                        show,
                        title,
                        "Publish the validated changes?",
                        "This submits the whole draft to the service.",
                    )? {
                        return Ok(json!({"id":"publish"}));
                    }
                } else {
                    notice = check["notice"]
                        .as_str()
                        .unwrap_or("Validation failed.")
                        .into();
                }
            }
            "esc" if nested => {
                pages.pop();
            }
            "esc" | "q" => {
                if confirm(
                    show,
                    title,
                    "Discard the entire draft?",
                    "All edits made in this session will be lost.",
                )? {
                    return Ok(json!({"id":"cancel"}));
                }
            }
            "x" if array && data.get(pos).is_some() => {
                if confirm(
                    show,
                    title,
                    "Delete the selected entry?",
                    &format!("Remove entry {} from the draft. Save to apply it.", pos + 1),
                )? {
                    data.as_array_mut().ok_or_else(invalid)?.remove(pos);
                }
            }
            "a" if array => {
                let items = data.as_array_mut().ok_or_else(invalid)?;
                if items.len() >= page.schema["maxItems"].as_u64().unwrap_or(4096) as usize {
                    notice = "Collection full.".into();
                    continue;
                }
                let item = resolve(schema, &page.schema["items"])?;
                let index = items.len();
                if item["type"] == "object" {
                    let mut object = json!({});
                    for (key, prop) in item["properties"].as_object().ok_or_else(invalid)? {
                        if resolve(schema, prop)?["type"] == "array" {
                            object[key] = json!([]);
                        }
                    }
                    items.push(object);
                    page.index = index;
                    let child = Page {
                        path: path(&page.path, &index.to_string()),
                        title: (index + 1).to_string(),
                        schema: item,
                        index: 0,
                    };
                    pages.push(child);
                } else if let Some(entry) =
                    edit_value(show, title, "Value", item, &Value::Null, true)?
                {
                    items.push(entry);
                    page.index = index;
                }
            }
            "open" if array && data.get(pos).is_some() => {
                let item = resolve(schema, &page.schema["items"])?;
                if item["type"] == "object" {
                    let child = Page {
                        path: path(&page.path, &pos.to_string()),
                        title: (pos + 1).to_string(),
                        schema: item,
                        index: 0,
                    };
                    pages.push(child);
                } else if let Some(entry) =
                    edit_value(show, title, "Value", item, &data[pos], true)?
                {
                    data[pos] = entry;
                }
            }
            "open" if !array && pos < fields.len() => {
                let key = fields[pos];
                let prop = resolve(schema, &page.schema["properties"][key])?;
                if prop["type"] == "array" {
                    if data.get(key).is_none() {
                        data[key] = json!([]);
                    }
                    let child = Page {
                        path: path(&page.path, key),
                        title: key.into(),
                        schema: prop,
                        index: 0,
                    };
                    pages.push(child);
                } else if let Some(value) = edit_value(
                    show,
                    title,
                    key,
                    prop,
                    &data[key],
                    required(page.schema).any(|s| s == key),
                )? {
                    if value.is_null() {
                        data.as_object_mut().ok_or_else(invalid)?.remove(key);
                    } else {
                        data[key] = value;
                    }
                }
            }
            "a" | "x" | "open" => {}
            _ => return Ok(json!({"id":"cancel"})),
        }
    }
}

pub(super) fn run(model: Value, tick: &mut dyn FnMut(&Value) -> Value) -> io::Result<Value> {
    edit(model, tick, &mut |page| {
        crate::screen(page, &mut |_| Value::Null)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn model() -> Value {
        json!({
            "field":"zones", "title":"Test", "draft":{"zones":[], "unrelated":12},
            "schema":{
                "properties":{"zones":{"type":"array","maxItems":1,"items":{"$ref":"#/$defs/zone"}}},
                "$defs":{"zone":{"type":"object","required":["name","records"],"properties":{
                    "name":{"type":"string"},
                    "records":{"type":"array","items":{"type":"object","required":["type","value"],"properties":{
                        "value":{"type":"string"},
                        "type":{"enum":["A","AAAA"]},
                        "ttl":{"type":"integer","minimum":1,"maximum":60}
                    }}}
                }}}
            }
        })
    }

    fn key(id: &str) -> Value {
        json!({"id":id})
    }
    fn open(index: usize) -> Value {
        json!({"id":"open","index":index})
    }
    fn entry(value: &str) -> Value {
        json!({"id":"entry", "values":{"entry":value}})
    }

    #[test]
    fn nested_record_needs_owner_validation_then_separate_confirmation() {
        let mut events = [
            key("a"),
            open(0),
            entry(""),
            entry("example.test"),
            open(1),
            key("a"),
            open(0),
            entry("invalid"),
            entry("A"),
            open(1),
            entry("192.0.2.1"),
            open(2),
            entry("61"),
            entry("60"),
            key("s"),
            key("s"),
            key("n"),
            key("s"),
            key("y"),
        ]
        .into_iter();
        let mut pages = Vec::new();
        let mut attempts = 0;
        let result=edit(model(),&mut |check| {
            assert_eq!(check["id"], "validate");
            assert_eq!(check["draft"],json!({
                "unrelated":12,"zones":[{"name":"example.test","records":[{"type":"A","value":"192.0.2.1","ttl":60}]}]
            }));
            attempts += 1;
            json!({"valid":attempts>1, "notice":"Owner rejected this draft."})
        },&mut |page| {
            pages.push(page);
            Ok(events.next().expect("unexpected page"))
        }).unwrap();
        assert_eq!(result["id"], "publish");
        assert_eq!(attempts, 3);
        assert!(events.next().is_none());
        for prompt in [
            "A value is required.",
            "Choose one of the listed values.",
            "Check the numeric range.",
            "Owner rejected this draft.",
        ] {
            assert!(
                pages
                    .iter()
                    .any(|page| page["notice"].as_str().unwrap_or("").contains(prompt))
            );
        }
        assert_eq!(
            pages
                .iter()
                .filter(|page| page["subtitle"] == "Publish the validated changes?")
                .count(),
            2
        );
    }

    #[test]
    fn cancelling_a_delete_preserves_the_existing_document() {
        let mut data = model();
        data["draft"]["zones"] = json!([{"name":"example.test","records":[]}]);
        let mut events = [
            key("a"),
            key("x"),
            key("esc"),
            key("s"),
            key("n"),
            key("x"),
            key("y"),
            key("q"),
            key("y"),
        ]
        .into_iter();
        let mut snapshots = Vec::new();
        let mut screens = Vec::new();
        let result = edit(
            data.clone(),
            &mut |event| {
                snapshots.push(event["draft"].clone());
                json!({"valid":true})
            },
            &mut |view| {
                screens.push(view);
                Ok(events.next().expect("unexpected page"))
            },
        )
        .unwrap();
        assert_eq!(result["id"], "cancel");
        assert_eq!(snapshots, [data["draft"].clone()]);
        assert!(
            screens[1]["notice"]
                .as_str()
                .unwrap()
                .contains("Collection full.")
        );
        assert_eq!(screens[7]["items"][0]["id"], "a");
        assert_eq!(screens[8]["subtitle"], "Discard the entire draft?");
    }

    #[test]
    fn malformed_schema_or_missing_validator_never_publish() {
        let mut data = model();
        data["schema"]["properties"]["zones"]["items"]["$ref"] =
            "https://example.test/record".into();
        assert!(edit(data, &mut |_| panic!(), &mut |_| panic!()).is_err());
        let mut events = [key("s"), key("q"), key("y")].into_iter();
        let result = edit(model(), &mut |_| Value::Null, &mut |view| {
            assert_ne!(view["subtitle"], "Publish the validated changes?");
            Ok(events.next().unwrap())
        })
        .unwrap();
        assert_eq!(result["id"], "cancel");
        let result = edit(
            model(),
            &mut |_| json!({"exit":"esc","valid":true}),
            &mut |view| {
                assert_ne!(view["subtitle"], "Publish the validated changes?");
                Ok(key("s"))
            },
        )
        .unwrap();
        assert_eq!(result["id"], "cancel");
    }

    #[test]
    fn protected_data_does_not_leak_into_row_labels() {
        assert_eq!(
            preview(&json!({"writeOnly":true}), &json!("hidden")),
            "••••"
        );
        assert_eq!(
            preview(&json!({"format":"password"}), &json!("hidden")),
            "••••"
        );
        assert_eq!(path("/a", "foo/bar~"), "/a/foo~1bar~0");
    }
}
