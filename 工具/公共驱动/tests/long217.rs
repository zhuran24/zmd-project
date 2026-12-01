use std::process::{Command, Stdio};

fn assert_panic(args: &[&str], location: &str, message: &str) {
    let child = Command::new(env!("CARGO_BIN_EXE_long217"))
        .args(args)
        .env("RUST_BACKTRACE", "0")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let pid = child.id();
    let output = child.wait_with_output().unwrap();
    let expected = format!(
        "\nthread 'main' ({pid}) panicked at {location}:\n{message}\n\
         note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n"
    );
    assert_eq!(output.status.code(), Some(101));
    assert!(output.stdout.is_empty());
    assert_eq!(String::from_utf8(output.stderr).unwrap(), expected);
}

#[test]
fn empty_netlist_diagnostic_matches_the_frozen_driver() {
    assert_panic(
        &[concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/empty-netlist.json"
        )],
        "src/logic_fixture.rs:26:50",
        "called `Option::unwrap()` on a `None` value",
    );
}

#[test]
fn missing_argument_diagnostic_matches_the_frozen_driver() {
    assert_panic(
        &[],
        "src/bin/long217.rs:20:53",
        "index out of bounds: the len is 1 but the index is 1",
    );
}
