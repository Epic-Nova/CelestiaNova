use super::*;

fn counts(old: u64, new: u64, changed: u64) -> Counts {
    Counts { old, new, changed }
}

fn sequence(action: Action, steps: Vec<(&str, Result<Counts>)>) -> Result<u64> {
    let mut steps = steps.into_iter();
    let result = coordinate(action, |mode| {
        let (expected, answer) = steps.next().expect("unexpected additional step");
        assert_eq!(mode, expected);
        answer
    });
    assert!(steps.next().is_none());
    result
}

#[test]
fn strict_arguments_and_key_framing() {
    let id = "a".repeat(64);
    assert!(valid_id(&id));
    for bad in [
        "auth-api",
        &id[1..],
        &id.to_uppercase(),
        &format!("{}\n", id),
    ] {
        assert!(!valid_id(bad));
    }
    let old = format!("base64:{}=", "A".repeat(43));
    let new = format!("base64:{}=", "w".repeat(43));
    let input = format!("{}\n{}\n", old, new);
    assert!(credentials(&input).is_ok());
    for bad in [
        format!("{}\n{}\n", old, old),
        input.replace("w=", "x="),
        input.replace('A', "\""),
        input.trim_end().to_owned(),
        format!("{}\n", input),
    ] {
        assert!(credentials(&bad).is_err());
    }
    assert_eq!(
        Action::Rollback.direction("original", "candidate"),
        ("candidate", "original")
    );
    assert_eq!(
        Action::Resume.direction("original", "candidate"),
        ("original", "candidate")
    );
    assert_eq!(Action::parse("switch"), Err(INPUT));
}

#[test]
fn preflight_and_verify_cannot_write() {
    assert_eq!(
        sequence(Action::Preflight, vec![("inspect", Ok(counts(5, 2, 0)))]),
        Ok(7)
    );
    assert_eq!(
        sequence(Action::Verify, vec![("verify", Ok(counts(0, 7, 0)))]),
        Ok(7)
    );
    assert_eq!(
        sequence(Action::Verify, vec![("verify", Ok(counts(1, 6, 0)))]),
        Err(INCONSISTENT)
    );
    assert_eq!(
        sequence(
            Action::Migrate,
            vec![("inspect", Err(Failure(1, "encrypted_jobs")))]
        ),
        Err(Failure(1, "encrypted_jobs"))
    );
}

#[test]
fn migration_checks_all_counts_and_reopens_for_verification() {
    let steps = vec![
        ("inspect", Ok(counts(4, 0, 0))),
        ("rotate", Ok(counts(0, 4, 4))),
        ("verify", Ok(counts(0, 4, 0))),
    ];
    assert_eq!(sequence(Action::Migrate, steps), Ok(4));
    for invalid in [counts(1, 3, 3), counts(0, 5, 4), counts(0, 4, 3)] {
        assert_eq!(
            sequence(
                Action::Migrate,
                vec![("inspect", Ok(counts(4, 0, 0))), ("rotate", Ok(invalid))]
            ),
            Err(INCONSISTENT)
        );
    }
    assert_eq!(
        sequence(
            Action::Migrate,
            vec![
                ("inspect", Ok(counts(4, 0, 0))),
                ("rotate", Ok(counts(0, 4, 4))),
                ("verify", Ok(counts(0, 3, 0)))
            ]
        ),
        Err(INCONSISTENT)
    );
    assert_eq!(
        sequence(
            Action::Migrate,
            vec![("inspect", Ok(counts(u64::MAX, 1, 0)))]
        ),
        Err(INCONSISTENT)
    );
}

#[test]
fn interrupted_runs_require_explicit_recovery() {
    assert_eq!(
        sequence(
            Action::Migrate,
            vec![("inspect", Ok(counts(4, 0, 0))), ("rotate", Err(IO))]
        ),
        Err(IO)
    );
    assert_eq!(
        sequence(Action::Migrate, vec![("inspect", Ok(counts(3, 1, 0)))]),
        Err(Failure(1, "mixed"))
    );
    for action in [Action::Resume, Action::Rollback] {
        assert_eq!(
            sequence(
                action,
                vec![
                    ("inspect", Ok(counts(3, 1, 0))),
                    ("rotate", Ok(counts(0, 4, 3))),
                    ("verify", Ok(counts(0, 4, 0)))
                ]
            ),
            Ok(4)
        );
        assert_eq!(
            sequence(
                action,
                vec![
                    ("inspect", Ok(counts(0, 4, 0))),
                    ("verify", Ok(counts(0, 4, 0)))
                ]
            ),
            Ok(4)
        );
    }
}

#[test]
fn adapter_cannot_echo_secrets_or_confuse_phases() {
    let valid = br#"{"ok":true,"mode":"rotate","old":0,"new":8,"changed":3,"blockers":[]}"#;
    assert_eq!(response("rotate", Some(0), valid), Ok(counts(0, 8, 3)));
    assert_eq!(response("inspect", Some(0), valid), Err(PROTOCOL));
    assert_eq!(
        response("rotate", Some(124), valid),
        Err(Failure(4, "timeout"))
    );
    for code in BLOCKERS {
        let error = format!(r#"{{"ok":false,"blockers":["{}"]}}"#, code);
        assert_eq!(
            response("inspect", Some(1), error.as_bytes()),
            Err(Failure(1, code))
        );
    }
    let invalid = br#"{"ok":false,"blockers":["secret"]}"#;
    assert_eq!(response("inspect", Some(1), invalid), Err(PROTOCOL));
    assert_eq!(response("inspect", Some(0), invalid), Err(PROTOCOL));
    assert_eq!(
        response("rotate", Some(0), &[valid.as_slice(), valid].concat()),
        Err(PROTOCOL)
    );
    for bad in ["", "+1", "-1", "01", "18446744073709551616"] {
        assert_eq!(number(bad), Err(PROTOCOL));
    }
}

#[test]
fn adapter_is_fixed_and_only_receives_keys_through_its_pipe() {
    let source = assemble("<?php class A {}", "<?php echo 0;").unwrap();
    assert!(!source.contains("<?php"));
    assert_eq!(assemble("<?php ?>", "<?php echo 0;"), Err(INSTALLATION));
    let id = "a".repeat(64);
    let command = docker(&id, &source);
    let args: Vec<_> = command.get_args().map(|s| s.to_str().unwrap()).collect();
    assert!(
        args.contains(&id.as_str()) && args.contains(&"www-data") && args.contains(&"/srv/auth")
    );
    assert_eq!(command.get_envs().count(), 1);
    let mut child = Command::new("/bin/sh");
    child.args([
        "-c",
        r#"
        read -r line
        test "$line" = '{"mode":"inspect","old":"fixture-one","new":"fixture-two"}' || exit 2
        echo 'an error that must be discarded' >&2
        echo '{"ok":true,"mode":"inspect","old":2,"new":0,"changed":0,"blockers":[]}'
    "#,
    ]);
    assert_eq!(
        exchange(child, "inspect", "fixture-one", "fixture-two"),
        Ok(counts(2, 0, 0))
    );
    let mut excessive = Command::new("/bin/sh");
    excessive.args(["-c", "read -r line; printf '%02048d' 0"]);
    assert_eq!(
        exchange(excessive, "inspect", "fixture-one", "fixture-two"),
        Err(PROTOCOL)
    );
}

#[test]
#[ignore = "requires AUTH_API_ROOT and AUTH_ROTATION_PHP with PDO SQLite"]
fn laravel_adapter_preserves_opaque_bytes_in_both_directions() {
    use std::os::unix::fs::DirBuilderExt;

    let root = fs::canonicalize(env::var_os("AUTH_API_ROOT").unwrap()).unwrap();
    let php = fs::canonicalize(env::var_os("AUTH_ROTATION_PHP").unwrap()).unwrap();
    let source = assemble(
        &fs::read_to_string(root.join("app/Services/Authentication/ApplicationKeyRotation.php"))
            .unwrap(),
        &fs::read_to_string(root.join("scripts/rotate-app-key.php")).unwrap(),
    )
    .unwrap();
    let dir = env::temp_dir().join(format!("rotation-fixture-{}", process::id()));
    fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let db = dir.join("auth.sqlite");
    let old = format!("base64:{}QUE=", "QUFB".repeat(10));
    let new = format!("base64:{}QkI=", "QkJC".repeat(10));
    let command = |code: &str| {
        let mut cmd = Command::new(&php);
        cmd.current_dir(&root)
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("APP_CONFIG_CACHE", dir.join("no-config-cache.php"))
            .env("APP_ENV", "testing")
            .env("APP_KEY", &old)
            .env("DB_CONNECTION", "AuthConnection")
            .env("AUTH_DB_URL", format!("sqlite:///{}", db.display()))
            .env("SESSION_DRIVER", "array")
            .env("QUEUE_CONNECTION", "sync")
            .env("CACHE_STORE", "array")
            .env("LOG_CHANNEL", r#""null""#)
            .env("FIXTURE_DB", &db)
            .args(["-r", code]);
        cmd
    };
    let fixture = |step: &str| {
        let status = command(include_str!("rotation-fixture.php.inc"))
            .arg(step)
            .status()
            .unwrap();
        assert!(status.success());
    };
    let call = |action: Action| {
        let (from, to) = action.direction(&old, &new);
        coordinate(action, |mode| exchange(command(&source), mode, from, to))
    };
    fixture("seed");
    assert_eq!(call(Action::Preflight), Ok(2));
    assert_eq!(call(Action::Verify), Err(Failure(1, "verification")));
    assert_eq!(call(Action::Migrate), Ok(2));
    fixture("check-new");
    assert_eq!(call(Action::Verify), Ok(2));
    assert_eq!(call(Action::Rollback), Ok(2));
    fixture("check-old");
    fixture("partial");
    assert_eq!(call(Action::Migrate), Err(Failure(1, "mixed")));
    assert_eq!(call(Action::Resume), Ok(2));
    assert_eq!(call(Action::Resume), Ok(2));
    fixture("check-new");
    assert_eq!(call(Action::Rollback), Ok(2));
    fixture("check-old");
    fs::remove_file(db).unwrap();
    fs::remove_dir(dir).unwrap();
}
