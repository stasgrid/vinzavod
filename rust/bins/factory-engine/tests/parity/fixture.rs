//! Builds a Python-engine data directory with deterministic git history, so
//! the Python engine (golden files) and the Rust engine read identical bytes.

use std::path::Path;
use std::process::Command;

use serde_json::{Value, json};

const DATE: &str = "2026-11-01T10:00:00+00:00";

fn git(dir: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args([
            "-c",
            "user.name=Software Factory",
            "-c",
            "user.email=factory@localhost",
        ])
        .args(args)
        .env("GIT_AUTHOR_DATE", DATE)
        .env("GIT_COMMITTER_DATE", DATE)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap().trim().to_owned()
}

fn write(path: &Path, text: &str) {
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, text).unwrap();
}

fn files() -> Value {
    json!([
        {"path": "app.py", "content": "print('Привет')\n"},
        {"path": "index.html", "content": "<!doctype html><html><body>Заявки</body></html>\n"},
    ])
}

fn task(id: &str, created_at: &str, extra: Value) -> Value {
    let mut task = json!({
        "id": id, "title": format!("Задача {id}"), "prompt": "Сделай сервис «Заявки»\nс формой",
        "slug": format!("app-{id}"), "status": "review", "created_at": created_at, "updated_at": created_at,
        "stages": [{"name": "Задача", "status": "complete"}, {"name": "Разработка", "status": "pending"}],
        "logs": [{"time": created_at, "stage": "generate", "message": "Готово: 2 файла, 0.25 с"}],
        "files": files(), "deployments": [], "error": null,
        "agent": {"name": "E2B", "model": "codex/gpt"}, "progress": 12.5, "manual_actions": 0, "autopilot": false,
    });
    for (key, value) in extra.as_object().unwrap() {
        task[key] = value.clone();
    }
    task
}

/// `local` (workspace git), `github` (repository.git) and a task without changes.
pub fn build(root: &Path) {
    // local: the Python record_changes() layout
    let id = "aaaaaaaaaaa1";
    let workspace = root.join(id).join("workspace");
    write(&workspace.join("app.py"), "print('Привет')\n");
    write(
        &workspace.join("index.html"),
        "<!doctype html><html><body>Заявки</body></html>\n",
    );
    git(&workspace, &["init", "-q", "-b", "main"]);
    git(
        &workspace,
        &[
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "Initialize factory workspace",
        ],
    );
    git(
        &workspace,
        &["checkout", "-q", "-b", &format!("agent/{id}")],
    );
    git(&workspace, &["add", "--", "app.py", "index.html"]);
    git(
        &workspace,
        &["commit", "-q", "-m", "Implement requested service"],
    );
    let commit = git(&workspace, &["rev-parse", "HEAD"]);
    let repository = json!({"branch": format!("agent/{id}"), "commit": commit, "type": "local", "remote_pr": false});
    write(
        &root.join(id).join("task.json"),
        &task(
            id,
            "2026-11-02T09:00:00+00:00",
            json!({"repository": repository}),
        )
        .to_string(),
    );

    // github: a fetched repository with a base and a factory commit
    let id = "bbbbbbbbbbb2";
    let repo = root.join(id).join("repository.git");
    write(&repo.join("factory-app/app.py"), "print('v1')\n");
    git(&repo, &["init", "-q", "-b", "main"]);
    git(&repo, &["add", "--", "factory-app/app.py"]);
    git(&repo, &["commit", "-q", "-m", "Base"]);
    let base = git(&repo, &["rev-parse", "HEAD"]);
    write(&repo.join("factory-app/app.py"), "print('v2')\n");
    git(&repo, &["commit", "-q", "-am", "Update factory-app"]);
    let commit = git(&repo, &["rev-parse", "HEAD"]);
    let repository = json!({"type": "github", "url": "https://github.com/stasgrid/example", "base_branch": "main",
        "base_commit": base, "branch": format!("agent/{id}"), "commit": commit,
        "changed_paths": ["factory-app/app.py"], "remote_pr": false});
    write(
        &root.join(id).join("task.json"),
        &task(
            id,
            "2026-11-03T09:00:00+00:00",
            json!({"repository": repository}),
        )
        .to_string(),
    );

    // no repository yet
    let id = "ccccccccccc3";
    write(
        &root.join(id).join("task.json"),
        &task(
            id,
            "2026-11-01T09:00:00+00:00",
            json!({"status": "failed", "files": []}),
        )
        .to_string(),
    );
}

/// The requests compared with the Python engine, as (golden name, path).
pub const REQUESTS: &[(&str, &str)] = &[
    ("tasks", "/api/tasks"),
    ("task-local", "/api/tasks/aaaaaaaaaaa1"),
    ("task-missing", "/api/tasks/zzzzzzzzzzz9"),
    ("task-invalid-id", "/api/tasks/short"),
    ("files-local", "/api/tasks/aaaaaaaaaaa1/files"),
    ("zip-local", "/api/tasks/aaaaaaaaaaa1/source.zip"),
    ("diff-local", "/api/tasks/aaaaaaaaaaa1/diff"),
    ("diff-github", "/api/tasks/bbbbbbbbbbb2/diff"),
    ("diff-none", "/api/tasks/ccccccccccc3/diff"),
    ("patch-local", "/api/tasks/aaaaaaaaaaa1/changes.patch"),
    ("patch-github", "/api/tasks/bbbbbbbbbbb2/changes.patch"),
    ("patch-none", "/api/tasks/ccccccccccc3/changes.patch"),
];
