//! Export the exact public dashboard response for the owner nginx listener.
use std::io::{self, Write};

fn main() -> io::Result<()> {
    io::stdout().write_all(&nova_gateway_pages::dashboard_notice())
}
