//! The demo workspace: a support-ticket router's rules repository, four weeks
//! of synthetic tickets and three regulations with owners. All names are
//! fictional.

use std::path::Path;
use std::process::Command;

use change_factory::{Regulation, Ticket, Workspace};

const RULES: &str = r#"# Маршрутизация обращений поддержки облака.
# Интенты проверяются по порядку, срабатывает первый подходящий.

[[intent]]
name = "incidents"
owner = "Петров С., дежурный SRE"
any = ["недоступ", "ошибк", "не работает"]
action = "queue:sre"

[[intent]]
name = "quota"
owner = "Смирнова Е., команда квот"
any = ["квот", "лимит"]
action = "queue:quota-manual"

[[intent]]
name = "billing"
owner = "Кузнецов Д., биллинг"
any = ["счёт", "счет", "оплат", "списан"]
action = "queue:billing"

[[intent]]
name = "access"
owner = "Орлова М., IAM"
any = ["доступ", "пароль", "роль"]
action = "queue:iam"
"#;

const REGULATIONS: &[(&str, &str, &str, &str)] = &[
    (
        "capacity",
        "Выделение GPU-мощностей",
        "Иванова А., capacity planning",
        "Квоты больше 8 GPU на проект согласует capacity planning. Квоты до 8 GPU включительно \
         могут выделяться автоматически.",
    ),
    (
        "incidents-sla",
        "Обработка инцидентов",
        "Петров С., дежурный SRE",
        "Обращения о недоступности и ошибках сервисов обрабатывает дежурный SRE в течение 15 минут. \
         Маршрутизацию инцидентов нельзя менять без согласования с дежурным SRE.",
    ),
    (
        "personal-data",
        "Персональные данные в обращениях",
        "Соколова Н., информационная безопасность",
        "Тексты обращений не передаются во внешние системы. Автоматическая обработка допускается \
         только внутри контура поддержки.",
    ),
];

const PROJECTS: &[&str] = &["ml-platform", "search", "vision", "analytics", "recsys"];

/// (templates, quantities, tickets per week)
const MIX: &[(&[&str], &[u32], usize)] = &[
    (
        &[
            "Прошу увеличить квоту GPU до {n} шт. для проекта {p}",
            "Нужна квота на {n} GPU A100 в проекте {p}",
            "Увеличьте лимит GPU до {n}, в проекте {p} начинаем обучение модели",
        ],
        &[1, 2, 4, 6, 8],
        6,
    ),
    (
        &[
            "Прошу увеличить квоту GPU до {n} шт. для проекта {p}",
            "Нужна квота на {n} GPU H100 в проекте {p}",
        ],
        &[16, 24, 32, 64],
        2,
    ),
    (
        &[
            "Прошу увеличить квоту vCPU до {n} в проекте {p}",
            "Нужна квота {n} ТБ в S3 для проекта {p}",
            "Увеличьте лимит публичных IP до {n}",
        ],
        &[16, 32, 64, 100, 200],
        8,
    ),
    (
        &[
            "GPU-нода в проекте {p} недоступна с утра",
            "Ошибка 500 при создании ВМ в проекте {p}",
            "Не работает балансировщик в проекте {p}",
        ],
        &[1],
        3,
    ),
    (
        &[
            "Счёт за {n} GPU A100 выставлен дважды",
            "Вопрос по оплате за октябрь, проект {p}",
            "Списание за S3 больше ожидаемого",
        ],
        &[2, 4, 8],
        4,
    ),
    (
        &[
            "Нужен доступ к проекту {p} для нового сотрудника",
            "Сбросить пароль сервисного аккаунта в проекте {p}",
            "Выдать роль editor в проекте {p}",
        ],
        &[1],
        3,
    ),
];

/// Four weeks of tickets, 2026-10-27 to 2026-11-23, deterministic.
pub fn tickets() -> Vec<Ticket> {
    let mut seed: u64 = 20261126;
    let mut next = move |n: usize| {
        seed = seed
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        (seed >> 33) as usize % n
    };
    let mut tickets = Vec::new();
    for week in 0..4 {
        for (templates, quantities, per_week) in MIX {
            for _ in 0..*per_week {
                let day = 27 + week * 7 + next(7);
                let date = if day <= 31 {
                    format!("2026-10-{day:02}")
                } else {
                    format!("2026-11-{:02}", day - 31)
                };
                let text = templates[next(templates.len())]
                    .replace("{n}", &quantities[next(quantities.len())].to_string())
                    .replace("{p}", PROJECTS[next(PROJECTS.len())]);
                let subject: String = text
                    .split([',', '.'])
                    .next()
                    .unwrap_or(&text)
                    .chars()
                    .take(60)
                    .collect();
                tickets.push(Ticket {
                    id: String::new(),
                    date,
                    subject,
                    text,
                });
            }
        }
    }
    tickets.sort_by(|a, b| a.date.cmp(&b.date));
    for (i, ticket) in tickets.iter_mut().enumerate() {
        ticket.id = format!("SUP-{}", 4101 + i);
    }
    tickets
}

fn git(dir: &Path, args: &[&str]) -> Result<(), String> {
    let status = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(args)
        .status()
        .map_err(|e| format!("git: {e}"))?;
    status
        .success()
        .then_some(())
        .ok_or_else(|| format!("git {} failed", args.join(" ")))
}

/// Creates the demo workspace unless it already exists.
pub fn seed(root: &Path) -> Result<(), String> {
    let repo = root.join("rules-repo");
    if repo.join(".git").exists() {
        return Ok(());
    }
    let io = |e: std::io::Error| format!("demo workspace: {e}");
    std::fs::create_dir_all(&repo).map_err(io)?;
    std::fs::write(repo.join("rules.toml"), RULES).map_err(io)?;
    git(&repo, &["init", "-q", "-b", "main"])?;
    git(&repo, &["config", "user.name", "stasgrid"])?;
    git(
        &repo,
        &[
            "config",
            "user.email",
            "89876027+stasgrid@users.noreply.github.com",
        ],
    )?;
    git(&repo, &["add", "rules.toml"])?;
    git(
        &repo,
        &["commit", "-q", "-m", "Маршрутизация обращений поддержки"],
    )?;

    let lines: Vec<String> = tickets()
        .iter()
        .map(|t| serde_json::to_string(t).expect("ticket"))
        .collect();
    std::fs::write(root.join("tickets.jsonl"), lines.join("\n") + "\n").map_err(io)?;
    let regulations = root.join("regulations");
    std::fs::create_dir_all(&regulations).map_err(io)?;
    for (id, title, owner, text) in REGULATIONS {
        std::fs::write(
            regulations.join(format!("{id}.md")),
            format!("# {title}\nВладелец: {owner}\n\n{text}\n"),
        )
        .map_err(io)?;
    }
    Ok(())
}

/// Reads a workspace: `rules-repo/`, `tickets.jsonl`, `regulations/*.md`
/// (first line `# Title`, then `Владелец: ...`, then the text).
pub fn load(root: &Path) -> Result<Workspace, String> {
    let tickets_text = std::fs::read_to_string(root.join("tickets.jsonl"))
        .map_err(|e| format!("tickets.jsonl: {e}"))?;
    let tickets = tickets_text
        .lines()
        .filter(|line| !line.trim().is_empty())
        .map(|line| serde_json::from_str(line).map_err(|e| format!("tickets.jsonl: {e}")))
        .collect::<Result<Vec<Ticket>, String>>()?;
    let mut regulations = Vec::new();
    let entries =
        std::fs::read_dir(root.join("regulations")).map_err(|e| format!("regulations: {e}"))?;
    let mut paths: Vec<_> = entries.filter_map(|e| e.ok().map(|e| e.path())).collect();
    paths.sort();
    for path in paths
        .into_iter()
        .filter(|p| p.extension().is_some_and(|e| e == "md"))
    {
        let text =
            std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let mut lines = text.lines();
        let title = lines
            .next()
            .and_then(|l| l.strip_prefix("# "))
            .unwrap_or_default()
            .trim()
            .to_owned();
        let owner = lines
            .next()
            .and_then(|l| l.strip_prefix("Владелец:"))
            .unwrap_or_default()
            .trim()
            .to_owned();
        if title.is_empty() || owner.is_empty() {
            return Err(format!(
                "{}: needs '# Title' and 'Владелец:' lines",
                path.display()
            ));
        }
        let id = path
            .file_stem()
            .unwrap_or_default()
            .to_string_lossy()
            .into_owned();
        regulations.push(Regulation {
            id,
            title,
            owner,
            text: lines.collect::<Vec<_>>().join("\n").trim().to_owned(),
        });
    }
    Ok(Workspace {
        rules_repo: root.join("rules-repo"),
        tickets,
        regulations,
    })
}

/// Team handling each routing intent in the demo.
fn team_of(intent: Option<&str>) -> &'static str {
    match intent {
        Some("incidents") => "SRE",
        Some("quota") => "Квоты",
        Some("billing") => "Биллинг",
        Some("access") => "IAM",
        _ => "L1",
    }
}

/// The lifecycle of the demo tickets as an event log: created by L1, routed
/// by the rules, sometimes reassigned (quota tickets to Capacity, a team the
/// regulation does not have), quota limits checked, resolved, sometimes
/// reopened. Deterministic.
pub fn ticket_lifecycle() -> process_mining::EventLog {
    use process_mining::{Case, Event, EventLog, parse_time};
    let rules = change_factory::Rules::from_toml(RULES).expect("demo rules");
    let mut seed: u64 = 4101;
    let mut next = move |n: u64| {
        seed = seed
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        (seed >> 33) % n
    };
    const MINUTE: i64 = 60_000;
    let mut cases = Vec::new();
    for (i, ticket) in tickets().iter().enumerate() {
        let mut time = parse_time(&format!("{}T09:00:00Z", ticket.date)).expect("demo date")
            + i as i64 % 40 * 7 * MINUTE;
        let mut events = Vec::new();
        let push = |events: &mut Vec<Event>, activity: &str, team: &str, time: i64| {
            events.push(Event {
                activity: activity.into(),
                timestamp: time,
                resource: Some(team.into()),
                attributes: Default::default(),
            });
        };
        push(&mut events, "Создан", "L1", time);
        let intent = rules.route(ticket).map(|intent| intent.name.as_str());
        let mut team = team_of(intent);
        time += (5 + next(25) as i64) * MINUTE;
        push(&mut events, "Направлен", team, time);
        // Capacity planning takes GPU quotas above 8 (regulation "capacity"),
        // but routing sends them to Квоты first; a few others are misrouted.
        let gpu_count = ticket
            .text
            .contains("GPU")
            .then(|| {
                ticket
                    .text
                    .split(|c: char| !c.is_ascii_digit())
                    .find(|s| !s.is_empty())?
                    .parse::<u32>()
                    .ok()
            })
            .flatten();
        let reassign_to = if intent == Some("quota") && gpu_count.is_some_and(|n| n > 8) {
            Some("Capacity")
        } else if team != "Квоты" && next(100) < 5 {
            Some("Квоты")
        } else {
            None
        };
        if let Some(target) = reassign_to {
            team = target;
            time += (20 + next(70) as i64) * MINUTE;
            push(&mut events, "Переназначен", team, time);
        }
        if intent == Some("quota") {
            time += (10 + next(50) as i64) * MINUTE;
            push(&mut events, "Проверка лимитов", team, time);
        }
        time += (30 + next(210) as i64) * MINUTE;
        push(&mut events, "Решён", team, time);
        if next(100) < 8 {
            time += 24 * 60 * MINUTE;
            push(&mut events, "Переоткрыт", "L1", time);
            time += (120 + next(240) as i64) * MINUTE;
            push(&mut events, "Решён", team, time);
        }
        cases.push(Case {
            id: ticket.id.clone(),
            events,
        });
    }
    EventLog { cases }
}

/// The demo regulation for handling tickets, as a modeler would export it.
pub const REGULATION_BPMN: &str = r#"<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions_reg" targetNamespace="http://bpmn.io/schema/bpmn">
  <bpmn:collaboration id="Collaboration_reg">
    <bpmn:participant id="Participant_reg" name="Регламент обработки обращений" processRef="Process_reg" />
  </bpmn:collaboration>
  <bpmn:process id="Process_reg" isExecutable="false">
    <bpmn:laneSet id="LaneSet_reg">
      <bpmn:lane id="Lane_L1" name="L1">
        <bpmn:flowNodeRef>Start</bpmn:flowNodeRef>
        <bpmn:flowNodeRef>Created</bpmn:flowNodeRef>
        <bpmn:flowNodeRef>Routed</bpmn:flowNodeRef>
        <bpmn:flowNodeRef>IsQuota</bpmn:flowNodeRef>
      </bpmn:lane>
      <bpmn:lane id="Lane_Quota" name="Квоты">
        <bpmn:flowNodeRef>CheckLimits</bpmn:flowNodeRef>
      </bpmn:lane>
      <bpmn:lane id="Lane_Billing" name="Биллинг" />
      <bpmn:lane id="Lane_SRE" name="SRE" />
      <bpmn:lane id="Lane_IAM" name="IAM" />
    </bpmn:laneSet>
    <bpmn:startEvent id="Start" name="Обращение получено" />
    <bpmn:task id="Created" name="Создан" />
    <bpmn:task id="Routed" name="Направлен" />
    <bpmn:exclusiveGateway id="IsQuota" name="Запрос на квоту?" />
    <bpmn:task id="CheckLimits" name="Проверка лимитов" />
    <bpmn:exclusiveGateway id="Merge" />
    <bpmn:task id="Resolved" name="Решён" />
    <bpmn:endEvent id="End" name="Обращение закрыто" />
    <bpmn:sequenceFlow id="f1" sourceRef="Start" targetRef="Created" />
    <bpmn:sequenceFlow id="f2" sourceRef="Created" targetRef="Routed" />
    <bpmn:sequenceFlow id="f3" sourceRef="Routed" targetRef="IsQuota" />
    <bpmn:sequenceFlow id="f4" name="да" sourceRef="IsQuota" targetRef="CheckLimits" />
    <bpmn:sequenceFlow id="f5" name="нет" sourceRef="IsQuota" targetRef="Merge" />
    <bpmn:sequenceFlow id="f6" sourceRef="CheckLimits" targetRef="Merge" />
    <bpmn:sequenceFlow id="f7" sourceRef="Merge" targetRef="Resolved" />
    <bpmn:sequenceFlow id="f8" sourceRef="Resolved" targetRef="End" />
  </bpmn:process>
</bpmn:definitions>
"#;
