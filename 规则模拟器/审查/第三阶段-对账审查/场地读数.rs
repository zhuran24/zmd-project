use super::*;
#[test]
fn read_rectangles() {
    let dir = std::path::PathBuf::from(std::env::var("AUDIT_WORK").unwrap());
    let cases: Vec<Value> =
        serde_json::from_slice(&std::fs::read(dir.join("sites.json")).unwrap()).unwrap();
    let mut results = vec![];
    for case in cases {
        let (raw, _) = read_example(&case).unwrap();
        let site = build_site(raw).unwrap();
        results.push(site.max_empty_rect().map(|r| {
            (
                r.pos.i(),
                r.pos.j(),
                r.width,
                r.height,
                r.area,
                r.short_side,
            )
        }));
    }
    std::fs::write(dir.join("rect.json"), serde_json::to_vec(&results).unwrap()).unwrap();
}
