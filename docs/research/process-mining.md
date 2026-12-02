# Process mining на Rust: что переиспользовать, что писать самим, чем проверять

**Дата исследования:** 2026-11-26.

**Цель:** крейт `rust/crates/process-mining`. Стек: Rust 1.100, edition 2024, serde/tokio/axum.

**Предметная область:** event log жизненного цикла тикетов облачного support desk:
- case = ticket;
- activity: created, routed to team X, reassigned, escalated, reopened, resolved;
- resource = team или agent.

**Методика.** Использовались только первичные источники:
- исходники крейтов на зафиксированных тегах;
- API crates.io;
- оригинальные статьи;
- схемы и спецификации XES и OCEL.

Каждое утверждение снабжено ссылкой. Если первоисточник получить не удалось, утверждение помечено «не подтверждено».

Часть оракулов воспроизведена:
- ручным пересчётом;
- прогоном `process_mining` 0.7.1 на Rust 1.100. Это scratch-крейт в `/tmp`; в репозиторий он не добавлялся.

**Сокращения ссылок:**
- `R4PM` = `https://github.com/aarkue/rust4pm/blob/v0.7.1/process_mining`. Тег `v0.7.1` = коммит `450650ae612c0f1dd217db45b99249350c86d4b4` от 2026-11-19.
- `EBI` = `https://github.com/BPM-Research-Group/Ebi/blob/v0.3.33`. Тег `v0.3.33` = коммит `8d10ab4ae0b5e0360f843e53d48bf74737c62615` от 2026-11-24.
- `[IMd]` — статья, по которой сверены IM/IMd. Leemans S.J.J., Fahland D., van der Aalst W.M.P. *Scalable process discovery and conformance checking.* Software & Systems Modeling 17(2):599–631, 2018.
  - DOI: https://doi.org/10.1007/s10270-016-0545-x
  - Читалась авторская версия: https://eprints.qut.edu.au/107450/1/__qut.edu.au_Documents_StaffHome_staffgroupB%24_bozzetto_Documents_2017002933.pdf (лицензия CC BY 2.5).
  - Номера страниц ниже — страницы этого PDF; первая страница — обложка QUT.
- `[PREC]` — Adriansyah A., Munoz-Gama J., Carmona J., van Dongen B.F., van der Aalst W.M.P. *Measuring precision of modeled behavior.* Information Systems and e-Business Management 13(1):37–67, 2015.
  - DOI: https://doi.org/10.1007/s10257-014-0234-7
  - Авторская версия: https://pure.tue.nl/ws/portalfiles/portal/4016135/585118318420852.pdf
  - Страницы указаны по журнальной нумерации, которая напечатана в PDF.
- `[XES2]` — Günther C.W., Verbeek H.M.W. *XES Standard Definition 2.0*, 2014: https://www.xes-standard.org/_media/xes:xesstandarddefinition-2.0.pdf
- `[XSD16]` — http://www.xes-standard.org/downloads/xes-ieee-1849-2016.xsd
- `[XSD20]` — http://www.xes-standard.org/downloads/xes-ieee-1849-2016-April-15-2020.xsd
- `[OCEL2]` — Berti A. et al. *OCEL 2.0 Specification*, v2.0, 2023-10-16: arXiv:2403.01975v1, https://arxiv.org/pdf/2403.01975

**Не удалось получить**, поэтому всё, что опирается только на эти источники, помечено «не подтверждено»:
- IEEE 1849-2016/2023 (paywall).
- Leemans et al. 2013, IM и IMf (LNCS 7927 / LNBIP 171, closed access).
- Книга Leemans *Robust Process Mining with Guarantees* (LNBIP 440, 2022).
- Rozinat & van der Aalst 2008 (token replay).
- Adriansyah et al. EDOC 2011 (alignments).
- Munoz-Gama & Carmona BPM 2010.
- Книга van der Aalst *Process Mining: Data Science in Action*, 2nd ed., 2016.

---

## 0. TL;DR — рекомендация

1. **`process_mining` 0.7.1 (rust4pm) брать зависимостью** — с `default-features = false`, с пином `=0.7.1` и только через наш adapter-модуль.
   - Это лёгкий pure-Rust крейт: 63 пакета в дереве, без polars/duckdb (§1.6).
   - Он уже содержит не только import и структуры, но и IM/IMf/IMd/IMfd, optimal alignments, escaping-edges precision и process tree → Petri net (§1.3–1.5).
   - IM появился только в 0.7.0, неделю назад (2026-11-18). Поэтому его результаты надо проверять нашими оракулами (§4), а не доверять им слепо.
2. **Самим писать:**
   - CSV import с column mapping (в rust4pm нет CSV для case-centric `EventLog`);
   - собственную колоночную или interned модель лога для фильтров и аналитики;
   - фильтры;
   - DFG с performance (в rust4pm DFG только частотный);
   - token-based replay с поддержкой silent transitions (TBR в rust4pm отказывается работать на сетях с τ, а значит на любой сети от IM);
   - performance analysis;
   - organizational mining;
   - layout для веба (или опционально `graphlay`).
3. **`ebi` 0.3.x как библиотеку не брать.** Причины (§2):
   - при свежем resolve 0.3.33 не компилируется;
   - лицензия противоречива;
   - около 300 пакетов в дереве;
   - тянет `process_mining` 0.6.2 рядом с нашим 0.7.1;
   - релизы выходят почти каждый день.

   Его CLI годится как внешний «второй оракул» в dev-окружении.

---

## 1. `process_mining` (rust4pm) 0.7.1

### 1.1 Метаданные, лицензия, сопровождение

**Лицензия и MSRV**

| Факт | Значение | Источник |
|---|---|---|
| Лицензия | `MIT OR Apache-2.0`; в репозитории есть оба файла: `LICENSE-MIT` и `LICENSE-APACHE` | `R4PM/Cargo.toml` L5; корень репо `v0.7.1` |
| Edition | 2021. Совместим с нашим crate на edition 2024: editions на границе крейтов не конфликтуют | `R4PM/Cargo.toml` L4 |
| MSRV | 1.89. Фича `extraction-dbcon-postgres` требует 1.94, фича `dataframes` — 1.95 | `R4PM/Cargo.toml` L12–13; `CHANGELOG.md` раздел 0.7.0 «Dependencies» |
| Сборка на Rust 1.100 | Проверена: scratch-крейт с `default-features=false, features=["token-based-replay"]` собрался и отработал (§4) | локальный прогон 2026-11-26 |

**Релизы и активность** (источник — crates.io API `https://crates.io/api/v1/crates/process_mining`, теги git и `git log`):
- последняя версия на crates.io — 0.7.1 от 2026-11-19;
- всего скачиваний около 79.8k;
- релизы 2026 года: 0.4.0 (01-20), 0.4.2/0.4.4 (02-05), 0.5.0/0.5.1 (02-17), 0.5.2 (02-20), 0.5.3/0.5.4 (03-22), 0.5.5 (04-22), 0.5.6 (06-17), 0.6.0 (07-06), 0.6.1 (08-20), 0.6.2 (08-21), 0.7.0 (11-18), 0.7.1 (11-19);
- за последние 12 месяцев 143 коммита: `aarkue`/`Aaron` — 129, `cRennert` — 12, ещё двое — по одному;
- последний коммит в `main` — 2026-11-20 («Update graphlay to 0.4.0»).
- Вывод: проект живой, но фактически с одним основным мейнтейнером.

**Стабильность API.** 0.7.0 — крупный breaking release:
- единый `Importable`/`Exportable`;
- `PetriNet` на dense `PlaceID`/`TransitionID` вместо UUID;
- `AcceptingPetriNet` как вход conformance;
- alignments ограничены по памяти, а не по числу состояний.

Источник: `R4PM/../CHANGELOG.md`, раздел «0.7.0 → Breaking changes».

Отсюда два правила: пин `=0.7.1` и изоляция за собственным API.

### 1.2 Импорт и экспорт, структуры данных

**Case-centric `EventLog`** (`R4PM/src/core/event_data/case_centric/event_log_struct.rs`):
- `EventLog { attributes, traces, extensions, classifiers, global_trace_attrs, global_event_attrs }` — L458–471;
- `Trace { attributes, events }` — L428–434;
- `Event { attributes }` — L405–409;
- `Attributes = Vec<Attribute>` — L302, то есть линейный поиск по ключу;
- `AttributeValue` = String | Date(`DateTime<FixedOffset>`) | Int(i64) | Float(f64) | Boolean | ID(Uuid) | List | Container | None — L43–67;
- `EventLogClassifier` с методом `get_class_identity` — L585–617.
- Вывод: это row-oriented модель «как в XES». Она удобна для import/export, но не для быстрой аналитики на миллионах событий. Отсюда рекомендация держать свою внутреннюю модель (§5).

**XES import**
- Форматы `xes`, `xes.gz` и `json` (serde-дамп `EventLog`); других форматов для `EventLog` нет, в частности **CSV**. Источник: `R4PM/src/core/event_data/case_centric/io.rs` L93–117, L119–142.
- Есть **streaming**: `stream_xes(reader, format, options)` отдаёт итератор `Trace`, а log-level данные (extensions, classifiers, globals) лежат в `XESOuterLogData`. Источник: `R4PM/src/core/event_data/case_centric/xes/stream_xes.rs` L31–52 и L1032–1046.
- В комментарии к коду есть ссылка на state machine из [XES2]: глобальные данные должны идти до первого `<trace>`.
- gzip читается через `MultiGzDecoder`, multi-member поддерживается. Источник: тот же файл, L1024–1030, и `CHANGELOG` 0.7.0 «Fixed».
- `XESImportOptions` (`R4PM/src/core/event_data/case_centric/xes/import_xes.rs` L40–70):
  - allowlist ключей атрибутов для log, trace и event;
  - `date_format`;
  - `sort_events_with_timestamp_key` — опциональная сортировка событий трейса по timestamp.
- **Лимиты размера нет.** Единственная найденная константа — `MAX_ATTRIBUTE_DEPTH = 128` для вложенности атрибутов (`stream_xes.rs` L79).
- Полный import (`EventLog::import_from_path`) держит весь лог в памяти. Streaming позволяет строить свою структуру без промежуточного `EventLog`.
- Есть ещё `EventLogActivityProjection` — словарь activity → `usize` плюс `traces: Vec<(Vec<usize>, u64)>`, то есть **variants с частотами**, отсортированные по убыванию. Он строится и из `EventLog`, и прямо из XES-стрима. Источник: `R4PM/src/core/event_data/case_centric/utils/activity_projection.rs` L33–52.
- `export_xes` есть: `R4PM/src/core/event_data/case_centric/xes/export_xes.rs` L58.

**OCEL 2.0** (`R4PM/src/core/event_data/object_centric/io.rs`):
- Форматы JSON (`json`, `jsonocel`), XML и OCEL-CSV — в базовой сборке, L257–306.
- SQLite — за фичей `ocel-sqlite`. Она тянет `rusqlite` с `bundled`, то есть компиляцию C (`R4PM/Cargo.toml` L31, L78).
- DuckDB — за фичами `ocel-duckdb` и `ocel-duckdb-bundled` (L20, L79–80).
- OCEL bundle (.ocel.zip, CSV/Parquet) — за фичами `ocel-bundle` и `ocel-bundle-parquet`.
- JSON и XML импортируются стримингом в любой `AppendableOCEL` (`CHANGELOG` 0.6.0).
- Flattening по типу объекта — `flatten_ocel_on(ocel, object_type)`: «For each object of the specified type, a trace is created containing all events related to that object, ordered by their timestamp». Источник: `R4PM/src/core/event_data/object_centric/utils/flatten.rs` L15–20.

**Petri nets**
- `PetriNet` и `AcceptingPetriNet { net, initial_marking, final_marking }`: `R4PM/src/core/process_models/case_centric/petri_net/net.rs` L146, L519–527.
- PNML:
  - `import_pnml` и `export_pnml`: `.../petri_net/pnml/read.rs`, `.../pnml/write.rs` L88;
  - начиная с 0.7.0 импорт возвращает сеть вместе с markings;
  - PNML с несколькими сетями или со special arcs считается ошибкой (`CHANGELOG` 0.7.0).

**Process trees**
- `ProcessTree` / `Node` / `OperatorType` — Sequence, ExclusiveChoice, Concurrency, Loop, Interleaving, InclusiveChoice.
- `to_petri_net()` возвращает `AcceptingPetriNet` (workflow net, initial = source place, final = sink place): `R4PM/src/core/process_models/case_centric/process_tree/process_tree_struct.rs` L375–383.

### 1.3 Discovery

**DFG**
- `discover_dfg`, `discover_dfg_with_classifier`: `R4PM/src/discovery/case_centric/dfg.rs` L13, L42.
- Структура `DirectlyFollowsGraph` (`R4PM/src/core/process_models/case_centric/dfg/dfg_struct.rs` L18–28):
  - `activities: HashMap<Activity,u32>`;
  - `directly_follows_relations: HashMap<(Cow<str>,Cow<str>),u32>`;
  - `start_activities` и `end_activities` с counts.
- **Performance-аннотаций (времён на рёбрах) нет**, только частоты типа `u32`.

**Alpha+++**
- `discover_alphappp_net`: `R4PM/src/discovery/case_centric/alphappp/full.rs` L58.
- Модули `auto_parameters`, `candidate_building`, `candidate_pruning`, `log_repair`: `.../alphappp/mod.rs` L1–11.

**Inductive Miner — есть**, добавлен в 0.7.0 (`CHANGELOG` 0.7.0 «Added → Discovery»). Модуль `R4PM/src/discovery/case_centric/inductive_miner/`.
- Варианты: IM, IMf, IMa (interleaved и inclusive-choice cuts), IMd, IMfd (`mod.rs` L252–270).
- Пресеты (`mod.rs` L59–217):
  - `InductiveMinerOptions::default()` — IM с «улучшениями»;
  - `imf(f)`;
  - `im_thesis()` / `imf_thesis(f)` — «as published»;
  - `ima()`;
  - `prom(f)`;
  - `pm4py(f)` — в документации перечислены конкретные отличия от PM4Py.
- Ссылка на первоисточник в коде: «following §6.1 and §6.2.2 of Sander J. J. Leemans, *Robust Process Mining with Guarantees*, LNBIP 440, Springer, 2022» (`mod.rs` L1–3). IMd следует §6.6 той же книги (`dfg_miner/mod.rs` L1–6).
- Порядок поиска cut (`cut_finder/mod.rs` L38–45): xor → sequence → (interleaved) → concurrency → loop.
- IMf сначала ищет cut на нефильтрованном графе и только потом на фильтрованном (`cut_finder/mod.rs` L86–93).
- Фильтр IMf (`dfg.rs` L369–405):
  - ребро `a→b` остаётся, если `w ≥ f · max(исходящие веса a, end-count a)`;
  - start-активности фильтруются относительно максимального start count.
  - Отличие от формулы [IMd] App. 1: в максимум добавлен end-count. На это стоит обратить внимание при сверке.
- Base cases (`base_cases.rs` L1–30):
  - пустой лог → τ;
  - одна активность → leaf. В IMf при повторениях лист сохраняется, если `|p − 0.5| ≤ f`, где `p = |L|/(‖L‖+|L|)` (ссылка на §6.2.2.3 книги — «не подтверждено»: книга недоступна).
- Fall-throughs по порядку (`fallthrough/mod.rs` L41–98):
  1. empty traces → `×(τ, IM(L'))`; в IMf они отбрасываются, если доля пустых трейсов `< f`;
  2. activity once per trace;
  3. activity concurrent;
  4. strict tau loop;
  5. tau loop;
  6. two activities concurrent;
  7. flower `↺(×(a1..an), τ)`.
- Log splits:
  - xor: трейс уходит в ту часть, где у него больше всего событий, остальные события выбрасываются (`splits/exclusive_choice.rs` L6–11);
  - sequence: минимизируется число выброшенных событий (`splits/sequence.rs` L6–15);
  - loop: каждая максимальная серия событий одной части становится трейсом (`splits/redo_loop.rs` L9–17);
  - concurrency: проекция (`splits/concurrency.rs` L6–10).
- API:
  - `discover_inductive_tree_from_log(&log, &classifier, options)` → `ProcessTree`;
  - `discover_inductive_net` → `AcceptingPetriNet`;
  - `discover_inductive_tree_from_dfg`.

  Источник: `mod.rs` L364–411.
- Тестов в модуле около 265 (`grep '#[test]'`).

### 1.4 Conformance

**Token-based replay** (`R4PM/src/conformance/case_centric/token_based_replay.rs`):
- Нужна фича `token-based-replay`, она тянет `nalgebra` (`Cargo.toml` L23, L130).
- Считает `produced`, `consumed`, `missing`, `remaining` (L54–63) и fitness:
  `0.5·(1 − m/c) + 0.5·(1 − r/p)`, где пустые знаменатели дают 1 (L75–85).
- Начальная маркировка считается produced, финальная — consumed (L126–127).
- **Ограничения:**
  - Ошибка `DuplicateLabelOrSilentTransitionError`, если в сети есть silent или дублирующиеся labels (L98–100). Значит, **на сетях от IM (в них есть τ) TBR rust4pm неприменим**.
  - Событие, активности которого нет в сети, просто пропускается и не учитывается (L135–137).

**Alignments** (`R4PM/src/conformance/case_centric/alignments/`):
- Optimal alignments через **Dijkstra** на synchronous product. Начиная с 0.7.0 поиск двунаправленный (`search_bidirectional`). A* с marking-equation heuristic нет.
  - Источники: `petri_net.rs` L1–2, L783; `R4PM/src/utils/dijkstra_search.rs` L1, L383–391; `CHANGELOG` 0.7.0.
- `CostFunction::standard()`: log move = 1, model move = 1, sync = 0, silent = 0 (`cost.rs` L10–30).
- Ограничения: `max_memory_mib` (по умолчанию 6 GiB) и `max_states` (`mod.rs` L94–128). Место хранит не больше 255 токенов: `TokenCount = u8` (`petri_net.rs` L53, `mod.rs` L1–4).
- API (`mod.rs` L175, L313, L332–349):
  - `align_variants`;
  - `align_trace`;
  - `compute_fitness` → `{ log_fitness, average_fitness, perfectly_fitting_frac, total_costs }`.
- Fitness (`mod.rs` L349–405):
  - trace fitness = `1 − cost / (|σ|·c_log + cost(empty-trace alignment))`;
  - log fitness = `1 − Σcost / (Σ|σ|·c_log + N·cost_empty)`.

**Precision: escaping edges** (`R4PM/src/conformance/case_centric/precision/mod.rs`):
- Формула: `precision = Σ w(s)·|ex(s)| / Σ w(s)·|av(s)|` (L1–12).
- Ссылки в коде: Munoz-Gama & Carmona BPM 2010 и [PREC] (L17–21).
- Опции (L49–106):
  - `LogPaths::Aligned` (по умолчанию) или `ReplayUntilDeviation`;
  - `SilentTransitions::{Skip, AsActivities}`;
  - `TraceEnds::{Ignore, Weigh, AsActivity}`;
  - `count_escaping_edges_at_start`;
  - `exclude_dead_ends`.
- Пресеты `prom()` и `pm4py()` (L117–138).
- Регрессионные значения против ProM и pm4py на RTFM и Sepsis есть в `precision/tests.rs` L595–664.

### 1.5 Визуализация

- Фича `visualization` включена по умолчанию и тянет `graphlay` (`Cargo.toml` L61, L74, L134).
- Модуль рисует SVG для Petri net, process tree, DFG, OC-DFG, OCPN и OC-DECLARE (`R4PM/src/visualization/mod.rs` L1–22).
- Пайплайн: `layout_request` → `layout` → `scene_from_layout` → `svg`. Есть reroute после drag и аннотации, например длительности вместо счётчиков на рёбрах.
- `graphlay` — «Deterministic layered (Sugiyama-style) graph layout, tidy trees and an SVG renderer, in pure Rust»:
  - `MIT OR Apache-2.0`, MSRV 1.88;
  - rust4pm 0.7.1 использует 0.3.1, последняя версия 0.4.0 от 2026-11-20;
  - источник: crates.io API `https://crates.io/api/v1/crates/graphlay`.

### 1.6 Вес зависимостей

Замер: `cargo tree -e normal --prefix none | sort -u` на пустом крейте edition 2024, Rust 1.100, 2026-11-26.

| Конфигурация | Уникальных пакетов (включая сам тестовый крейт) |
|---|---|
| `process_mining = "=0.7.1"` (default = `["visualization"]`) | 66 |
| `default-features = false` | 63. Уходят `graphlay`, `libm`, `serde_path_to_error` |

- **Default не тянет ни polars, ни duckdb, ни rusqlite.** Всё это optional: `Cargo.toml` L20, L26, L31 и features L74–134.
- Обязательные зависимости:
  - `chrono`, `flate2`, `itertools`, `ordered-float`, `petgraph`, `quick-xml` 0.42, `rayon`;
  - `serde`, `serde_json`, `serde_with`, `schemars` 1.x, `uuid`;
  - `csv`, `hashbrown`, `rustc-hash`, `log`;
  - proc-macro `macros_process_mining`.

  Источник: `Cargo.toml` L16–63.
- Нативного C-кода в базовой конфигурации нет.
- `token-based-replay` добавляет `nalgebra`.
- `ocel-sqlite` добавляет `rusqlite` bundled, то есть C-компилятор.
- `dataframes` требует polars 0.55 и Rust 1.95.

### 1.7 Чего в rust4pm нет (case-centric)

**Нет совсем** — по `grep` по `src/` на `v0.7.1`:
- CSV import для `EventLog`. CSV есть только как OCEL-CSV и через `extraction-dbcon`/blueprints;
- фильтров лога как API;
- DFG performance;
- case-centric performance analysis: cycle time, waiting time, bottlenecks. Есть только `analysis::durations::summarize` — статистика по массиву длительностей (`R4PM/src/analysis/durations.rs` L1–74) — и object-centric `oc_performance`;
- organizational mining: handover и working together. Совпадений по `handover|working together|social network` в `src/` нет;
- TBR с τ.

**Есть:**
- dotted chart (`analysis/case_centric/dotted_chart.rs`);
- histogram timestamps.

### 1.8 Ответ на вопрос «разумно ли зависеть»

**Да.** Аргументы:
- лицензия permissive;
- зависимости лёгкие, pure Rust;
- нужные import и модели уже есть (XES с streaming, OCEL JSON/XML, PNML, process tree ↔ Petri net);
- готовы и тяжёлые алгоритмы: IM-семейство, alignments, precision. Их можно использовать сразу и держать как reference для наших реализаций.

**Риски и как их снять:**

| Риск | Мера |
|---|---|
| Частые breaking-релизы, bus factor ≈ 1 | Пин `=0.7.1`, adapter-слой (`pm_adapter.rs`), и вся логика приложения работает на наших типах |
| IM вышел неделю назад | Golden-тесты из §4 |
| TBR не работает с τ | Свой TBR |
| Модель лога row-oriented | Своя колоночная модель для аналитики. Конвертацию в `EventLogActivityProjection` делаем только для вызова discovery/conformance |

---

## 2. `ebi` 0.3.x (Sander Leemans, BPM Research Group)

**Методика.** Исследовал субагент по исходникам тега `v0.3.33` и tarball'у с crates.io.

Ключевой факт — несовместимость при свежем resolve, найденная локальной сборкой. Его и лицензию я перепроверил в клоне:
- `EBI/Cargo.toml` L5: `license = "MIT OR Apache-2.0"`;
- `EBI/README.md` L181–183: «Ebi has a dual MIT and GPL license.»;
- `EBI/LICENSE`: только текст MIT.

### Лицензия и форма

| Вопрос | Ответ | Источник |
|---|---|---|
| Лицензия | Противоречива: в метаданных `MIT OR Apache-2.0`, в README «dual MIT and GPL», файл лицензии только MIT, текста Apache-2.0 нет. Нужно уточнение у авторов | `EBI/Cargo.toml` L5; `EBI/README.md` L181–183; `EBI/LICENSE` L1–3 |
| Edition / MSRV | 2024; `rust-version` не задан | `EBI/Cargo.toml` L4; crates.io `rust_version: null` |
| Библиотека? | И lib, и CLI. `crate-type = ["cdylib","lib"]`, почти всё `pub`; `main.rs` — обёртка над `EBI_COMMANDS`. README показывает вызов EMSC из Rust и советует `ebi = "*"` | `EBI/Cargo.toml` L15–17; `EBI/src/lib.rs` L22–372; `EBI/src/main.rs` L13–19; `EBI/README.md` L92–125 |
| Заявления о стабильности API | Не найдены | grep по README, lib.rs, manual — «не подтверждено», что политики нет где-то ещё |

### Алгоритмы

| Область | Что есть | Источник |
|---|---|---|
| Alignments | Optimal A* (`pathfinding::astar`) на любой `EbiTraitSemantics`: LPN/SLPN, автоматы, process tree, BPMN, POWL. Для ряда моделей эвристика = 0, то есть фактически Dijkstra. Отдельно есть aligner для process trees | `EBI/src/techniques/align.rs` L15–77; `align_astar.rs` L33–60, L296, L590–640 |
| Fitness по alignments | есть | `fitness.rs` L7–11 |
| Precision | escaping edges | `escaping_edges_precision.rs` L16–23 |
| Stochastic conformance | uEMSC, EMSC, entropic relevance, Jensen–Shannon, Hellinger, chi², Markovian abstraction, gain precision/recall, partially-ordered EMSC | `ebi_command_conformance.rs` L37–748 |
| Discovery | Stochastic: Alergia, alignments-based weights, occurrence, uniform, random, DFG. Non-stochastic: собственные IM и IMf (`inductive_miner.rs`, 1453 строки), simplified Split Miner, flower, prefix tree | `ebi_command_discover.rs` L34–488; `ebi_command_discover_non_stochastic.rs` L29–259 |
| Token-based replay | нет (grep «replay» по `techniques/`) | — |
| Форматы | xes(.gz), csv, ocel, pnml, lpn/slpn, ptree/sptree, ptml, bpmn, dfa/sdfa, dfg, lang/slang, powl, ali/sali и др.; экспорт svg/png/pdf | `EBI/src/lib.rs` L48–109 |

### Зависимости, сборка, стабильность

**Зависимости:**
- 300 уникальных пакетов (`cargo tree`).
- Дубликаты: `rand` в версиях 0.8, 0.9 и 0.10; `resvg` и `tiny-skia` в двух версиях.
- Самые тяжёлые: `clap`, `svg2pdf`, `resvg`, `layout-rs`, `malachite` (pure-Rust bignum), `ndarray`, `sprs`.
- Нужен C-компилятор (`cc` → `psm` через `graphviz-rust`).
- Источник: `EBI/Cargo.toml` L75–128; crates.io `/dependencies`.

**Зависимость от rust4pm:**
- `process_mining = { version = "0.6.2", features = ["graphviz-export"] }` (`EBI/Cargo.toml` L87).
- Плюс через `ebi_objects`.
- Рядом с нашим 0.7.1 получатся две копии.

**Сборка (проверено субагентом локально 2026-11-26):**
- tarball 0.3.33 требует `ebi_objects ^0.3.202`;
- при свежем resolve приезжает 0.3.204, а там breaking change в process-tree API;
- результат — 39 ошибок компиляции;
- `cargo update -p ebi_objects --precise 0.3.202` чинит сборку.

**Стабильность:**
- 33 версии с 2025-06-18;
- 17 релизов за 2026-11-11 … 11-24;
- у `ebi_objects` 213 версий;
- версия проставляется из тега в CI (`EBI/.github/workflows/release_crates_io.yml` L17–27);
- 185 коммитов за последний месяц.

**Вывод:** как library-зависимость `ebi` непригоден для продукта. Как внешний CLI-оракул в CI или dev — допустим, например для перекрёстной проверки alignments и uEMSC.

---

## 3. Алгоритмы: точные определения для реализации и тестов

### 3.1 Process tree: семантика

Источник — [IMd] Appendix 1, «Process trees», p. 24. Там же сказано, что определение «taken from [30]».

| Конструкция | Язык |
|---|---|
| τ | `L(τ) = {ε}` |
| a | `L(a) = {⟨a⟩}` |
| ×(M1..Mn) | `L(M1) ∪ … ∪ L(Mn)` |
| →(M1..Mn) | `L(M1)·…·L(Mn)` |
| ∧(M1..Mn) | shuffle product `L(M1) ⧢ … ⧢ L(Mn)` |
| ↺(M1..Mn) | `L(M1)·(L(×(M2..Mn))·L(M1))*` |

У loop первый ребёнок — body, остальные — redo ([IMd] §3.1, p. 7 PDF). Process trees «inherently sound» ([IMd] §3.1, p. 7).

### 3.2 IM framework, cuts, IMd, IMfD

**Framework** ([IMd] Appendix 1, p. 24):
- `IM framework(L)`:
  1. если найден base case — вернуть его;
  2. иначе если найден cut `(⊕, Σ1..Σn)` — выполнить `split` и рекурсию;
  3. иначе — `fallThrough(L)`.
- IMd framework делает то же самое на directly-follows graph `G`, а не на логе.

**Cut detection** ([IMd] Appendix 1, Definitions 1–4, p. 25; визуально сверено с отрендеренной страницей). Обозначения: `a ↦ b` — ребро DFG, `a ↦⁺ b` — транзитивное замыкание; `Start`, `End` — множества start и end активностей.

- **Def 1, exclusive choice cut** `(×, Σ1..Σn)`: ∀i≠j, aᵢ∈Σᵢ, aⱼ∈Σⱼ: aᵢ ↛ aⱼ.
- **Def 2, sequence cut** (упорядоченный): ∀1≤i<j≤n, aᵢ∈Σᵢ, aⱼ∈Σⱼ: (1) aⱼ ↛⁺ aᵢ; (2) aᵢ ↦⁺ aⱼ.
- **Def 3, concurrent cut**: (1) ∀i: Σᵢ∩Start ≠ ∅ ∧ Σᵢ∩End ≠ ∅; (2) ∀i≠j: aᵢ ↦ aⱼ ∧ aⱼ ↦ aᵢ.
- **Def 4, loop cut** (частично упорядоченный):
  1. Start ∪ End ⊆ Σ1;
  2. ∀i≠1, aᵢ∈Σᵢ, a₁∈Σ1: a₁ ↦ aᵢ ⇒ a₁ ∈ End;
  3. ∀i≠1, aᵢ∈Σᵢ, a₁∈Σ1: aᵢ ↦ a₁ ⇒ a₁ ∈ Start;
  4. ∀1<i,j≤n, i≠j: aᵢ ↛ aⱼ;
  5. ∀i≠1, aᵢ∈Σᵢ, a₁∈Start: (∃a₁'∈Σ1: aᵢ ↦ a₁') ⇔ aᵢ ↦ a₁;
  6. ∀i≠1, aᵢ∈Σᵢ, a₁∈End: (∃a₁'∈Σ1: a₁' ↦ aᵢ) ⇔ a₁ ↦ aᵢ.

**Алгоритмы поиска cut** ([IMd] §3.2, p. 8):
- ×: связные компоненты DFG (без учёта направления).
- →: каждая активность — синглтон; слить SCC; слить попарно недостижимые множества; отсортировать по достижимости.
- ∧: компоненты связности **отрицания** графа. Ребро в отрицании есть, если хотя бы одного из двух направлений нет в DFG. После этого проверяется условие Start/End из Def 3. Это условие указано в Def 3; в процедуре §3.2 оно явно не названо.
- ↺: компоненты связности DFG без Start ∪ End. Start и End по определению принадлежат body. Затем по достижимости каждая компонента относится к body или к redo.

**Расщепление DFG в IMd** ([IMd] §4.1, p. 9):
- Для → и ↺: каждое ребро, входящее в кластер, считается start-активностью кластера, выходящее — end-активностью.
- Для × и ∧ start и end не меняются.

**Base cases и fall-through в IMd** ([IMd] §4.1, p. 9–10):
- Base case — граф с одной активностью → leaf.
- Если cut нет — flower `↺(τ, a1, …, an)`.

**IMfD** ([IMd] §4.2, p. 11, и Appendix 1, p. 25):

```
filter(G, l) = { a↦b ∈ G | w(a↦b) ≥ max_c w(a↦c) · l },  0 ≤ l ≤ 1
findCut_IMfD(G) = findCut_IMd(G)              если успешно
                  findCut_IMd(filter(G, l))   иначе
```

«Start and end activities are filtered similarly» ([IMd] §4.2, p. 11; формулы для них в статье не даны — «не подтверждено» в точной форме).

**Rediscoverability IM/IMd** ([IMd] Appendix 1, «Class of models that can be rediscovered», p. 25):
- нет duplicate activities;
- у ↺ `Start(S1) ∩ End(S1) = ∅`;
- нет τ.

**IM и IMf на логе**: base cases, fall-throughs, filtering splits, правило empty traces.
- Оригиналы (Leemans et al. 2013, DOI 10.1007/978-3-642-38697-8_17 и 10.1007/978-3-319-06257-0_6) и книга 2022 недоступны — «не подтверждено» по первоисточнику.
- Наиболее детальная доступная спецификация — реализация rust4pm со ссылками на параграфы книги (§1.3 выше). Её и предлагается брать за reference.
- Пресет `imf_thesis` в rust4pm заявлен как «IMf as published (§6.2.2)» (`mod.rs` L163–172).

### 3.3 Process tree → Petri net (workflow net)

Справочная реализация — `R4PM/src/core/process_models/case_centric/process_tree/process_tree_struct.rs`. Первоисточник конструкции (Leemans 2013/2022) — «не подтверждено». Каждый узел получает пару мест (in, out):

| Узел | Конструкция | Строки |
|---|---|---|
| leaf a / τ | Одна transition (labelled или silent) из in в out | L776–800 |
| → | Цепочка: out ребёнка i = in ребёнка i+1, промежуточные места новые | L465–481 |
| × | Все дети используют общие in и out | L485–487 |
| ∧ | silent τ_split из in и τ_join в out; у каждого ребёнка свои in и out, связанные с τ_split и τ_join | L491–517 |
| ↺ | τ_start: in → ls; τ_end: le → out; body идёт ls → le, каждый redo — le → ls | L522–558 |

Итоговая сеть: initial = [source], final = [sink] (L375–383). Результат — sound workflow net, поскольку process trees sound ([IMd] §3.1).

### 3.4 Token-based replay

**Формула** (в коде проверена, первоисточник — нет):
- Rozinat A., van der Aalst W.M.P. *Conformance checking of processes based on monitoring real behavior.* Information Systems 33(1):64–95, 2008, DOI 10.1016/j.is.2007.07.001 — текст недоступен; номер раздела и определения «не подтверждено».
- Формула, реализованная в rust4pm (`token_based_replay.rs` L75–85, L123–156):

```
fitness = ½·(1 − m/c) + ½·(1 − r/p)
```

**Как считаются m, c, r, p:**
- p += |M₀| в начале трейса;
- при каждом событии: c += |•t|; не хватающие токены добавляются и считаются в m; p += |t•|;
- в конце: c += |M_f|; не хватающие финальные токены идут в m; остаток идёт в r.
- Счётчики суммируются по логу с весом частоты варианта.

**Что нужно решить самим** (у rust4pm этого нет):
1. **Silent transitions** — как выбирать, какие τ стрелять, чтобы включить видимую transition. Нужен поиск кратчайшей последовательности τ; эвристика Rozinat — «не подтверждено».
2. **Duplicate labels.**
3. **Event вне алфавита модели.** rust4pm его игнорирует; варианты — считать как missing или как отдельную метрику.

Для моделей из IM основной метрикой fitness стоит делать alignments, а TBR — быстрой метрикой с диагностикой по местам: где missing и где remaining.

### 3.5 Optimal alignments

**Определения** ([PREC] §3, p. 40–43):
- Move — пара (x, y) ∈ (A_L ∪ {≫}) × (A_M ∪ {≫}):
  - log move: (x, ≫);
  - model move: (≫, y);
  - synchronous move: x = y;
  - остальные пары нелегальны.
- Alignment трейса σ с моделью M — последовательность легальных moves, у которой проекция первой компоненты = σ, а проекция второй = complete activity sequence модели.
- Стандартная стоимость: δ = 0 для синхронного хода, 1 для остальных. Сноска: «can be user-defined».
- Optimal alignment — alignment минимальной стоимости. Их может быть несколько.

**Построение** (synchronous product и стоимость τ):
- Первоисточник — Adriansyah, van Dongen, van der Aalst, EDOC 2011, DOI 10.1109/EDOC.2011.12 — недоступен, «не подтверждено».
- Принятая практика в rust4pm: τ-moves стоят 0, model и log moves стоят 1 (`cost.rs` L23–30).
- Synchronous product:
  - сеть трейса (цепочка мест, по transition на событие);
  - сеть модели;
  - sync-transitions для пар с одинаковой меткой.

  Поиск кратчайшего пути от `M₀ ⊎ [trace_start]` до `M_f ⊎ [trace_end]`.
- Heuristic для A* (marking equation, van Dongen BPM 2018, DOI 10.1007/978-3-319-98648-7_12) — «не подтверждено»; в rust4pm используется Dijkstra без эвристики.

**Fitness по alignments** (реализация rust4pm, `alignments/mod.rs` L349–405; соответствие формуле EDOC 2011 — «не подтверждено»):

```
fitness(σ)   = 1 − cost(γ_opt(σ)) / (|σ|·c_log + cost(γ_opt(ε)))
log_fitness  = 1 − Σ_σ f(σ)·cost(σ) / (Σ_σ f(σ)·|σ|·c_log + N·cost(γ_opt(ε)))
```

Здесь γ_opt(ε) — кратчайший путь модели (alignment пустого трейса).

### 3.6 ETConformance / escaping-edges precision

**Источник:** [PREC] §4, p. 44–48. Оригинальная версия на replay — Munoz-Gama & Carmona, BPM 2010, LNCS 6336:211–226, DOI 10.1007/978-3-642-15618-2_16 — недоступна, «не подтверждено».

**Автомат префиксов:**
- строится из проекций alignments на ходы модели λ_M(γ);
- состояния = все префиксы, включая ε;
- вес ω(s) = Σ ω(γ) по γ, для которых s — префикс λ_M(γ).
- Вес alignment:
  - режим Λ¹ (одно optimal alignment на трейс): ω(γ) = частота трейса;
  - режим Λ* (все optimal alignments): ω(γ) = частота / |Λ*(σ)|.

**Сравнение с моделью:**
- `ex(s)` — активности, реально следующие за s в автомате;
- `av(s)` — активности, разрешённые моделью после s;
- `ex(s) ⊆ av(s)`;
- escaping edges = `av(s) \ ex(s)`.

**Формула:**

```
ap = Σ_{s∈Q} ω(s)·|ex(s)|  /  Σ_{s∈Q} ω(s)·|av(s)|
```

([PREC] §4, p. 48.)

**Invisible и duplicate tasks:** считать «tasks», а не activities ([PREC] p. 48). Модель должна иметь достижимую финальную маркировку.

**Конвенции, влияющие на число** (проверено на оракуле §4.4):
- учитывать ли состояние ε (start);
- учитывать ли окончание трейса;
- τ: Skip или AsActivities;
- какое из нескольких optimal alignments выбрано в Λ¹.

В rust4pm это вынесено в опции (`precision/mod.rs` L49–106, L412–436). Нам нужен режим «как в [PREC]», чтобы воспроизвести опубликованные 0.79 и 0.83.

### 3.7 Performance и organizational mining

Первоисточник для social network / handover of work — van der Aalst, Reijers, Song. *Discovering Social Networks from Event Logs.* CSCW 14(6):549–593, 2005, DOI 10.1007/s10606-005-9005-9. Текст недоступен: точные метрики (handover с учётом causality или без, глубина, «working together» по совместному участию в case) — «не подтверждено».

Для MVP предлагаются **наши собственные** определения. Их нужно задокументировать в коде как design decision:
- **handover(r₁→r₂)** = число пар последовательных событий в case с resource r₁, а затем r₂ (r₁ ≠ r₂), нормированное на число всех таких пар.
- **working together(r₁, r₂)** = число cases, где встречаются оба ресурса.
- **cycle time case** = t(last) − t(first).
- **DFG performance для ребра a→b** = распределение `t(b) − t(a)` по всем вхождениям ребра. Статистики mean, median, p90 — переиспользовать `analysis::durations::summarize` из rust4pm (`durations.rs` L8–74) или написать свою.
- **waiting и service time** — только если в логе есть `lifecycle:transition` start/complete (§6.1); иначе есть только «время между событиями».

Для тикетов «reassigned» и «escalated» — это **activities**. Значение lifecycle `reassign` в XES (§6.1) нельзя путать с бизнес-событием переназначения.

---

## 4. Тестовые оракулы

Метки в столбцах «источник» и «статус» ниже:
- **[P]** — значение напечатано в первоисточнике;
- **[H]** — пересчитано вручную по определениям из §3;
- **[R]** — воспроизведено прогоном `process_mining` 0.7.1 на Rust 1.100, 2026-11-26.

### 4.1 L1 из van der Aalst: discovery

| | |
|---|---|
| Лог | `L1 = [⟨a,b,c,d⟩³, ⟨a,c,b,d⟩², ⟨a,e,d⟩]` |
| Ожидаемое дерево (IM, IMf, IMd) | `→(a, ×(∧(b,c), e), d)` |
| Как получено | [H]: DFG содержит a↦b, a↦c, a↦e, b↦c, c↦b, b↦d, c↦d, e↦d. Sequence cut ({a},{b,c,e},{d}) по Def 2 → xor ({b,c},{e}) по Def 1 → ∧(b,c) по Def 3. [R]: `InductiveMinerOptions::default()` и `im_thesis()` дают `→(a, ×(∧(b, c), e), d)` |
| Статус | Наличие L1 в книге *Process Mining: Data Science in Action* (2nd ed., 2016, DOI 10.1007/978-3-662-49851-4) и номер раздела/рисунка с этим деревом — «не подтверждено» (книга недоступна) |

### 4.2 Running example IMd

Источник [IMd] §4.1, p. 8–10: лог `L`, DFG D1 на Fig. 6, расщепления на Fig. 7–8.

**Лог** (9 трейсов, каждый по одному разу):

```
abcfghi, abcghfi, abchfgi, acbfghi, acbghfi, acbhfgi, adfghi, adedghfi, adededhfgi
```

**Промежуточные шаги [P]:**
- первый cut `(→, {a}, {b,c,d,e}, {f,g,h}, {i})`;
- в D3 cut `(×, {b,c}, {d,e})`;
- в D6 — ∧;
- в D7 — loop: d — body, e — redo;
- в D4 ({f,g,h}) cut нет, поэтому fall-through flower.

**Итог [P]:** `→(a, ×(∧(b,c), ↺(d,e)), ↺(τ,f,g,h), i)`.

**Что выдаёт rust4pm 0.7.1 [R]:**
- IMd (`InductiveMinerDfgOptions::default()`): `→(a, ×(∧(b, c), ↺(d, e)), ↺(×(f, g, h), tau), i)`.
  - Отличие только в flower: `(f|g|h)⁺` против опубликованного `(f|g|h)*`.
  - Для теста «как в статье» flower должен быть `↺(τ, f, g, h)`.
- IM на логе (default и `im_thesis`): `→(a, ×(∧(b, c), ↺(d, e)), ∧(f, g, h), i)`. Срабатывает log-based fall-through activity-once-per-trace, которого у IMd нет.

**Отсюда два golden-теста:**
1. IMd(L) = опубликованное дерево.
2. IM(L) отличается от IMd(L) только на {f,g,h}. Значение для IM — регрессионное, по rust4pm; не [P].

**Сценарий фильтра IMfD** ([IMd] §4.2, p. 11): в D3 добавляется одно ребро c↦d.
- [P]: после этого perfect cut × не находится, а с фильтрацией модель должна его игнорировать.
- [H] по формуле фильтра: max исходящих c в D3 — это c↦b = 3. Ребро веса 1 удаляется при `l > 1/3` (например, l = 0.5) и остаётся при l = 0.2.
- Это пороговый тест: нужно проверять и строгость сравнения `≥`.

### 4.3 Регрессионные оракулы из тестов rust4pm

Не первоисточник, но полезны как оракулы. Источник: `R4PM/src/discovery/case_centric/inductive_miner/mod.rs`, `test_base_cases_and_operators` (L778–797), `test_fall_throughs` (L800–819), `test_imf_ignores_infrequent_behavior` (L842–870), `test_comparison_presets` (L966–990).

- **Базовые случаи и операторы:**
  - `[] → tau`;
  - `[⟨⟩,⟨⟩] → tau`;
  - `[⟨a⟩,⟨a⟩] → a`;
  - `[⟨a,b,c⟩] → →(a,b,c)`;
  - `[⟨a⟩,⟨b⟩] → ×(a,b)`;
  - `[⟨a,b⟩,⟨b,a⟩] → ∧(a,b)`;
  - `[⟨a,c⟩,⟨a,c,b,a,c⟩] → ↺(→(a,c), b)`;
  - `[⟨a,a⟩] → ↺(a,tau)`;
  - `[⟨a⟩,⟨⟩] → ×(tau,a)`;
  - `[⟨a,b,d⟩,⟨a,c,d⟩] → →(a,×(b,c),d)`.
- **«L81»** `[⟨a,b,c,d⟩,⟨d,a,b⟩,⟨a,d,c⟩,⟨b,c,d⟩]`:
  - IM → `∧(d, →(×(tau,a), ×(tau,b), ×(tau,c)))`;
  - без fall-throughs → `↺(×(a,b,c,d), tau)`.
  - Тест называет L81 «the running example». Принадлежность книге Leemans — «не подтверждено».
- **IMf:**
  - 100×⟨a,b,c⟩ + 1×⟨c,a,b⟩: `im_thesis` → `∧(c, →(a,b))`, `imf(0.2)` → `→(a,b,c)`;
  - 1000×⟨a⟩ + 1×⟨⟩: IM → `×(tau,a)`, `imf(0.2)` → `a`.

### 4.4 Alignments, precision, TBR на модели [PREC] Fig. 2

**Модель** ([PREC] Fig. 2, p. 42; структура снята с отрендеренного рисунка). Маркировки: M₀ = [p0], M_f = [p5].

| Transition | Вход | Выход |
|---|---|---|
| a | p0 | p1, p2 |
| b | p1 | p3 |
| c | p2 | p4 |
| d | p3, p4 | p5 |
| e | p3, p4 | p5 |
| i | p3 | p1 |
| f | p1, p2 | p6 |
| g | p6 | p7 |
| h | p7 | p5 |

**Alignments:**
- σ = ⟨a,b,d,e⟩:
  - [P] optimal cost = **2**; optimal alignments — ровно γ1…γ5 (пять штук);
  - [P] γ6 (через f,g,h) не оптимален, его cost [H] = 6;
  - [R] `align_trace` → cost 2.
- σ = ⟨a⟩:
  - [P] пять optimal alignments γ7…γ11 с проекциями ⟨a,f,g,h⟩, ⟨a,c,b,e⟩, ⟨a,c,b,d⟩, ⟨a,b,c,d⟩, ⟨a,b,c,e⟩ ([PREC] Table 1, p. 46);
  - [H]/[R] cost = 3.

**Precision.** Лог [PREC] Table 1: `[⟨a⟩, ⟨a,b,c,d⟩, ⟨a,c,b,e⟩, ⟨a,f,g,h⟩, ⟨a,b,i,b,c,d⟩]`, частоты по 1.
- **Λ¹, где для ⟨a⟩ выбрано γ7 = ⟨a,f,g,h⟩: ap = 0.79** [P] (p. 48).
  - [H]: 34/43 = 0.7907.
  - Конвенция пересчёта: учитываются все префиксы, включая ε; конечные состояния с av = ∅ вклада не дают.
- **Λ*: ap = 0.83** [P] (p. 48).
  - [H]: 37.2/45 = 0.8267.
  - Веса альтернатив для ⟨a⟩ — по 0.2.
- [R] `escaping_edges_precision`: **0.8** для default, `prom()` и `TraceEnds::Ignore`.
  - С опубликованным числом не совпадает. Причины: другое выбранное optimal alignment для ⟨a⟩ и/или другие конвенции (§3.6).
  - [H] для контроля: если для ⟨a⟩ выбрать ⟨a,c,b,e⟩, получается 34/45 = 0.756; если ⟨a,b,c,d⟩ — 35/46 = 0.761.
  - **Вывод:** Λ¹-precision зависит от выбора alignment. Golden-тест нужно ставить на Λ* (детерминировано) или фиксировать tie-breaking.

**Alignment fitness на том же логе [R]/[H]:**
- log_fitness = 1 − 3/(19 + 5·4) = **0.9231**;
- trace fitness для ⟨a⟩ = 1 − 3/(1+4) = 0.4;
- average = **0.88**;
- perfectly fitting = 0.8.

**Token-based replay [H]/[R]** (модель без τ и дубликатов, поэтому TBR rust4pm применим):
- ⟨a,b,d,e⟩: **p=6, c=7, m=3, r=2 → fitness = 0.6190**.
- Лог Table 1: **p=29, c=28, m=1, r=2 → 0.9477**. Покомпонентно (p, c, m, r):
  - ⟨a⟩: 3, 2, 1, 2;
  - каждый из трёх трейсов длины 4: 6, 6, 0, 0;
  - ⟨a,b,i,b,c,d⟩: 8, 8, 0, 0.

### 4.5 Что ещё можно использовать как оракулы

- Регрессионные значения rust4pm против ProM и pm4py для precision:
  - RTFM, prom-preset: 0.7780 при ProM 0.7784;
  - Sepsis: 0.5476 при ProM 0.575.

  Источник: `R4PM/src/conformance/case_centric/precision/tests.rs` L616–664. Наборы данных (RTFM DOI 10.4121/uuid:270fd440-…, Sepsis DOI 10.4121/uuid:915d2bfb-…) перечислены в `R4PM/test_data/README.md`.
- IM-тесты rust4pm на `RepairExample.xes` и Sepsis проверяют свойства, а не конкретные деревья (`mod.rs` L1040–1076). Это property-тесты, которые стоит повторить у себя:
  - fitness по alignments = 1.0 для IM на RepairExample и AN1;
  - `tree.is_valid()` для IMf при f ∈ {0, 0.2}.
- Property-тесты, которые следуют из определений:
  - IM (без фильтра) → alignment fitness = 1 на исходном логе. Это гарантия IM: «makes it easy to guarantee fitness», [IMd] §3.1, p. 8;
  - сеть из process tree всегда sound;
  - IMd(DFG(L)) = IMd(L).

---

## 5. Предлагаемое разбиение «reuse / build»

| Возможность | Решение | Опора |
|---|---|---|
| XES import (+ .gz, streaming) | **reuse** `stream_xes` → строим свою внутреннюю модель | §1.2 |
| OCEL 2.0 JSON/XML import, flatten | **reuse** `OCEL::import_*` + `flatten_ocel_on`. SQLite — только если нужно: фича `ocel-sqlite`, C build | §1.2, §6.2 |
| CSV + column mapping | **build** на крейте `csv`: mapping case / activity / timestamp / resource, формат даты, timezone | §1.7 |
| Внутренняя модель лога | **build**: interned activities и resources (`u32`), колонки timestamps; конверсия в `EventLogActivityProjection` | §1.2 |
| Filtering (time range, variants, attributes, endpoints, rework) | **build** | §1.7 |
| DFG frequency + performance | **build**; frequency-часть можно сверять с `discover_dfg` | §1.3 |
| Variants | **reuse или build**: `EventLogActivityProjection.traces` уже даёт variants и частоты | §1.2 |
| Discovery IMf/IMd → process tree → Petri net | **reuse** rust4pm (`imf(f)`, `InductiveMinerDfgOptions::imfd(f)`, `to_petri_net`), закрыть golden-тестами §4.1–4.3 | §1.3, §3.2–3.3 |
| Token-based replay | **build** с поддержкой τ; для сетей без τ сверять с rust4pm | §1.4, §3.4, §4.4 |
| Alignments, fitness | **reuse** `align_variants` / `compute_fitness` в `spawn_blocking` / rayon, с лимитом памяти | §1.4, §4.4 |
| Precision | **reuse** `escaping_edges_precision` + наш режим, воспроизводящий [PREC] 0.83 (Λ*) | §1.4, §3.6 |
| Performance, bottlenecks | **build** | §3.7 |
| Organizational mining | **build** по нашим определениям | §3.7 |
| Визуализация | Варианты: graphlay SVG из rust4pm (фича `visualization`) или свой layout в браузере. Решение UI-команды | §1.5 |

---

## 6. Стандарты: что нужно importer'у

Исследовал субагент по первичным документам; ключевые цитаты в §6.1–6.2.

### 6.1 XES (IEEE 1849)

**Версии:**
- IEEE 1849-2016 опубликован 2016-11-11, DOI 10.1109/IEEESTD.2016.7740858 (https://www.xes-standard.org/ieee2016).
- IEEE 1849-2023 опубликован 2023-08-09 и заменяет 2016, DOI 10.1109/IEEESTD.2023.10267858 (https://www.xes-standard.org/). Названное отличие — добавлены extensions Micro, Software Event, Software Communication, Software Telemetry, Artifact Lifecycle.
- [OCEL2] §3 p. 4 называет другую дату («8 September 2023»).
- XSD 2023 (`https://www.xes-standard.org/downloads/xes-ieee.xsd`) отдал HTTP 403, поэтому изменения схемы 2023 — «не подтверждено».

**Структура** ([XSD20] LogType/TraceType/EventType; [XES2] §2.1, §3):
- `<log xes.version="…" xes.features="…">`:
  - `xes.version` обязателен;
  - `xes.features` в XSD опционален, а в [XES2] §2.1.1 назван обязательным — расхождение.
- Порядок детей log: `extension*` (атрибуты name, prefix, uri обязательны) → `global*` (`scope="trace|event"`) → `classifier*` (`name`, `keys`, опционально `scope`) → атрибуты log → `trace*` → `event*`.
- `trace` содержит атрибуты, затем `event*`; `event` содержит только атрибуты.
- У `global` атрибут `scope` в [XSD16] был `required` (строки 95, 103), в ревизии 2020 стал optional.

**Типы атрибутов** ([XSD20]; [XES2] §2.2):

| Тип | Значение |
|---|---|
| `string` | xs:string |
| `date` | xs:dateTime |
| `int` | xs:long |
| `float` | xs:double |
| `boolean` | xs:boolean |
| `id` | UUID |
| `list` | дети внутри `<values>` |

- `key` обязателен у всех типов; `value` обязателен у всех, кроме list.
- `container` есть в [XES2] §2.2.8, но отсутствует в [XSD16] и [XSD20].
- Атрибуты могут быть вложенными ([XES2] §2.3). Парсер без поддержки вложенности обязан их пропускать.
- Ключи уникальны в пределах родителя, кроме list ([XES2] §2.2).

**Стандартные extensions** ([XES2] §4; `http://www.xes-standard.org/{concept,time,lifecycle,org,cost,identity}.xesext`):
- `concept:name` — для trace «обычно case id», для event — имя activity. Также есть `concept:instance`.
- `time:timestamp` — date (xs:dateTime).
- `lifecycle:model` — «standard».
- `lifecycle:transition`, значения стандартной модели: schedule, assign, withdraw, reassign, start, suspend, resume, pi_abort, ate_abort, complete, autoskip, manualskip, unknown ([XES2] §4.2). `lifecycle:state` есть только в текущем `.xesext`.
- `org:resource`, `org:role`, `org:group` — string, уровень event.
- `cost:total`, `cost:currency` и другие.
- `identity:id`.

**Обязательность.** По [XES2] §1 и §2.5 предопределённых обязательных атрибутов нет («there are per se no predefined attributes»). Значит, `concept:name` и `time:timestamp` схемой не требуются. Что требует сам IEEE-текст — «не подтверждено». Importer должен:
- уметь работать без timestamp — тогда порядок берётся по документу;
- позволять выбрать classifier.

**Порядок событий.** Явной нормы в [XES2] нет. OpenXES `XTrace.java` L48–49 пишет: «sequences of events … in their given order». Норма IEEE — «не подтверждено».

**Classifiers** ([XES2] §2.5):
- `keys` — список через whitespace; одинарные кавычки группируют ключ с пробелами (с версии 1.4).
- Имена ProM (https://github.com/promworkbench/OpenXES, коммит 7646632):
  - «Event Name» = `concept:name` (`XEventNameClassifier.java:57`);
  - «(Event Name AND Lifecycle transition)» — композиция `XEventAndClassifier` (L75–86);
  - default `STANDARD_CLASSIFIER` — «MXML Legacy Classifier» = `concept:name lifecycle:transition` (`XLogInfoImpl.java:81–85`).

**gzip.** `.xes.gz` / `.xez` — конвенция OpenXES (`XesXmlGZIPParser.java:91`), в [XES2] её нет; статус в стандарте — «не подтверждено».

**Ловушка формата дат.** Пример в [XES2] §3 содержит `2009-11-25T14:12:45:000+02:00` — двоеточие перед миллисекундами, это не валидный xs:dateTime. Парсер дат должен быть терпимым. В rust4pm это закрыто `parse_timestamp` и `date_format`.

### 6.2 OCEL 2.0

**Метамодель** ([OCEL2] §3 Fig. 1, p. 4–6; §4 Def. 1–2, p. 7–9):

```
L = (E, O, EA, OA, evtype, time, objtype, eatype, oatype, eaval, oaval, E2O, O2O)
```

- У события ровно один тип и один timestamp.
- Значения атрибутов объектов меняются во времени: `oaval: (O × OA × U_time) → value`. Значение на момент t — последнее присвоение не позже t.
- E2O ⊆ E × U_qual × O и O2O ⊆ O × U_qual × O — квалифицированные связи.
- Допускаются события без объектов и объекты без событий.

**JSON** ([OCEL2] §8, схема в §8.2 p. 42–44; https://www.ocel-standard.org/specification/formats/json/):
- Верхний уровень: `required ["eventTypes","objectTypes","events","objects"]`.
- Типы: `required ["name","attributes"]`; атрибут типа — `required ["name","type"]`.
- Типы атрибутов: `string`, `time` (ISO 8601), `integer`, `float`, `boolean`.
- Event: `required ["id","type","time"]`, `time` — string `date-time`.
  - `attributes[]`: `required ["name","value"]`;
  - `relationships[]`: `required ["objectId","qualifier"]`.
- Object: `required ["id","type"]`.
  - `attributes[]`: `required ["name","value","time"]`;
  - `relationships[]` (O2O): `required ["objectId","qualifier"]`.
- **Ловушка.** В схеме `value` типизирован как string, а в официальных примерах встречаются JSON-числа. Importer должен принимать оба варианта.
- URL схемы `https://www.ocel-standard.org/2.0/ocel20-schema-json.json` отдаёт 404. Текст схемы взят из PDF.

**XML** ([OCEL2] §7):
- `<log>` содержит `object-types`, `event-types`, `events`, `objects`.
- Связи — `<objects><relationship object-id qualifier/>`.

**SQLite** ([OCEL2] §6, Fig. 3):
- таблицы `event`, `object`, `event_object`, `object_object`, `event_map_type`, `object_map_type`;
- таблицы по типам: `event_<type>`, `object_<type>` (со столбцами `ocel_id`, `ocel_time`, `ocel_changed_field`).

**Flattening:**
- Спецификация алгоритма не даёт, только упоминает flattening и его проблемы ([OCEL2] §2, p. 2).
- Референс — pm4py `pm4py/objects/ocel/util/flattening.py` L38–96, коммит fca1180:
  - выбирается тип объекта; каждый объект становится case;
  - в case попадают все события, связанные с объектом через E2O;
  - событие, связанное с несколькими объектами, дублируется;
  - qualifier и O2O теряются.
- rust4pm `flatten_ocel_on` устроен так же (§1.2).
- Для тикетов: case notion = объект типа `ticket`.
