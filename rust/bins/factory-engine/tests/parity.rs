//! S4: the Rust engine's read endpoints answer like the Python engine.
//! Golden files are the Python engine's responses on the same fixture
//! (tests/parity/record.sh); bodies must match byte for byte, except zip
//! archives, whose entries carry timestamps and are compared by content.

#[path = "parity/fixture.rs"]
mod fixture;

use std::collections::BTreeMap;
use std::io::Read;

use axum::body::Body;
use axum::http::Request;
use base64::Engine;
use http_body_util::BodyExt;
use serde_json::Value;
use tower::ServiceExt;

#[test]
#[ignore = "used by tests/parity/record.sh"]
fn write_fixture() {
    fixture::build(std::path::Path::new(
        &std::env::var("PARITY_FIXTURE_DIR").unwrap(),
    ));
}

#[test]
#[ignore = "used by tests/parity/record.sh"]
fn print_requests() {
    println!("{}", serde_json::to_string(fixture::REQUESTS).unwrap());
}

fn zip_entries(bytes: &[u8]) -> BTreeMap<String, Vec<u8>> {
    let mut archive = zip::ZipArchive::new(std::io::Cursor::new(bytes)).unwrap();
    (0..archive.len())
        .map(|i| {
            let mut file = archive.by_index(i).unwrap();
            let mut content = Vec::new();
            file.read_to_end(&mut content).unwrap();
            (file.name().unwrap().into_owned(), content)
        })
        .collect()
}

#[tokio::test]
async fn read_endpoints_answer_like_the_python_engine() {
    let dir = tempfile::tempdir().unwrap();
    fixture::build(dir.path());
    let app = factory_engine::tasks::router(dir.path().to_path_buf());
    let golden_dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/golden");
    for (name, path) in fixture::REQUESTS {
        let golden: Value = serde_json::from_str(
            &std::fs::read_to_string(golden_dir.join(format!("{name}.json"))).unwrap(),
        )
        .unwrap();
        let request = Request::get(*path)
            .header("host", "127.0.0.1")
            .body(Body::empty())
            .unwrap();
        let response = app.clone().oneshot(request).await.unwrap();
        let header = |key: &str| {
            response
                .headers()
                .get(key)
                .map(|v| v.to_str().unwrap().to_owned())
        };
        assert_eq!(
            response.status().as_u16() as u64,
            golden["status"].as_u64().unwrap(),
            "{name}: status"
        );
        assert_eq!(
            header("content-type").as_deref(),
            golden["content_type"].as_str(),
            "{name}: content-type"
        );
        assert_eq!(
            header("content-disposition").as_deref(),
            golden["content_disposition"].as_str(),
            "{name}: disposition"
        );
        let body = response
            .into_body()
            .collect()
            .await
            .unwrap()
            .to_bytes()
            .to_vec();
        let expected = base64::engine::general_purpose::STANDARD
            .decode(golden["body_base64"].as_str().unwrap())
            .unwrap();
        if name.starts_with("zip") {
            assert_eq!(
                zip_entries(&body),
                zip_entries(&expected),
                "{name}: archive entries"
            );
        } else {
            assert_eq!(
                String::from_utf8_lossy(&body),
                String::from_utf8_lossy(&expected),
                "{name}: body"
            );
        }
    }
}
