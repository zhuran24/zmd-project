#[test]
fn equality_domain() -> Res<()> {
    let a = cases::base(&[], vec![], vec![], vec![], json!({}))?;
    let b = cases::base(
        &[Event::Build(0, 传送带)],
        vec![],
        vec![],
        vec![],
        json!({}),
    )?;
    assert_eq!(a.snapshot(), json!({}));
    assert_eq!(a.snapshot(), b.snapshot());
    assert!(a.0.state != b.0.state);
    Ok(())
}
