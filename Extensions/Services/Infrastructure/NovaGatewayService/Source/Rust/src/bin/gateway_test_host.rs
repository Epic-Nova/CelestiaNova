fn main() {
    match nova_gateway::Gateway::start_with(&std::env::args().nth(1).unwrap_or_default(), None) {
        Ok(_app) => {
            println!("ready");
            let _ = std::io::stdin().read_line(&mut String::new());
        }
        Err(message) => {
            eprintln!("{message}");
            std::process::exit(1);
        }
    }
}
