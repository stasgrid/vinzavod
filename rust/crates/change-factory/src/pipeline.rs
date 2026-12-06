//! The change pipeline: plan, check regulations, build, replay, check
//! conflicts, evaluate, prepare the branch and the summary. The model only
//! plans, judges regulations and labels tickets; owners come from the
//! registries and every summary line comes from an artifact.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};

use crate::replay::{ReplayReport, replay};
use crate::rules::{Intent, Rules, Ticket};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChangeRequest {
    pub id: String,
    pub text: String,
}

/// What the pipeline reads: the automation's rules repository, the ticket
/// history and the regulations registry.
pub struct Workspace {
    pub rules_repo: PathBuf,
    pub tickets: Vec<Ticket>,
    pub regulations: Vec<Regulation>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Regulation {
    pub id: String,
    pub title: String,
    /// Who to talk to about this regulation.
    pub owner: String,
    pub text: String,
}

/// The model's proposal: a new intent split out of an existing one.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChangePlan {
    /// One line: which requests will now be handled differently.
    pub understanding: String,
    /// Where the change goes: a new intent, a RAG instruction or a script.
    pub mechanism: String,
    /// The existing intent the new one takes tickets from.
    pub source_intent: String,
    pub intent: Intent,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct RegulationIssue {
    /// Regulation id from the registry.
    pub regulation: String,
    pub contradiction: String,
    pub proposal: String,
}

/// The model behind the pipeline (Codex in production, scripted in tests).
pub trait Model: Send + Sync {
    fn plan(&self, request: &str, rules: &Rules) -> Result<ChangePlan, String>;
    fn review_regulations(
        &self,
        plan: &ChangePlan,
        regulations: &[Regulation],
    ) -> Result<Vec<RegulationIssue>, String>;
    /// Ids of the tickets the request is about, judged without the rules.
    fn label(&self, request: &str, tickets: &[Ticket]) -> Result<Vec<String>, String>;
    /// A corrected plan, given the tickets where the plan's rules disagreed
    /// with the labels.
    fn revise(
        &self,
        request: &str,
        rules: &Rules,
        plan: &ChangePlan,
        mismatches: &[EvalMismatch],
    ) -> Result<ChangePlan, String>;
}

/// A ticket the new rules route differently from its label.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EvalMismatch {
    pub ticket: Ticket,
    /// The label: should the new intent handle this ticket?
    pub in_scope: bool,
    /// Where the new rules actually send it.
    pub routed_to: Option<String>,
    /// Which condition of the new intent caused the disagreement.
    pub why: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum FindingKind {
    Regulation,
    Conflict,
    Eval,
}

/// A reason to stop and agree with someone before the change can go ahead.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Finding {
    pub kind: FindingKind,
    pub owner: String,
    pub reason: String,
    pub proposal: String,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Outcome {
    /// Everything checked: a branch is ready for the factory team's review.
    Ready(Box<ReadyChange>),
    NeedsAgreement {
        plan: Box<ChangePlan>,
        findings: Vec<Finding>,
        /// Present when the change got as far as the replay.
        replay: Option<ReplayReport>,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ReadyChange {
    pub plan: ChangePlan,
    pub branch: String,
    pub commit: String,
    pub patch: String,
    pub summary: String,
    pub replay: ReplayReport,
    pub eval: EvalReport,
    /// Times the plan was revised from eval mismatches.
    pub revisions: usize,
}

/// Tickets labelled by the model without seeing the rules, checked against
/// what the new rules do with them.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct EvalReport {
    /// Path of the eval set in the rules repository.
    pub file: String,
    pub cases: Vec<EvalCase>,
    /// Per case: do the new rules agree with the label?
    pub agrees: Vec<bool>,
    pub passed: usize,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct EvalCase {
    pub ticket: String,
    /// Kept so the eval set can be rerun from the rules repository alone.
    pub text: String,
    pub in_scope: bool,
}

impl EvalReport {
    /// The failed cases with their tickets and actual routes, for a revision.
    /// Diagnoses each against the new intent's conditions, for a revision.
    pub fn mismatches(&self, report: &ReplayReport, intent: &Intent) -> Vec<EvalMismatch> {
        let failed: HashSet<&str> = self.failed().collect();
        report
            .rows
            .iter()
            .filter(|row| failed.contains(row.ticket.id.as_str()))
            .map(|row| {
                let in_scope = self
                    .cases
                    .iter()
                    .any(|c| c.ticket == row.ticket.id && c.in_scope);
                let why = if !in_scope {
                    "правило сработало, а по разметке тикет не относится к запросу".to_owned()
                } else {
                    let reasons = intent.diagnose(&row.ticket);
                    if reasons.is_empty() {
                        let earlier = row.after.as_deref().unwrap_or("без интента");
                        format!("тикет раньше забирает интент {earlier}")
                    } else {
                        reasons.join("; ")
                    }
                };
                EvalMismatch {
                    ticket: row.ticket.clone(),
                    in_scope,
                    routed_to: row.after.clone(),
                    why,
                }
            })
            .collect()
    }

    /// Tickets where the new rules disagree with the labels.
    pub fn failed(&self) -> impl Iterator<Item = &str> {
        self.cases
            .iter()
            .zip(&self.agrees)
            .filter(|(_, ok)| !**ok)
            .map(|(case, _)| case.ticket.as_str())
    }
}

/// How many times a plan is revised from eval mismatches before giving up.
const MAX_REVISIONS: usize = 2;

pub fn run(
    request: &ChangeRequest,
    workspace: &Workspace,
    model: &dyn Model,
) -> Result<Outcome, String> {
    let rules_text = std::fs::read_to_string(workspace.rules_repo.join("rules.toml"))
        .map_err(|e| format!("rules.toml: {e}"))?;
    let rules = Rules::from_toml(&rules_text)?;
    let mut plan = checked(model.plan(&request.text, &rules)?)?;
    let mut labels = HashMap::new();
    let mut revisions = 0;
    loop {
        // Contradicting a regulation is for its owner to resolve, never repaired here.
        let findings = regulation_findings(&plan, workspace, model)?;
        if !findings.is_empty() {
            // Still show what the change would do: its owner decides on that.
            let replay = insert_intent(&rules_text, &rules, &plan)
                .and_then(|text| Rules::from_toml(&text))
                .ok()
                .map(|new_rules| replay(&rules, &new_rules, &workspace.tickets));
            return Ok(Outcome::NeedsAgreement {
                plan: Box::new(plan),
                findings,
                replay,
            });
        }

        let new_rules_text = insert_intent(&rules_text, &rules, &plan)?;
        let new_rules = Rules::from_toml(&new_rules_text)?;
        let report = replay(&rules, &new_rules, &workspace.tickets);
        let eval = evaluate(request, &plan, &report, model, &mut labels)?;
        let mismatches = eval.mismatches(&report, &plan.intent);
        if !mismatches.is_empty() && revisions < MAX_REVISIONS {
            plan = checked(model.revise(&request.text, &rules, &plan, &mismatches)?)?;
            revisions += 1;
            continue;
        }

        let findings: Vec<Finding> = conflict_findings(&plan, &report)
            .into_iter()
            .chain(eval_finding(&plan, &eval))
            .collect();
        if !findings.is_empty() {
            return Ok(Outcome::NeedsAgreement {
                plan: Box::new(plan),
                findings,
                replay: Some(report),
            });
        }

        let branch = format!("change/{}", request.id);
        let eval_json =
            serde_json::to_string_pretty(&eval.cases).expect("eval cases serialize") + "\n";
        let message = format!(
            "Добавить интент {}\n\n{}\n",
            plan.intent.name, plan.understanding
        );
        let (commit, patch) = commit_branch(
            &workspace.rules_repo,
            &branch,
            &[("rules.toml", &new_rules_text), (&eval.file, &eval_json)],
            &message,
        )?;
        let summary = summary(
            &plan,
            &rules,
            &report,
            workspace.regulations.len(),
            &eval,
            revisions,
        );
        return Ok(Outcome::Ready(Box::new(ReadyChange {
            plan,
            branch,
            commit,
            patch,
            summary,
            replay: report,
            eval,
            revisions,
        })));
    }
}

/// Model output becomes file paths and rule names: accept only snake_case.
fn checked(plan: ChangePlan) -> Result<ChangePlan, String> {
    let name = &plan.intent.name;
    let valid = (1..=63).contains(&name.len())
        && name.starts_with(|c: char| c.is_ascii_lowercase())
        && name
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_');
    if valid {
        Ok(plan)
    } else {
        Err(format!(
            "модель предложила недопустимое имя интента {name:?}"
        ))
    }
}

/// Adds the new intent as a block right before its source intent, so it can
/// only take tickets from the source and the intents after it, and the diff
/// shows nothing but the addition.
fn insert_intent(text: &str, rules: &Rules, plan: &ChangePlan) -> Result<String, String> {
    if rules.intent(&plan.intent.name).is_some() {
        return Err(format!("intent {:?} already exists", plan.intent.name));
    }
    let position = rules
        .intents
        .iter()
        .position(|i| i.name == plan.source_intent)
        .ok_or_else(|| format!("source intent {:?} does not exist", plan.source_intent))?;
    let block_start = text
        .match_indices("[[intent]]")
        .filter(|(at, _)| *at == 0 || text[..*at].ends_with('\n'))
        .nth(position)
        .map(|(at, _)| at)
        .ok_or("rules.toml layout does not match its intents")?;
    let block = toml::to_string(&plan.intent).map_err(|e| format!("intent: {e}"))?;
    Ok(format!(
        "{}[[intent]]\n{block}\n{}",
        &text[..block_start],
        &text[block_start..]
    ))
}

/// Labels are asked once per ticket and reused across revisions.
fn evaluate(
    request: &ChangeRequest,
    plan: &ChangePlan,
    report: &ReplayReport,
    model: &dyn Model,
    labels: &mut HashMap<String, bool>,
) -> Result<EvalReport, String> {
    let touched = |name: &Option<String>| {
        name.as_deref()
            .is_some_and(|n| n == plan.source_intent || n == plan.intent.name)
    };
    let candidates: Vec<_> = report
        .rows
        .iter()
        .filter(|row| touched(&row.before) || touched(&row.after))
        .collect();
    let unlabelled: Vec<Ticket> = candidates
        .iter()
        .filter(|row| !labels.contains_key(&row.ticket.id))
        .map(|row| row.ticket.clone())
        .collect();
    if !unlabelled.is_empty() {
        // Batches keep each prompt well below the OS argument size limit.
        let mut in_scope: HashSet<String> = HashSet::new();
        for batch in unlabelled.chunks(100) {
            in_scope.extend(model.label(&request.text, batch)?);
        }
        for ticket in unlabelled {
            labels.insert(ticket.id.clone(), in_scope.contains(&ticket.id));
        }
    }
    let cases: Vec<EvalCase> = candidates
        .iter()
        .map(|row| EvalCase {
            ticket: row.ticket.id.clone(),
            text: row.ticket.text.clone(),
            in_scope: labels[&row.ticket.id],
        })
        .collect();
    let agrees: Vec<bool> = candidates
        .iter()
        .zip(&cases)
        .map(|(row, case)| {
            (row.after.as_deref() == Some(plan.intent.name.as_str())) == case.in_scope
        })
        .collect();
    let passed = agrees.iter().filter(|ok| **ok).count();
    Ok(EvalReport {
        file: format!("evals/{}.json", plan.intent.name),
        cases,
        agrees,
        passed,
    })
}

/// Owner of eval failures: the pipeline itself got the change wrong.
const FACTORY_TEAM: &str = "Команда фабрики";

/// Tickets the new intent takes from any intent other than its source.
fn conflict_findings(plan: &ChangePlan, report: &ReplayReport) -> Vec<Finding> {
    let name = &plan.intent.name;
    report
        .taken
        .iter()
        .filter(|taken| taken.intent != plan.source_intent)
        .map(|taken| Finding {
            kind: FindingKind::Conflict,
            owner: taken.owner.clone(),
            reason: format!("Новый интент {name} забирает тикеты интента {}: {}", taken.intent, taken.tickets.join(", ")),
            proposal: format!(
                "Сузить условия интента {name}, чтобы он не забирал эти тикеты, или согласовать передачу с владельцем интента {}",
                taken.intent
            ),
        })
        .collect()
}

fn eval_finding(plan: &ChangePlan, eval: &EvalReport) -> Option<Finding> {
    let failed: Vec<&str> = eval.failed().collect();
    (!failed.is_empty()).then(|| Finding {
        kind: FindingKind::Eval,
        owner: FACTORY_TEAM.into(),
        reason: format!(
            "Правила расходятся с независимой разметкой на {} из {} тикетов: {}",
            failed.len(),
            eval.cases.len(),
            failed.join(", ")
        ),
        proposal: format!(
            "Уточнить запрос или условия интента {} и запустить заново",
            plan.intent.name
        ),
    })
}

fn git(dir: &Path, args: &[&str]) -> Result<String, String> {
    let out = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(args)
        .output()
        .map_err(|e| format!("git: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "git {}: {}",
            args.join(" "),
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    Ok(String::from_utf8_lossy(&out.stdout).into_owned())
}

/// Commits the files on a new branch in a temporary worktree, leaving the
/// repository's own checkout untouched. Returns the commit and its patch.
fn commit_branch(
    repo: &Path,
    branch: &str,
    files: &[(&str, &str)],
    message: &str,
) -> Result<(String, String), String> {
    // Unique per call: concurrent runs in one process must not share a worktree.
    static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let call = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let worktree = std::env::temp_dir().join(format!(
        "change-factory-{}-{call}-{}",
        std::process::id(),
        branch.replace('/', "-")
    ));
    let worktree_arg = worktree.to_string_lossy().into_owned();
    git(
        repo,
        &["worktree", "add", "-q", "-b", branch, &worktree_arg, "HEAD"],
    )?;
    let result = (|| {
        for (path, content) in files {
            let target = worktree.join(path);
            if let Some(parent) = target.parent() {
                std::fs::create_dir_all(parent).map_err(|e| format!("{path}: {e}"))?;
            }
            std::fs::write(&target, content).map_err(|e| format!("{path}: {e}"))?;
            git(&worktree, &["add", path])?;
        }
        git(&worktree, &["commit", "-q", "-m", message])?;
        let commit = git(&worktree, &["rev-parse", "HEAD"])?.trim().to_owned();
        let patch = git(&worktree, &["format-patch", "-1", "--stdout", "HEAD"])?;
        Ok((commit, patch))
    })();
    let _ = git(repo, &["worktree", "remove", "--force", &worktree_arg]);
    if result.is_err() {
        let _ = git(repo, &["branch", "-D", branch]);
    }
    result
}

/// The summary for the reviewers. Every line is filled from an artifact.
fn summary(
    plan: &ChangePlan,
    rules: &Rules,
    report: &ReplayReport,
    regulations: usize,
    eval: &EvalReport,
    revisions: usize,
) -> String {
    let source_action = rules
        .intent(&plan.source_intent)
        .map(|i| i.action.as_str())
        .unwrap_or("");
    format!(
        "Все проверили.\n\
         Будем обрабатывать по-новому: {understanding}. Таких обращений в неделю: {per_week} (по истории тикетов).\n\
         Было: интент {source}, обработка {source_action}.\n\
         Стало: интент {name}, обработка {action}.\n\
         Создан интент {name} и правила обработки (механизм: {mechanism}).\n{revised}\
         Противоречий в логике нет: изменение забирает тикеты только у интента {source}.\n\
         Противоречий в регламентах нет: проверено регламентов: {regulations}.\n\
         Eval готов: пройдено {passed} из {total}, {file}.\n",
        understanding = plan.understanding,
        per_week = russian_number(report.per_week),
        source = plan.source_intent,
        name = plan.intent.name,
        action = plan.intent.action,
        mechanism = plan.mechanism,
        revised = match revisions {
            0 => String::new(),
            1 => "Правила уточнены по eval: 1 раз.\n".to_owned(),
            n => format!("Правила уточнены по eval: {n} раза.\n"),
        },
        passed = eval.passed,
        total = eval.cases.len(),
        file = eval.file,
    )
}

/// 20 -> "20", 0.5 -> "0,5" (one decimal, Russian comma).
fn russian_number(value: f64) -> String {
    let rounded = (value * 10.0).round() / 10.0;
    if rounded.fract() == 0.0 {
        format!("{rounded:.0}")
    } else {
        format!("{rounded:.1}").replace('.', ",")
    }
}

fn regulation_findings(
    plan: &ChangePlan,
    workspace: &Workspace,
    model: &dyn Model,
) -> Result<Vec<Finding>, String> {
    let issues = model.review_regulations(plan, &workspace.regulations)?;
    issues
        .into_iter()
        .map(|issue| {
            let regulation = workspace
                .regulations
                .iter()
                .find(|r| r.id == issue.regulation)
                .ok_or_else(|| {
                    format!("model cited an unknown regulation {:?}", issue.regulation)
                })?;
            Ok(Finding {
                kind: FindingKind::Regulation,
                owner: regulation.owner.clone(),
                reason: format!("{}: {}", regulation.title, issue.contradiction),
                proposal: issue.proposal,
            })
        })
        .collect()
}

/// The factory team's button: merges a change branch into the rules
/// repository's checked-out branch. Returns the merge commit.
pub fn merge_change(repo: &Path, branch: &str) -> Result<String, String> {
    let message = format!("Принять изменение {branch}");
    if let Err(error) = git(
        repo,
        &["merge", "--no-ff", "--no-edit", "-m", &message, branch],
    ) {
        let _ = git(repo, &["merge", "--abort"]);
        return Err(format!("не удалось слить {branch}: {error}"));
    }
    Ok(git(repo, &["rev-parse", "HEAD"])?.trim().to_owned())
}
