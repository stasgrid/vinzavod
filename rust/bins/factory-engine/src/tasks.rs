//! Read endpoints of the Python engine, ported: tasks, files, source
//! archive, diff and patch. The task store (`<data>/<id>/task.json`, written
//! by the Python engine) is read only; task documents are passed through with
//! their key order, so responses match the Python engine byte for byte.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Arc;

use axum::Router;
use axum::extract::{Path as UrlPath, State};
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use serde_json::{Value, json};

struct Store {
    root: PathBuf,
}

pub fn router(root: PathBuf) -> Router {
    Router::new()
        .route("/api/tasks", get(list))
        .route("/api/tasks/{id}", get(show))
        .route("/api/tasks/{id}/files", get(files))
        .route("/api/tasks/{id}/source.zip", get(source))
        .route("/api/tasks/{id}/diff", get(diff))
        .route("/api/tasks/{id}/changes.patch", get(patch))
        .with_state(Arc::new(Store { root }))
}

impl Store {
    /// Newest first, like the Python store.
    fn list(&self) -> Vec<Value> {
        let mut tasks: Vec<Value> = std::fs::read_dir(&self.root)
            .into_iter()
            .flatten()
            .filter_map(|entry| entry.ok())
            .filter_map(|entry| std::fs::read(entry.path().join("task.json")).ok())
            .filter_map(|bytes| serde_json::from_slice(&bytes).ok())
            .collect();
        tasks.sort_by(|a, b| text(b, "created_at").cmp(text(a, "created_at")));
        tasks
    }

    /// The Python store accepts only 12-character alphanumeric ids.
    fn get(&self, id: &str) -> Option<Value> {
        if id.chars().count() != 12 || !id.chars().all(char::is_alphanumeric) {
            return None;
        }
        serde_json::from_slice(&std::fs::read(self.root.join(id).join("task.json")).ok()?).ok()
    }
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or("")
}

/// The Python engine's JSON: compact, UTF-8, keys in document order.
fn json_response(status: StatusCode, value: &Value) -> Response {
    (
        status,
        [(header::CONTENT_TYPE, "application/json")],
        value.to_string(),
    )
        .into_response()
}

fn not_found() -> Response {
    json_response(
        StatusCode::NOT_FOUND,
        &json!({"detail": "Задача не найдена"}),
    )
}

fn not_ready() -> Response {
    json_response(
        StatusCode::CONFLICT,
        &json!({"detail": "Изменения ещё не готовы"}),
    )
}

fn internal_error() -> Response {
    (
        StatusCode::INTERNAL_SERVER_ERROR,
        [(header::CONTENT_TYPE, "text/plain; charset=utf-8")],
        "Internal Server Error",
    )
        .into_response()
}

/// Reads and then answers off the async runtime.
async fn blocking(work: impl FnOnce() -> Response + Send + 'static) -> Response {
    tokio::task::spawn_blocking(work)
        .await
        .unwrap_or_else(|_| internal_error())
}

async fn list(State(store): State<Arc<Store>>) -> Response {
    blocking(move || json_response(StatusCode::OK, &Value::Array(store.list()))).await
}

async fn show(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || match store.get(&id) {
        Some(task) => json_response(StatusCode::OK, &task),
        None => not_found(),
    })
    .await
}

async fn files(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || match store.get(&id) {
        Some(task) => json_response(
            StatusCode::OK,
            &json!({"files": task.get("files").cloned().unwrap_or(Value::Null)}),
        ),
        None => not_found(),
    })
    .await
}

async fn source(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || {
        let Some(task) = store.get(&id) else {
            return not_found();
        };
        let Ok(archive) = zip_files(&task) else {
            return internal_error();
        };
        let disposition = format!("attachment; filename=\"{}.zip\"", text(&task, "slug"));
        (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "application/zip".to_owned()),
                (header::CONTENT_DISPOSITION, disposition),
            ],
            archive,
        )
            .into_response()
    })
    .await
}

fn zip_files(task: &Value) -> zip::result::ZipResult<Vec<u8>> {
    let mut archive = zip::ZipWriter::new(std::io::Cursor::new(Vec::new()));
    let options = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    for file in task
        .get("files")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        archive.start_file(text(file, "path"), options)?;
        archive.write_all(text(file, "content").as_bytes())?;
    }
    Ok(archive.finish()?.into_inner())
}

async fn diff(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || {
        let Some(task) = store.get(&id) else {
            return not_found();
        };
        let Some(repository) = task.get("repository").filter(|r| truthy(r)) else {
            return not_ready();
        };
        let diff = if text(repository, "type") == "github" {
            isolated_git(
                &store.root.join(&id).join("repository.git"),
                &[
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--text",
                    text(repository, "base_commit"),
                    text(repository, "commit"),
                ],
            )
            .map(|out| String::from_utf8_lossy(&out).into_owned())
        } else {
            workspace_git(
                &store.root.join(&id).join("workspace"),
                &[
                    "diff",
                    "main...HEAD",
                    "--",
                    "app.py",
                    "index.html",
                    "Dockerfile",
                ],
            )
        };
        match diff {
            Ok(diff) => json_response(
                StatusCode::OK,
                &json!({"diff": diff, "repository": repository}),
            ),
            Err(()) => internal_error(),
        }
    })
    .await
}

async fn patch(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || {
        let Some(task) = store.get(&id) else {
            return not_found();
        };
        let Some(repository) = task.get("repository").filter(|r| truthy(r)) else {
            return not_ready();
        };
        let root = store
            .root
            .join(&id)
            .join(if text(repository, "type") == "github" {
                "repository.git"
            } else {
                "workspace"
            });
        let args = [
            "format-patch",
            "--stdout",
            "--always",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "-1",
            text(repository, "commit"),
        ];
        match isolated_git(&root, &args) {
            Ok(patch) => (
                StatusCode::OK,
                [
                    (
                        header::CONTENT_TYPE,
                        "text/x-patch; charset=utf-8".to_owned(),
                    ),
                    (
                        header::CONTENT_DISPOSITION,
                        format!("attachment; filename=\"{id}.patch\""),
                    ),
                ],
                patch,
            )
                .into_response(),
            Err(()) => internal_error(),
        }
    })
    .await
}

/// Python truthiness for the `repository` field: null, {} and "" mean none.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Object(o) => !o.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::String(s) => !s.is_empty(),
        Value::Number(_) => true,
    }
}

const GIT_SAFETY: &[&str] = &[
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "user.name=Software Factory",
    "-c",
    "user.email=factory@localhost",
];

/// The Python engine's `git()` helper: trimmed text output.
fn workspace_git(root: &Path, args: &[&str]) -> Result<String, ()> {
    let out = Command::new("git")
        .arg("-C")
        .arg(root)
        .args(GIT_SAFETY)
        .args(args)
        .output()
        .map_err(|_| ())?;
    if !out.status.success() {
        return Err(());
    }
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_owned())
}

/// The Python engine's `_isolated_git()`: no inherited configuration,
/// helpers, credentials or LFS.
fn isolated_git(root: &Path, args: &[&str]) -> Result<Vec<u8>, ()> {
    let out = Command::new("git")
        .env_clear()
        .envs([
            ("PATH", "/bin:/usr/bin"),
            ("LC_ALL", "C"),
            ("HOME", "/dev/null"),
            ("GIT_CONFIG_NOSYSTEM", "1"),
            ("GIT_CONFIG_GLOBAL", "/dev/null"),
            ("GIT_ATTR_NOSYSTEM", "1"),
            ("GIT_TERMINAL_PROMPT", "0"),
            ("GIT_LFS_SKIP_SMUDGE", "1"),
            ("GIT_ALLOW_PROTOCOL", "https"),
            ("GIT_NO_REPLACE_OBJECTS", "1"),
        ])
        .arg("-C")
        .arg(root)
        .args([
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.attributesFile=/dev/null",
            "-c",
            "credential.helper=",
        ])
        .args([
            "-c",
            "http.followRedirects=false",
            "-c",
            "fetch.fsckObjects=true",
        ])
        .args([
            "-c",
            "user.name=Software Factory",
            "-c",
            "user.email=factory@localhost",
        ])
        .args(args)
        .output()
        .map_err(|_| ())?;
    if out.status.success() {
        Ok(out.stdout)
    } else {
        Err(())
    }
}
