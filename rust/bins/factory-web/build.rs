//! Brand assets (the font and the logos) are not part of the repository: a
//! clean clone builds without them and the portal answers 404 for them. When
//! the files are present in `static/`, they are embedded like the others.

use std::path::Path;

const OPTIONAL: &[(&str, &str)] = &[
    ("cloud-ru-logo.svg", "image/svg+xml"),
    ("manrope.ttf", "font/ttf"),
    ("vinzavod-logo.svg", "image/svg+xml"),
];

fn main() {
    let manifest = std::env::var("CARGO_MANIFEST_DIR").expect("cargo sets CARGO_MANIFEST_DIR");
    let statics = Path::new(&manifest).join("../../../static");
    let mut code = String::from(
        "/// Brand assets found in static/ at build time.\npub const OPTIONAL_ASSETS: &[(&str, &[u8], &str)] = &[\n",
    );
    for (name, content_type) in OPTIONAL {
        let path = statics.join(name);
        println!("cargo:rerun-if-changed={}", path.display());
        if let Ok(path) = path.canonicalize() {
            code += &format!(
                "    ({name:?}, include_bytes!({:?}), {content_type:?}),\n",
                path.display().to_string()
            );
        }
    }
    code += "];\n";
    let out = Path::new(&std::env::var("OUT_DIR").expect("cargo sets OUT_DIR"))
        .join("optional_assets.rs");
    std::fs::write(out, code).expect("write optional_assets.rs");
}
