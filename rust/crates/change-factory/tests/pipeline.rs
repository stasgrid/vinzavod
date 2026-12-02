//! S2: the change pipeline end to end, with a scripted model.

use std::path::Path;
use std::process::Command;
use std::sync::Mutex;

use change_factory::{
    ChangePlan, ChangeRequest, EvalMismatch, Finding, FindingKind, Intent, Model, Outcome,
    Regulation, RegulationIssue, Rules, Ticket, Workspace, run,
};

const RULES: &str = r#"
[[intent]]
name = "incidents"
owner = "SRE"
any = ["недоступ", "ошибк"]
action = "queue:sre"

[[intent]]
name = "quota"
owner = "Команда квот"
any = ["квот"]
action = "queue:quota-manual"
"#;

/// The model at the system boundary: answers are scripted per test.
struct ScriptedModel {
    plan: ChangePlan,
    regulation_issues: Vec<RegulationIssue>,
    in_scope: Vec<String>,
    /// Returned by `revise`; `None` repeats the previous plan.
    revised: Option<ChangePlan>,
    /// Ticket id, label and diagnosis passed to each `revise` call.
    revisions: Mutex<Vec<Vec<(String, bool, String)>>>,
}

impl ScriptedModel {
    fn new(plan: ChangePlan, regulation_issues: Vec<RegulationIssue>, in_scope: &[&str]) -> Self {
        Self {
            plan,
            regulation_issues,
            in_scope: in_scope.iter().map(|s| s.to_string()).collect(),
            revised: None,
            revisions: Mutex::new(vec![]),
        }
    }
}

impl Model for ScriptedModel {
    fn plan(&self, _request: &str, _rules: &Rules) -> Result<ChangePlan, String> {
        Ok(self.plan.clone())
    }
    fn review_regulations(
        &self,
        _plan: &ChangePlan,
        _regulations: &[Regulation],
    ) -> Result<Vec<RegulationIssue>, String> {
        Ok(self.regulation_issues.clone())
    }
    fn label(&self, _request: &str, _tickets: &[Ticket]) -> Result<Vec<String>, String> {
        Ok(self.in_scope.clone())
    }
    fn revise(
        &self,
        _request: &str,
        _rules: &Rules,
        plan: &ChangePlan,
        mismatches: &[EvalMismatch],
    ) -> Result<ChangePlan, String> {
        let seen = mismatches
            .iter()
            .map(|m| (m.ticket.id.clone(), m.in_scope, m.why.clone()))
            .collect();
        self.revisions.lock().unwrap().push(seen);
        Ok(self.revised.clone().unwrap_or_else(|| plan.clone()))
    }
}

fn ticket(id: &str, date: &str, text: &str) -> Ticket {
    Ticket {
        id: id.into(),
        date: date.into(),
        subject: text.into(),
        text: text.into(),
    }
}

fn git(repo: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap()
}

fn workspace(dir: &Path) -> Workspace {
    workspace_with(dir, RULES, &[])
}

fn workspace_with(dir: &Path, rules: &str, extra: &[Ticket]) -> Workspace {
    let repo = dir.join("rules-repo");
    std::fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-q", "-b", "main"]);
    git(&repo, &["config", "user.name", "test"]);
    git(&repo, &["config", "user.email", "test@example.test"]);
    std::fs::write(repo.join("rules.toml"), rules).unwrap();
    git(&repo, &["add", "rules.toml"]);
    git(&repo, &["commit", "-q", "-m", "initial rules"]);
    Workspace {
        rules_repo: repo,
        tickets: vec![
            ticket("t1", "2026-11-02", "Прошу увеличить квоту до 4 GPU"),
            ticket("t2", "2026-11-03", "Нужна квота 16 GPU"),
            ticket("t3", "2026-11-10", "Ошибка: 2 GPU недоступны"),
            ticket("t4", "2026-11-15", "Квота 32 vCPU"),
        ]
        .into_iter()
        .chain(extra.iter().cloned())
        .collect(),
        regulations: vec![Regulation {
            id: "capacity".into(),
            title: "Выделение GPU-мощностей".into(),
            owner: "Иванова А., capacity planning".into(),
            text: "Квоты больше 8 GPU согласует capacity planning.".into(),
        }],
    }
}

fn gpu_plan(any: &[&str], none: &[&str]) -> ChangePlan {
    ChangePlan {
        understanding: "запросы на квоту GPU до 8 штук".into(),
        mechanism: "новый интент".into(),
        source_intent: "quota".into(),
        intent: Intent {
            name: "gpu_quota_auto".into(),
            owner: "Команда квот".into(),
            any: any.iter().map(|s| s.to_string()).collect(),
            all: vec![],
            none: none.iter().map(|s| s.to_string()).collect(),
            max_quantity: Some(8),
            min_quantity: None,
            action: "auto-approve".into(),
        },
    }
}

fn request(text: &str) -> ChangeRequest {
    ChangeRequest {
        id: "c1".into(),
        text: text.into(),
    }
}

fn branches(repo: &Path) -> String {
    git(repo, &["branch", "--format=%(refname:short)"])
}

#[test]
fn contradiction_with_a_regulation_is_refused_with_its_owner() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace(dir.path());
    let model = ScriptedModel::new(
        gpu_plan(&["gpu"], &[]),
        vec![RegulationIssue {
            regulation: "capacity".into(),
            contradiction: "Автоодобрение любых GPU-квот обходит согласование больше 8 GPU".into(),
            proposal: "Автоодобрять только квоты до 8 GPU".into(),
        }],
        &[],
    );
    let outcome = run(
        &request("Все запросы на квоту GPU одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::NeedsAgreement {
        findings, replay, ..
    } = outcome
    else {
        panic!("expected a refusal")
    };
    let replay = replay.expect("a refusal still shows what would change");
    assert_eq!(replay.changed(), 1, "t1 would move to the new intent");
    assert_eq!(
        findings,
        vec![Finding {
            kind: FindingKind::Regulation,
            owner: "Иванова А., capacity planning".into(),
            reason: "Выделение GPU-мощностей: Автоодобрение любых GPU-квот обходит согласование больше 8 GPU".into(),
            proposal: "Автоодобрять только квоты до 8 GPU".into(),
        }]
    );
    assert_eq!(
        branches(&workspace.rules_repo),
        "main\n",
        "a refused change must not leave a branch"
    );
}

fn show(repo: &Path, object: &str) -> String {
    git(repo, &["show", object])
}

#[test]
fn a_clean_change_becomes_a_branch_with_rules_eval_and_summary() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace(dir.path());
    let model = ScriptedModel::new(gpu_plan(&["gpu"], &[]), vec![], &["t1"]);
    let outcome = run(
        &request("Запросы на квоту GPU до 8 штук одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::Ready(change) = outcome else {
        panic!("expected a ready change, got {outcome:?}")
    };
    let repo = &workspace.rules_repo;

    assert_eq!(change.branch, "change/c1");
    assert_eq!(
        show(repo, "main:rules.toml"),
        RULES,
        "main must stay untouched"
    );
    let branch_rules = Rules::from_toml(&show(repo, "change/c1:rules.toml")).unwrap();
    let order: Vec<&str> = branch_rules
        .intents
        .iter()
        .map(|i| i.name.as_str())
        .collect();
    assert_eq!(order, ["incidents", "gpu_quota_auto", "quota"]);

    let eval: serde_json::Value =
        serde_json::from_str(&show(repo, "change/c1:evals/gpu_quota_auto.json")).unwrap();
    assert_eq!(
        eval,
        serde_json::json!([
            {"ticket": "t1", "text": "Прошу увеличить квоту до 4 GPU", "in_scope": true},
            {"ticket": "t2", "text": "Нужна квота 16 GPU", "in_scope": false},
            {"ticket": "t4", "text": "Квота 32 vCPU", "in_scope": false},
        ])
    );
    assert!(
        change.patch.contains("+name = \"gpu_quota_auto\""),
        "patch shows the new intent"
    );

    assert_eq!(
        change.summary,
        "Все проверили.\n\
         Будем обрабатывать по-новому: запросы на квоту GPU до 8 штук. Таких обращений в неделю: 0,5 (по истории тикетов).\n\
         Было: интент quota, обработка queue:quota-manual.\n\
         Стало: интент gpu_quota_auto, обработка auto-approve.\n\
         Создан интент gpu_quota_auto и правила обработки (механизм: новый интент).\n\
         Противоречий в логике нет: изменение забирает тикеты только у интента quota.\n\
         Противоречий в регламентах нет: проверено регламентов: 1.\n\
         Eval готов: пройдено 3 из 3, evals/gpu_quota_auto.json.\n"
    );
}

#[test]
fn taking_tickets_from_another_teams_intent_is_refused_with_its_owner() {
    let dir = tempfile::tempdir().unwrap();
    let rules = format!(
        "{RULES}\n[[intent]]\nname = \"billing\"\nowner = \"Биллинг\"\nany = [\"счёт\"]\naction = \"queue:billing\"\n"
    );
    let workspace = workspace_with(
        dir.path(),
        &rules,
        &[ticket("t5", "2026-11-12", "Счёт за 2 GPU выставлен дважды")],
    );
    let model = ScriptedModel::new(gpu_plan(&["gpu"], &[]), vec![], &["t1"]);
    let outcome = run(
        &request("Запросы на квоту GPU до 8 штук одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::NeedsAgreement { findings, .. } = outcome else {
        panic!("expected a refusal, got {outcome:?}")
    };
    assert_eq!(
        findings,
        vec![Finding {
            kind: FindingKind::Conflict,
            owner: "Биллинг".into(),
            reason: "Новый интент gpu_quota_auto забирает тикеты интента billing: t5".into(),
            proposal: "Сузить условия интента gpu_quota_auto, чтобы он не забирал эти тикеты, или согласовать передачу с владельцем интента billing".into(),
        }, Finding {
            // The independent labels agree: the billing ticket is not a GPU quota request.
            kind: FindingKind::Eval,
            owner: "Команда фабрики".into(),
            reason: "Правила расходятся с независимой разметкой на 1 из 4 тикетов: t5".into(),
            proposal: "Уточнить запрос или условия интента gpu_quota_auto и запустить заново".into(),
        }]
    );
    assert_eq!(branches(&workspace.rules_repo), "main\n");
}

#[test]
fn rules_that_disagree_with_the_independent_labels_fail_the_eval() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace(dir.path());
    // The labeller says the 16-GPU ticket is in scope too; the rules keep it manual.
    let model = ScriptedModel::new(gpu_plan(&["gpu"], &[]), vec![], &["t1", "t2"]);
    let outcome = run(
        &request("Запросы на квоту GPU одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::NeedsAgreement { findings, .. } = outcome else {
        panic!("expected a refusal, got {outcome:?}")
    };
    assert_eq!(
        findings,
        vec![Finding {
            kind: FindingKind::Eval,
            owner: "Команда фабрики".into(),
            reason: "Правила расходятся с независимой разметкой на 1 из 3 тикетов: t2".into(),
            proposal: "Уточнить запрос или условия интента gpu_quota_auto и запустить заново"
                .into(),
        }]
    );
    assert_eq!(branches(&workspace.rules_repo), "main\n");
}

/// A narrow intent that misses "Нужна квота на 2 GPU" (no "увелич").
fn narrow_plan() -> ChangePlan {
    let mut plan = gpu_plan(&["увелич"], &[]);
    plan.intent.all = vec!["квот".into(), "gpu".into()];
    plan
}

#[test]
fn an_eval_failure_is_repaired_from_the_mismatched_tickets() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace_with(
        dir.path(),
        RULES,
        &[ticket("t5", "2026-11-12", "Нужна квота на 2 GPU")],
    );
    let mut fixed = narrow_plan();
    fixed.intent.any = vec![];
    let model = ScriptedModel {
        revised: Some(fixed),
        ..ScriptedModel::new(narrow_plan(), vec![], &["t1", "t5"])
    };
    let outcome = run(
        &request("Запросы на квоту GPU до 8 штук одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::Ready(change) = outcome else {
        panic!("expected a ready change, got {outcome:?}")
    };
    assert_eq!(
        *model.revisions.lock().unwrap(),
        vec![vec![(
            "t5".to_owned(),
            true,
            "нет ни одного фрагмента из any: увелич".to_owned()
        )]]
    );
    assert_eq!(change.revisions, 1);
    assert!(
        change
            .summary
            .contains("Правила уточнены по eval: 1 раз.\n"),
        "{}",
        change.summary
    );
    let branch_rules =
        Rules::from_toml(&show(&workspace.rules_repo, "change/c1:rules.toml")).unwrap();
    assert!(
        branch_rules
            .intent("gpu_quota_auto")
            .unwrap()
            .any
            .is_empty(),
        "the revised intent is committed"
    );
}

#[test]
fn repairs_stop_after_two_attempts() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace_with(
        dir.path(),
        RULES,
        &[ticket("t5", "2026-11-12", "Нужна квота на 2 GPU")],
    );
    let model = ScriptedModel::new(narrow_plan(), vec![], &["t1", "t5"]);
    let outcome = run(
        &request("Запросы на квоту GPU до 8 штук одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let Outcome::NeedsAgreement { findings, .. } = outcome else {
        panic!("expected a refusal, got {outcome:?}")
    };
    assert_eq!(findings.len(), 1);
    assert_eq!(findings[0].kind, FindingKind::Eval);
    assert_eq!(model.revisions.lock().unwrap().len(), 2);
    assert_eq!(branches(&workspace.rules_repo), "main\n");
}

#[test]
fn mismatches_explain_which_condition_failed() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace(dir.path());
    // Labels: only the 16-GPU ticket t2 is in scope; the plan takes t1 instead.
    let mut plan = gpu_plan(&["квот"], &[]);
    plan.intent.max_quantity = Some(8);
    let model = ScriptedModel::new(plan, vec![], &["t2"]);
    let _ = run(
        &request("Квоты до 8 одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap();
    let first = model.revisions.lock().unwrap()[0].clone();
    assert!(
        first.contains(&(
            "t2".to_owned(),
            true,
            "число 16 больше max_quantity 8".to_owned()
        )),
        "{first:?}"
    );
    assert!(
        first.contains(&(
            "t1".to_owned(),
            false,
            "правило сработало, а по разметке тикет не относится к запросу".to_owned()
        )),
        "{first:?}"
    );
}

#[test]
fn intent_names_from_the_model_are_validated() {
    let dir = tempfile::tempdir().unwrap();
    let workspace = workspace(dir.path());
    let mut plan = gpu_plan(&["gpu"], &[]);
    plan.intent.name = "../../escape".into();
    let model = ScriptedModel::new(plan, vec![], &["t1"]);
    let error = run(
        &request("Квоты GPU до 8 одобрять автоматически"),
        &workspace,
        &model,
    )
    .unwrap_err();
    assert!(error.contains("имя интента"), "{error}");
    assert!(!dir.path().join("escape.json").exists());
    assert_eq!(branches(&workspace.rules_repo), "main\n");
}
