//! Export both browser responses with reserved example addresses for visual tests.
use nova_gateway_pages::page;
use std::{env, fs, io, path::PathBuf};

fn main() -> io::Result<()> {
    let dir = PathBuf::from(env::args_os().nth(1).expect("output directory"));
    let unavailable = page("api.example.test", None, true);
    let vpn = page(
        "mail.example.test",
        Some("https://portal.example.test/vpn/mail"),
        true,
    );
    fs::write(dir.join("new-503.html"), unavailable.body())?;
    fs::write(dir.join("new-vpn.html"), vpn.body())
}
