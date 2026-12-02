# Продуктовое исследование: цикл «находка → действие → эффект» на рынке process mining и автоматизации

**Дата:** 2026-11-26/27. **Тип:** desk research по открытым веб-источникам.

**Цель.** Сравнить наш внутренний центр автоматизации (process mining → несостыковки → рекомендации по «лестнице автоматизации» → автоматизации → доставка изменений через фабрику и MR → измерение эффекта; MCP как слой интеграции) с лидерами рынка. Найти пробелы и приоритеты.

**Методика.** По процедуре исследования команды: использовались первичные источники (документация, release notes, блоги вендоров, научные статьи, база CVE). Поисковые запросы содержали только общие рыночные термины и названия вендоров.

**Маркировка надёжности:**
- **[док]** — документация вендора. Это первичный источник о функции, но независимо он не проверен.
- **[вендор]** — анонс, пресс-релиз или маркетинг вендора, включая цифры эффекта.
- **[незав.]** — независимый источник: научная статья, NVD/CVE, отраслевое исследование.
- **[3-я сторона]** — обзор партнёра, СМИ или агрегатора. Надёжность ниже.
- **[не подтв.]** — первоисточник найти не удалось.

Номера в квадратных скобках ссылаются на список источников в конце. Даты указаны там, где это важно. Большинство «фактов о продуктах» — это заявления самих вендоров; независимых сравнительных тестов функций в открытом доступе почти нет.

---

## 1. Краткие выводы

1. **Лидеры замыкают цикл через собственный исполнительный слой, а не через изменение кода команд.**
   - Celonis: Action Flows + Orchestration Engine [4][16].
   - UiPath: Automation Hub + очереди Orchestrator [26][27].
   - ServiceNow: Automation Center + Playbooks [43][44].
   - Microsoft: карточка «создать flow» [37].
   - Ни один process mining вендор не публикует сценарий «агент готовит MR в репозиторий команды-владельца». Этот паттерн есть только у observability-вендоров и dev-платформ: Sentry Seer, Datadog Bits Code, GitHub, GitLab [69][71][63][66].
2. **Базовые детекторы несостыковок у всех одинаковые:** conformance к BPMN, узкие места, переделки, варианты, root-cause по атрибутам.
   - Отличаются вендоры другим: человекочитаемым объяснением находки (ServiceNow Highlights, Copilot у Microsoft) [44][35], оценкой «масштаба» в деньгах или часах [43][6], ручной разметкой «допустимых» отклонений (Celonis PAM) [10] и прогнозом (Celonis + Ikigai, Сбер) [9][86].
3. **Измерение эффекта стало отдельным продуктом:** Celonis Transformation Hub с KPI Snapshots [6][7], SAP Signavio PTM с «value realized» против baseline [23][24].
   - В обоих работает связка «ожидаемая vs реализованная ценность на инициативу», а не разовый замер.
4. **Рекомендации у лидеров — это каталоги контента, а не ML.**
   - SAP: 200+ стандартных показателей и 160+ «correction recommendations» с маппингом 1:n [22].
   - Celonis: Marketplace приложений и Action Flows от вендора, партнёров и клиентов [13].
   - UiPath: «automation potential» — калькулятор экономии по активности [30].
   - Прогон шаблона на истории процесса («сработал бы на 16 из 64 кейсов») в открытых источниках не найден ни у кого. Это наш вероятный дифференциатор [не подтв. отсутствие].
5. **«Лестница автоматизации» с «самой нижней ступенью» у лидеров в явном виде не встречается.** Вендоры подталкивают к своему продукту автоматизации.
   - Ближе всего SAP: в «correction recommendations» входят изменения настроек и мастер-данных [21][22].
   - ServiceNow генерирует Playbook из «идеального пути» [43].
6. **NL-конструкторы автоматизаций зрелые как черновик, но не как готовый результат.**
   - Типовые сбои: неверные аккаунты и параметры, падение точности на длинных цепочках, нет доступа к истории запусков [41][58].
   - Рабочие практики: проверяемый черновик, прогон теста (Make Maia тестирует сценарий) [60], ограничения DLP и публикации [57].
7. **MCP стал стандартом в этой нише в 2025–2026.**
   - Свои MCP-серверы есть у Celonis [3], Microsoft Process Mining (9 read-only инструментов) [38], UiPath [34], ServiceNow [46], n8n [53], Make [59], Zapier [97], GitLab [68], GitHub [83], Atlassian [82], SAP Signavio (beta, октябрь 2026) [25] и Stormbpmn (47 инструментов) [88].
   - Процессные MCP почти везде отдают аналитику; действия выполняют через отдельные, явно включённые инструменты.
8. **Агентные MR — массовая практика, но с явными ограничениями.**
   - 71,5% из ~33,6 тыс. агентных PR в OSS смержены, но высокие цифры во многом дают PR, которые инициатор сам же и мержит (медиана 0,5 мин у Codex) [72][74].
   - Главные причины отказа: PR никто не ревьюил (38%), дубликаты (23%), падение CI (17%) [72]. Для «непрошеных» MR в чужую команду это ключевые риски.
9. **Для MR в команды рынок закрепил ограждения:**
   - агент не может одобрить или смержить свой PR, а одобрение инициатора не засчитывается;
   - CI по PR агента запускается только после одобрения человеком;
   - отдельные секреты, firewall, одна ветка [64];
   - остановка на draft PR (Sentry) [69];
   - CODEOWNERS и Backstage для поиска владельца [76][77].
10. **Российский рынок силён в process и task mining, но цикл до изменения в системах команды не замыкает никто.**
    - Proceset — лидер по зрелости в рейтинге ProcessMi [85].
    - Сбер вывел ИИ-агента для анализа (2025 — внутри банка, 2026 — на рынок) [86][87].
    - BPM/low-code-игроки (ELMA Cortex, Comindware) встраивают агентов в исполнение процессов [92][93].
    - Stormbpmn — единственный из отечественных BPMN-инструментов с публичным MCP-сервером [88]. Это прямо полезно для нашего импорта регламентов.
11. **Наши главные пробелы против лидеров** (подробно в §5):
    - формальный учёт реализованной ценности;
    - root-cause по атрибутам;
    - разметка допустимых отклонений;
    - mining журналов собственных автоматизаций и агентов (Celonis Agent Mining, ServiceNow) [17][44];
    - прогноз по незавершённым кейсам;
    - intake «брифа» в бэклог команды как промежуточная ступень перед MR.

---

## 2. Сравнительная таблица

Обозначения: ● есть (по документации или анонсу), ◐ частично или preview/beta, ○ не найдено в открытых источниках. В скобках — номера источников.

| Вендор | Поиск несостыковок | Рекомендации | Построение автоматизации | Закрытие цикла и эффект | Агенты / MR | MCP |
|---|---|---|---|---|---|---|
| **Celonis** | ● PAM: conformance к BPMN, allowlist отклонений [10][11]; ping-pong и SoD через PQL [12] | ● Marketplace apps, value framing [13] | ● Action Flows (бывший Integromat/Make), Orchestration Engine с формами-одобрениями [4][16] | ● Transformation Hub + KPI Snapshots [6][7]; Agent Mining [17][14] | ◐ агенты через AgentC и внешние платформы; MR в код — ○ | ● MCP-ассет в Studio (OAuth, 500 вызовов/мин) [3] |
| **SAP Signavio** | ● conformance, 200+ PPI, бенчмарки [21][22] | ● 160+ correction/innovation recommendations; Joule-агенты (beta) [22][18][20] | ◐ через SAP Build (детали не проверялись) | ● PTM: expected vs realized, синхронизация из PI [23][24] | ◐ Joule-агенты, Value Case Agent (beta) [18] | ◐ MCP beta, Lab Space, окт. 2026 [25] |
| **UiPath** | ● conformance, RCA (preview) [28][29] | ◐ automation potential, отправка идеи в Automation Hub [30][26] | ● триггер автоматизации из process app (вручную/авто, до 1000 объектов) [27]; Maestro + Autopilot (NL→BPMN) [33] | ◐ «до/после» на продуктовой странице [31] | ● агенты в Maestro | ● 7 типов MCP-серверов, Agent Gateway [34] |
| **Microsoft PA Process Mining** | ● rework, RCA, compare, business rules [39][40] | ● Copilot: инсайты и рекомендации по автоматизации [35] | ● Copilot «describe to design» flow (ограничения) [41][42]; карточка «create a flow» [37] | ○ нет отдельного value tracking | ◐ Copilot Studio-агент поверх PM MCP (preview) [38] | ● PM MCP-коннектор, 9 read-only инструментов [38] |
| **ServiceNow** | ● авто-находки: bottleneck, rework, ping-pong, non-conformance; idle time, touchpoints [45][43] | ● Improvement Opportunities с «magnitude», AI Highlights [43][44] | ● Playbook из идеального пути; заполненный запрос в Automation Center [43][44] | ◐ mining исполнений Playbook; формального KPI нет [44] | ◐ AI-агенты платформы; MR — ○ | ● MCP Server Console + клиент, реестр в AI Control Tower [46] |
| **Apromore** (Salesforce) | ● | ● prescriptive actions против нарушения KPI [47] | ◐ через Agentforce [48] | ● симуляция + мониторинг логов агентов [48] | ◐ Agentforce | ○ |
| **Pega** | ● bottleneck, rework, nonconformance [49] | ◐ | ● BPMN → Blueprint → приложение [50] | ○ | ◐ агенты в Blueprint | ○ (не проверялось) |
| **IBM Process Mining 2.0** | ● | ● приоритизация, what-if [51] | ◐ RPA-скаффолдинг, watsonx Orchestrate [51] | ◐ | ◐ | ○ (не проверялось) |
| **n8n / Make / Zapier** | — | ● каталоги шаблонов (n8n ~14,4 тыс.) [54] | ● NL-билдеры: n8n AI Builder, Maia, Zapier Copilot [52][60][57] | ○ | ◐ AI-агент-ноды | ● n8n (пер-workflow opt-in), Make, Zapier [53][59][97] |
| **Camunda 8.8** | — | — | ● агентный BPMN, BPMN/FEEL Copilot [61][62] | ○ | ● AI Agent connector, MCP-клиент [62] | ◐ клиент |
| **GitHub / GitLab** | — | — | — | ◐ (CI, review) | ● Copilot cloud agent, Duo Agent Platform «Issue→MR» (GA 15.01.2026) [63][66] | ● [83][68] |
| **Sentry / Datadog** | ● ошибки, перф. регрессии | ● root cause | — | ◐ | ● авто-draft PR с доказательствами [69][71] | — |
| **Proceset** (Инфомаксимум) | ● авто-гипотезы, мультипроцесс [84] | ● в Task Mining: что автоматизировать и сколько сэкономит [84] | ● «Цифровой сотрудник» (RPA) [84] | ○ | ◐ ИИ-ассистент | ○ |
| **Сбер Process Mining** | ● | ● ИИ-агент: гипотезы и корневые причины [86][87] | ○ | ◐ (эффект 5,2 млрд ₽ за 2025 [вендор]) | ◐ агент анализа | ○ |
| **VK Process Mining** | ● conformance к эталону, SLA-фильтры [94] | ○ | ○ | ○ | ○ | ○ |
| **Stormbpmn** | ◐ AI-анализ ошибок нотации, симуляция [89] | ◐ | — (моделирование, не исполнение) | — | — | ● 47 инструментов [88] |
| **ELMA365 / Comindware** | ○ process mining не найден | ◐ | ● low-code BPM + агенты (Cortex, CoPilot) [92][93] | ○ | ◐ | ○ |
| **Business Studio 6** | ○ | ○ | — (регламенты из моделей; BPMN XML с 6.1) [90][91] | — | ○ | ○ |

---

## 3. Ответы по исследовательским вопросам

### В1. Как лидеры превращают находку в действие

**Celonis.**
- Action Flows (low-code, движок бывшего Integromat) запускаются кнопкой из View или триггером [4].
- Старые Action Engine/Skills больше не развиваются в пользу Action Flows (ответ в сообществе, 2024) [5][3-я сторона].
- Orchestration Engine (куплен у Emporix, GA на Celosphere, ноябрь 2025) координирует агентов, людей и системы. Людей подключают через Forms, в том числе для одобрений [2][16].
- AI-аннотации Context Model могут напрямую запускать оркестрацию [15].
- Строят действия аналитики и CoE в Studio.
- Эффект измеряют через Transformation Hub: framed vs realized value, а KPI Snapshots хранят неизменяемую историю KPI для сравнения «до/после» [6][7].
- Agent Mining привязывает действия агентов к KPI («два независимых сигнала») [17][вендор].

**SAP Signavio.**
- Correction и innovation recommendations привязаны к стандартным показателям (PPI) [21][22].
- Joule-агенты (Dashboard Analyzer, Process Content Recommender, Value Case Creation) объявлены в 2025, на ноябрь 2025 были в beta [18][20].
- Эффект измеряется в PTM: value realized против baseline, автосинхронизация из Process Intelligence, ручная корректировка (например, Finance признаёт меньшую сумму) [23][24].

**UiPath.**
- Из графа процесса можно отправить идею в Automation Hub и пригласить владельца процесса для оценки [26].
- Автоматизацию можно запустить из process app: вручную или автоматически по условиям; создаются элементы очереди Orchestrator, лимит 1–1000 объектов [27].
- Есть калькулятор «automation potential» [30].

**Microsoft.**
- Copilot в Process Mining даёт инсайты и рекомендации [35].
- В preview рекомендации показывались карточками «create a flow» / «update your app» [37].
- С 2026 года к аналитике можно подключить агента Copilot Studio через MCP. Все 9 инструментов только читают данные [38].

**ServiceNow.**
- Правиловые авто-находки (с Vancouver, 2023), с Zurich (август 2025) — страница Improvement Opportunity с magnitude и AI-сводкой [43][45].
- Генерация Playbook из «идеального» варианта; аналитик сам выбирает conforming-вариант [43].
- Брифы из Task Mining превращаются в предзаполненный запрос в Automation Center [44].
- Ревью человеком явно описано для конфигурации и Playbook, а для запроса в Automation Center — нет [44].
- Эффект измеряется mining'ом исполнений Playbook; формальной методики нет [44].

**Apromore.**
- Схема «Discover → Simulate → Monitor»: найти возможности для агентов, смоделировать их эффект на цифровом двойнике, мониторить run-логи Agentforce [48].
- Prescriptive actions против нарушения KPI [47].

**Pega и IBM.**
- Pega: mining → BPMN → Blueprint → приложение [50].
- IBM: what-if и приоритизация, связка с watsonx Orchestrate [51][вендор].

**Что гейтится человеком.** У всех человек выбирает или одобряет:
- идею (Automation Hub);
- вариант для Playbook;
- шаги в формах Orchestration Engine;
- признание ценности (PTM).

Автоматическое исполнение по правилам есть (UiPath auto-trigger, Action Flows по триггеру), но рамки задаёт человек при настройке.

### В2. Детекторы несостыковок: стандарт и дифференциаторы

| Детектор | Статус на рынке | Примеры |
|---|---|---|
| Conformance к BPMN-регламенту (импорт BPMN) | **стандарт** | Celonis PAM [11], UiPath [28], Signavio [21], VK [94] |
| Узкие места, длительность, варианты | **стандарт** | все |
| Переделки / петли | **стандарт** | MS rework metrics [39], ServiceNow [45], Pega [49] |
| Root-cause по атрибутам | **стандарт** | MS [40], UiPath (preview) [29], MS get_correlation [38] |
| Ping-pong между группами | частый | ServiceNow авто-находка [45]; Celonis — через PQL [12] |
| SoD (разделение полномочий) | через правила/запросы | Celonis PQL [12]; у MS — business rules [40]; готового детектора не найдено |
| Пропуск обязательного шага, неверный порядок | в составе conformance | VK: «пропуск этапов, недопустимые шаги» [94] |
| Idle time, touchpoints (ручные касания) | дифференциатор ServiceNow | [43] |
| Allowlist допустимых отклонений | дифференциатор Celonis | [10] |
| NL-объяснение находки | быстро становится стандартом | ServiceNow Highlights [44], MS Copilot [35], Сбер [86] |
| Прогноз (риск SLA, зависание незавершённых) | дифференциатор | Celonis + Ikigai (май 2026) [9], Сбер (заявлено) [86] |
| Mining журналов ИИ-агентов и автоматизаций | новый дифференциатор | Celonis Agent Mining [17], ServiceNow [44], Apromore [48] |
| Пробелы в данных / мастер-данные | у SAP как категория PPI | [22] |

**Чего нет у нас** по описанию продукта: root-cause по атрибутам, idle time и touchpoints, allowlist, прогноз, mining собственных автоматизаций, SoD как готовый детектор.

**Что у нас сильнее заявленного рынком:**
- передачи между командами вне регламента как отдельный класс находок;
- владелец + затронутые кейсы + часы в неделю на каждую находку. У ServiceNow есть «magnitude», но без явного владельца [43].

### В3. Как рекомендуют, что автоматизировать, и как устроены каталоги

**Оценка возможностей.**
- UiPath: экономия при автоматизации активности [30].
- ServiceNow: «magnitude» [43].
- SAP: value cases с baseline и бенчмарки по отрасли [21][24].
- Celonis: Value Framing view в стартовых наборах [13].

**Каталоги.**
- Celonis Marketplace: приложения и Action Flows от Celonis, партнёров и клиентов, фильтры по процессу и системе-источнику [13].
- n8n: ~14,4 тыс. шаблонов. Есть программа Verified Creators; по стороннему подсчёту около 2,9 тыс. авторов, 9,8% шаблонов платные [54][3-я сторона]. Источники сами предупреждают, что не каждый шаблон проходит глубокое ревью.
- Power Automate и Zapier: шаблоны плюс NL-генерация. Make предлагает «начать с шаблона и попросить Maia адаптировать» [59].

**Ранжирование шаблона под конкретную находку с прогоном на истории** в открытых источниках не найдено.
- Ближайшие аналоги: симуляция по цифровому двойнику (Apromore, IBM) [48][51] и калькулятор UiPath [30].

### В4. Автоматизации для нетехнических пользователей и «описать словами»

**n8n AI Workflow Builder** (beta с 13.10.2025) [52].
- Каждое сообщение на создание или изменение тратит кредит.
- В модель отправляются промпт, структура workflow и тестовые данные. Учётные данные и прошлые исполнения не отправляются.
- Сторонние обзоры отмечают сбои на сложных многошаговых запросах [3-я сторона].

**Power Automate Copilot** [41][42]. Документированные ограничения:
- поддерживается подмножество коннекторов;
- нет доступа к истории запусков и логам ошибок, поэтому Copilot не может отладить упавший запуск;
- каждый flow рассматривается изолированно;
- шаги по одному делаются надёжно, на длинных цепочках точность падает;
- для моделей поддерживается только английский язык.

**Zapier Copilot** [57][58].
- Строит черновик, выбирает подключения по фиксированным правилам.
- В Enterprise публикация может требовать одобрения.
- Независимый тест (2025) показал выбор неверных аккаунтов, невалидные URL и неверный синтаксис сообщений [58][3-я сторона].

**Make Maia** [59][60].
- Цикл «собрать → человек смотрит → подключить аккаунты → протестировать».
- Работает через набор предопределённых инструментов, а не генерацией произвольного JSON.
- Тот же приём у Stormbpmn: LLM пишет DSL или компактный JSON, бэкенд строит валидный BPMN [89].

**Camunda 8.8** [61][62].
- Агентный BPMN: каждый вызов инструмента агентом — управляемая BPMN-активность.
- Есть MCP-клиент, BPMN/FEEL Copilot.

**Сквозной урок по безопасности: движки с пользовательскими выражениями становятся главной поверхностью атаки.**
- В n8n за 2025–2026 годы — серия критических RCE через выражения и песочницу.
- CVE-2025-68613 внесена CISA в каталог активно эксплуатируемых уязвимостей 11.03.2026 [55][56][незав.].
- Для нашего собственного движка (n8n только как референс) это довод:
  - не исполнять произвольный JS в выражениях;
  - валидировать черновик LLM по правилам центра;
  - ограничивать публичные webhook и form-точки.

### В5. Агентные изменения кода в репозиториях команд

**GitHub Copilot cloud agent** [63][64][65].
- Работает в облачной песочнице или GitHub Actions; одна ветка и один PR на задачу.
- Агент не может пометить PR ready, одобрить или смержить его.
- Одобрение того, кто запустил агента, не засчитывается в обязательные ревью.
- Workflows по PR агента ждут одобрения человека. С 13.03.2026 админ может это отключить.
- Агенту доступны только секреты окружения copilot; действует firewall.
- Сессия в Actions ограничена 59 минутами.
- Риск: prompt injection через скрытые комментарии в issue (BeyondTrust, октябрь–ноябрь 2026) [65][3-я сторона].

**GitLab Duo Agent Platform** [66][67].
- GA 15.01.2026 (GitLab 18.8).
- Flow «Issue → MR» открывает draft MR, связанный с issue.
- MR атрибутируется человеку, запустившему flow.

**Sentry Seer** [69][70].
- Точки остановки: root_cause, solution, code_changes, open_pr. По умолчанию — только root cause.
- В авто-режиме берутся только проблемы с ≥10 событиями за 14 дней, которые модель оценила как исправимые.
- Можно передать план другому агенту (Claude Code, Cursor, Copilot).
- Без указания `repo_name` Seer открывает PR во всех релевантных репозиториях.

**Datadog Bits Code** [71].
- Из находки делает изменение и тесты, итерирует по CI.
- Открывает PR с описанием расследования, исходной находкой и результатами тестов.
- Мержат инженеры.

**Массовые изменения.** Sourcegraph Batch Changes и Moderne: центральная команда открывает PR в десятки репозиториев и отслеживает статусы ревью и CI до merge [79][80].

**Поиск владельца.**
- Backstage: `spec.owner` обязателен; плагин CODEOWNERS заполняет владельца из файла [76][77].
- Ограничение плагина: берётся только первый владелец, источник владения неочевиден [78].
- Документация Backstage советует опираться на отношение `ownedBy`, а не на поле [76].

**OpenHands и Devin.**
- OpenHands resolver: метка на issue → песочница → PR. Поддержка GitLab через CI обсуждалась в 2025 [81].
- По Devin найдены только сторонние обзоры [98][3-я сторона, не подтв.].

**Данные о том, как принимают агентные PR** [72][73][74][75]:
- 71,5% смержено (AIDev, 33,6 тыс. PR).
- Разброс по агентам — от 43% до 83%.
- Причины отказа (выборка 600): 38% брошены без ревью, 23% дубликаты, 17% CI, 4% «фича не нужна».
- Каждая упавшая проверка снижает шансы на merge примерно на 15% [72].
- Высокий merge rate у Codex объясняется самоинициированными PR: медиана до merge 0,5 мин [74].
- Ближайший аналог «бот шлёт PR в чужую команду» — Dependabot. Там документирована «усталость от уведомлений»: команды сокращают взаимодействие или отключают бота [75].

**Вывод.** «Агент готовит MR команде-владельцу с доказательствами» — устоявшийся паттерн в двух нишах:
- observability → fix (Sentry, Datadog);
- платформенные кампании (Batch Changes, Dependabot).

Для изменений бизнес-логики команды по находке process mining публичных примеров не найдено.

**Подводные камни:**
- MR, которые никто не ревьюит;
- дубликаты с уже идущей работой команды;
- неверный владелец;
- падение CI;
- шум и усталость команд;
- prompt injection через данные находки;
- отсутствие измерения эффекта после merge.

### В6. MCP в этой нише (статус на ноябрь 2026)

**Process mining:**
- Celonis — MCP-ассет, OAuth 2.0 [3].
- Microsoft PM — 9 read-only инструментов, preview [38].
- SAP Signavio — beta в Lab Space; в открытых материалах не видно, отдаёт ли он данные Process Intelligence [25].
- Stormbpmn — 47 инструментов, ключ `sk_storm_` [88].
- Proceset, Сбер, VK — не найдено.

**Автоматизация:**
- n8n: MCP на уровне инстанса. Нужен двойной opt-in (инстанс + каждый workflow). С 2.13 через MCP можно строить и редактировать workflow [53].
- Make: сценарии с расписанием On-Demand становятся инструментами; есть и MCP-клиент [59].
- Zapier: отдельные действия приложений как инструменты [97][3-я сторона].
- UiPath: 7 типов серверов, Agent Gateway [34].
- ServiceNow: Server Console + клиент. Регистрации проходят одобрение в AI Control Tower, есть реестр доверенных серверов [46].
- Camunda: MCP-клиент [62].

**Dev-платформы:**
- GitHub — github-mcp-server [83].
- GitLab — `/api/v4/mcp`, по сторонним данным GA в 19.5 [68][3-я сторона по версии].
- Atlassian Rovo MCP — GA в январе–феврале 2026 [82].

**Паттерны:**
- инструменты включаются явно и по одному (n8n, Celonis);
- отдельный реестр и одобрение серверов (ServiceNow);
- минимальный список инструментов, чтобы не раздувать контекст (SAP) [25];
- OAuth с правами пользователя.

### В7. Российский рынок

- **Proceset (Инфомаксимум)** [84][85]:
  - process и task mining, мультипроцессная аналитика, авто-гипотезы;
  - Task Mining показывает, что автоматизировать и сколько это сэкономит;
  - автоматизация через «Цифрового сотрудника»;
  - лидер рейтинга зрелости ProcessMi (8,5) [85][3-я сторона; рейтинг ProcessMi, вероятно, не вполне независим — vc-публикации похожи на рекламу].
- **Process Mining Сбера** [86][87]:
  - ИИ-агент по запросу на естественном языке считает показатели, проверяет десятки гипотез, ищет корневые причины и выдаёт отчёт;
  - в 2025 работал внутри банка, в 2026 объявлен выход на рынок. Коммерческая доступность на ноябрь 2026 не подтверждена;
  - курс на Process Intelligence с прогнозом;
  - заявлен эффект 5,2 млрд ₽ за 2025 [вендор].
- **VK Process Mining 2.0** [94]: conformance к эталону (пропуски этапов, недопустимые шаги), SLA-фильтры, task mining.
- **PIX Процессы** [95]: BPM + PM + TM; ИИ строит схему по тексту регламента и генерирует гипотезы.
- **Stormbpmn** [88][89]:
  - BPMN 2.0, генерация схем и регламентов ИИ, AI-анализ ошибок нотации, симуляция;
  - MCP-сервер, REST API на старших тарифах;
  - для нас это источник регламентов и потенциальный приёмник «изменений регламента» с нижней ступени лестницы.
- **Business Studio 6** [90][91]: регламенты генерируются из моделей; экспорт и импорт BPMN XML с 6.1. ИИ-функций в открытых источниках не найдено.
- **ELMA365** [92]: ELMA Cortex — конструктор корпоративных агентов с ролями и KPI (анонс ноябрь 2025, релиз в 2026). Process mining не найден.
- **Comindware** [93]: ИИ-ассистенты в low-code BPM (декабрь 2025). Process mining не найден.

**Итог по рынку РФ.** Mining и аналитика с ИИ развиты. Исполнение (BPM/low-code + агенты) развито отдельно. Связки «находка → изменение в системе команды через MR с замером эффекта» не найдено ни у кого.

---

## 4. Чем мы уже отличаемся (кратко)

- Нижняя ступень «лестницы» (сначала поменять регламент или правило, а не строить бота). У вендоров уклон в собственный продукт автоматизации.
- Прогон шаблона на собственной истории процесса до включения.
- Фабрика изменений собственных правил: план → проверки регламента → конфликты → replay → eval → PR → человек.
- Центр сам является MCP-сервером для ассистентов команд, а MCP служит единым слоем интеграции.
- Передачи между командами вне регламента с владельцем и часами в неделю.

## 5. Gap analysis: чего не хватает против лидеров

| # | Пробел | У кого есть | Значимость |
|---|---|---|---|
| G1 | Учёт ценности: baseline, неизменяемые снимки KPI, ожидаемая vs реализованная ценность на находку и автоматизацию, ручное «признание» эффекта владельцем | Celonis [6][7], SAP PTM [23][24] | высокая |
| G2 | Root-cause по атрибутам (почему эти кейсы медленные или отклоняются) | MS [38][40], UiPath [29] | высокая |
| G3 | Разметка «отклонение допустимо» с причиной; исключение из conformance rate и из рекомендаций | Celonis PAM [10] | высокая (снижает шум) |
| G4 | Mining журналов собственных автоматизаций и агентов на той же карте; конфликты автоматизаций | Celonis Agent Mining [14][17], ServiceNow [44], Apromore [48] | высокая |
| G5 | Промежуточная ступень доставки: предзаполненный бриф (бизнес-кейс + технический бриф) в бэклог команды | ServiceNow Automation Center [44], UiPath Automation Hub [26] | высокая |
| G6 | Idle time / touchpoints как метрики находок | ServiceNow [43] | средняя |
| G7 | Прогноз для незавершённых кейсов (риск SLA, зависание) как триггер автоматизаций | Celonis + Ikigai [9], Сбер [86] | средняя |
| G8 | What-if симуляция изменённого регламента | Apromore [48], IBM [51], Stormbpmn [89], Celonis (импорт PAM в симуляцию, план) [11] | средняя |
| G9 | Сигналы качества в каталоге шаблонов (верификация, число применений, реализованный эффект) | n8n Verified Creators [54], Celonis Marketplace [13] | средняя |
| G10 | Реестр и одобрение MCP-серверов, телеметрия вызовов | ServiceNow AI Control Tower [46] | средняя |
| G11 | Task mining (действия на рабочих местах) | все лидеры, Proceset | низкая для нашего контура (данные — логи систем) |
| G12 | Бенчмарки «команда против команды» по одному процессу | SAP (отраслевые бенчмарки) [21] | средняя, внутренний аналог легко сделать |

## 6. Топ-10 рекомендаций

Отсортировано по ценности для пользователей и «вау»-эффекту. Сложность: S — недели, M — 1–2 месяца, L — квартал и больше (оценка наша).

1. **Карточка «реализованный эффект»** (G1), **M**.
   - На каждую находку и автоматизацию: baseline, снимки KPI, «ожидали X ч/нед — получили Y».
   - Владелец подтверждает эффект; фабрика замеряет его автоматически после merge.
   - Вау-эффект: живая сумма «центр сэкономил N часов».
2. **Карта автоматизаций как event log** (G4), **M**.
   - Журналы запусков наших workflow и агентов загружаются тем же движком mining.
   - Показываем, где автоматизация реально срабатывает, где конфликтует и как сдвинула KPI.
   - Естественно продолжает существующие «живую карту» и replay.
3. **«Почему?» для каждой находки** (G2), **M**.
   - Влияние атрибутов (команда, тип, канал) на длительность и отклонения плюс объяснение на русском в стиле ServiceNow Highlights, но со ссылками на кейсы.
4. **Разметка «допустимо» и обратная связь по находкам** (G3), **S**.
   - Владелец закрывает находку с причиной; это влияет на conformance, ранжирование и шаблоны.
   - Дешёвый способ сильно снизить шум.
5. **Двухступенчатая доставка в команды: бриф → MR** (G5), **M**.
   - По умолчанию в бэклог команды-владельца уходит issue с доказательствами (кейсы, часы, dry-run, предлагаемый diff).
   - Draft MR агентом — по кнопке команды или по opt-in для низкорисковых классов изменений. См. §7.
6. **Поиск владельца и дедупликация перед MR**, **M**.
   - Владелец: Backstage `ownedBy` → CODEOWNERS → подтверждение человеком.
   - Перед открытием MR — поиск открытых MR и issues по тем же файлам и теме: 23% отклонённых агентных PR — дубликаты [72].
   - CI должен быть зелёным до открытия MR.
7. **«Автоматизация словами» с обязательным прогоном**, **S/M**.
   - Черновик собирается только из инструментов и узлов центра (не свободный JSON), как у Maia и Stormbpmn.
   - Обязательны dry-run на истории и тестовый запуск в песочнице.
   - Пользователь видит явный список «что я не смог настроить».
   - Без исполнения произвольного кода в выражениях (уроки CVE n8n).
8. **Каталог шаблонов с репутацией** (G9), **S**.
   - Метка «проверено центром», число применений в командах, средний реализованный эффект.
   - Ранжирование по фактическому эффекту, а не только по совпадению с находкой.
9. **Прогноз как триггер** (G7), **L**.
   - Риск нарушения SLA или зависания по незавершённым кейсам; запуск ожиданий, эскалаций и одобрений до нарушения.
10. **Governance MCP** (G10), **M**.
    - Реестр доверенных серверов.
    - Явное поинструментное включение (как n8n per-workflow и Celonis asset).
    - Аудит вызовов; разделение read и write инструментов.
    - Отдельное одобрение для write-инструментов систем команд.

Кандидаты вне топ-10:
- what-if по регламенту через MCP Stormbpmn (G8);
- метрики idle time и touchpoints (G6);
- межкомандные бенчмарки (G12).

## 7. «MR в команду или агент, который потом делает MR?»

Вопрос в том, открывает ли центр сам (своим агентом) MR в репозиторий команды-владельца, или центр передаёт команде задачу или бриф, а MR делает агент по инициативе команды.

**Что показывает рынок.**
1. **Dev-платформы строят агентный MR вокруг человека-инициатора внутри команды.**
   - Issue назначается агенту (GitHub) или запускается «Generate MR with Duo» (GitLab).
   - MR атрибутируется инициатору, а его одобрение не засчитывается [64][67].
   - Вся модель ответственности предполагает, что работу запросил кто-то из владельцев репозитория.
2. **Высокий merge rate агентных PR в основном у самоинициированных PR** (медиана 0,5 мин) [74].
   - У PR, пришедших «снаружи», главная причина отказа — их никто не ревьюит (38%), затем дубликаты (23%) [72].
   - История Dependabot показывает, что поток непрошеных бот-PR вызывает усталость и отключение [75].
3. **Прямой MR из находки — устоявшийся паттерн только там, где находка однозначна и узко локализована:**
   - ошибка или стек (Sentry, Datadog) — и даже там по умолчанию стоп на root cause, а авто-режим действует только при пороге частоты и «fixability» [69];
   - механические кампании (зависимости, миграции) с централизованным трекингом [79][80].
4. **Process mining вендоры направляют находку в intake-очередь,** а не в код: Automation Hub [26], Automation Center [44], Transformation Hub [6].

**Рекомендация — гибрид, по умолчанию «pull», «push» только по opt-in.**
- **По умолчанию:** центр создаёт в трекере команды-владельца issue с доказательствами (кейсы, часы в неделю, dry-run, предлагаемый план или diff) и кнопкой «сделать draft MR агентом».
  - Агент запускается от имени нажавшего члена команды, работает в песочнице и открывает draft MR со ссылкой на issue.
  - Так совпадает модель ответственности GitHub и GitLab и устраняются «брошенные» MR.
- **Push (агент центра сам открывает draft MR)** — только при одновременном выполнении условий:
  - команда включила opt-in для класса изменений (пороги, конфигурации, маршрутизация, тексты);
  - владелец однозначен (Backstage/CODEOWNERS);
  - дубликатов нет;
  - CI зелёный;
  - находка устойчива (порог по числу кейсов и времени, аналог правила Sentry «≥10 событий за 14 дней»);
  - соблюдается лимит открытых MR центра на команду.
- **Всегда:**
  - draft-статус, без auto-merge;
  - ревью по CODEOWNERS;
  - CI по MR агента только после одобрения человеком;
  - отдельные секреты песочницы;
  - малый размер diff;
  - в описании: находка, затронутые кейсы, ожидаемый эффект, как будет измерен;
  - трекинг «кампании» по всем командам (как Batch Changes);
  - замер эффекта на свежих данных после merge (G1).
- **Почему не чистый push:** в публичных данных нет примеров, что непрошеные MR в бизнес-логику чужих команд стабильно принимаются. Риски (неверный владелец, дубликаты, игнор, prompt injection через данные находки [65]) подтверждены эмпирически. Решение по сути процесса — продуктовое, его должен принять владелец, а не ревьюер кода.

---

## 8. Источники

Доступ ко всем — 2026-11-26/27. В скобках — тип источника и дата, где она известна.

**Celonis**
1. https://www.celonis.com/news/article/celonis-next-2025-product-showcase (вендор, май 2025)
2. https://siliconangle.com/2025/11/04/celonis-feeds-ai-agents-process-intelligence-data-enhance-operational-context/ (СМИ, 2025-11-04)
3. https://developer.celonis.com/mcp-server-asset/overview (док)
4. https://docs.celonis.com/en/action-flow-inputs.html (док)
5. https://community.celonis.com/general-product-q-a-2/skill-vs-action-flow-4239 (сообщество, 2024)
6. https://www.celonis.com/blog/celonis-transformation-hub-a-centralized-location-for-quantifying-process-improvement-value (вендор)
7. https://community.celonis.com/product-updates/three-weeks-of-innovation-driving-impact-with-ai-automation-and-value-transparency-6284 (вендор, ~2026)
8. https://www.celonis.com/news/article/finally-enterprise-ai-gets-the-context-it-needs-to-succeed-celonis-next-2026 (вендор, май 2026)
9. https://www.celonis.com/news/press/celonis-launches-the-context-model-to-eliminate-enterprise-ais-operational-blind-spots-agrees-to-acquire-ai-decision-intelligence-leader-ikigai-labs (вендор, 2026-05-12)
10. https://community.celonis.com/product-updates/process-adherence-manager-deviation-allowlisting-added-2025-02-13-5108 (док/вендор, 2025-02-13)
11. https://www.celonis.com/blog/celonis-process-management-delivers-next-level-operational-excellence (вендор)
12. https://www.researchgate.net/publication/360196445_Celonis_PQL_A_Query_Language_for_Process_Mining (научная глава авторов Celonis)
13. https://www.celonis.com/platform/marketplace (вендор)
14. https://www.celonis.com/news/article/scaling-the-agentic-enterprise-with-microsoft-agent-365-and-celonis (вендор, май 2026)
15. https://www.celonis.com/news/article/celonisnow-breaks-down-the-latest-celonis-platform-updates-and-why-they-matter-for-your-business (вендор, ~авг. 2026)
16. https://academy.celonis.com/learn/video/exploring-the-celonis-orchestration-engine (вендор)
17. https://techvoices.com/video-podcast/celoniss-dan-brown-on-how-ai-agents-transform-business (интервью CPO, 2025-11-18)

**SAP Signavio**
18. https://community.sap.com/t5/technology-blog-posts-by-sap/a-new-era-of-process-management-and-transformation-joule-and-joule-agents/ba-p/14255459 (вендор, 2025)
19. https://community.sap.com/t5/technology-blog-posts-by-sap/joule-with-sap-signavio-is-now-ga-your-conversational-gateway-to-process/ba-p/14274258 (вендор)
20. https://www.processexcellencenetwork.com/process-mining/news/sap-signavio-announces-beta-launch-of-5-new-joule-agents-to-boost-process-transformation (СМИ, 2025-11-21)
21. https://help.sap.com/docs/signavio-process-intelligence/user-guide/features-of-sap-signavio-process-intelligence (док); https://help.sap.com/doc/dbe5b7e54b9e4bccade17c4c4fbac1d1/SHIP/en-US/FeatureScopeDescriptionSAPSignavioProcessIntelligence_EN.pdf (док)
22. https://learning.sap.com/courses/discovering-enterprise-automation-with-sap/identifying-inefficiencies-with-sap-signavio-process-insights (док/обучение)
23. https://community.sap.com/t5/technology-blog-posts-by-sap/sap-signavio-ocotber-2026-product-release-process-transformation-management/ba-p/14505969 (вендор, окт. 2026)
24. https://community.sap.com/t5/technology-blog-posts-by-sap/from-potential-to-realized-value-tracking-business-outcomes-with-process/ba-p/14512257 (вендор, окт.–нояб. 2026)
25. https://community.sap.com/t5/technology-blog-posts-by-sap/getting-started-with-the-mcp-server-on-lab-space-for-sap-signavio-solutions/ba-p/14493570 (вендор, окт. 2026)

**UiPath**
26. https://docs.uipath.com/process-mining/automation-cloud/latest/user-guide/sending-automation-ideas-to-uipath-automation-hub (док)
27. https://docs.uipath.com/process-mining/automation-cloud/latest/user-guide/triggering-an-automation-from-a-process-app (док)
28. https://docs.uipath.com/process-mining/automation-cloud/latest/user-guide/conformance-checking (док)
29. https://docs.uipath.com/process-mining/automation-suite/2.2510/user-guide/root-cause-analysis (док)
30. https://docs.uipath.com/process-mining/automation-cloud/latest/user-guide/process-mining (док)
31. https://www.uipath.com/product/process-mining (вендор)
32. https://www.uipath.com/blog/product-and-updates/orchestrating-the-agentic-enterprise-whats-new-in-uipath-2025-10 (вендор, окт. 2025)
33. https://docs.uipath.com/maestro/automation-cloud/latest/user-guide/autopilot-for-maestro (док)
34. https://docs.uipath.com/orchestrator/automation-cloud/latest/user-guide/about-mcp-servers (док)

**Microsoft**
35. https://learn.microsoft.com/en-us/power-automate/process-mining-copilot-in-process-analytics (док)
36. https://learn.microsoft.com/en-us/power-platform/release-plan/2025wave1/power-automate/integrate-copilot-process-mining-analysis (док)
37. https://www.microsoft.com/en-us/power-platform/blog/power-automate/microsoft-announces-preview-of-new-copilot-capabilities-in-power-automate-process-mining/ (вендор)
38. https://learn.microsoft.com/en-us/power-automate/process-mining-mcp-create-cps-agent (док, preview, обновлено 2026-10-29)
39. https://learn.microsoft.com/en-us/power-automate/minit/rework-metrics (док)
40. https://learn.microsoft.com/en-us/power-platform/release-plan/2025wave2/power-automate/process-mining (док)
41. https://learn.microsoft.com/en-us/power-automate/copilot-cloud-flows-tips (док)
42. https://learn.microsoft.com/en-us/power-automate/faqs-copilot (док)

**ServiceNow, Apromore, Pega, IBM**
43. https://www.servicenow.com/community/process-mining-blog/what-s-new-for-process-mining-in-the-zurich-release/ba-p/3355644 (вендор, 2025-08-19)
44. https://www.servicenow.com/community/process-mining-blog/now-assist-skills-for-process-and-task-mining/ba-p/3563606 (вендор, 2026-06-23)
45. https://www.servicenow.com/community/process-mining-blog/what-s-new-for-process-mining-formerly-process-optimization-in/ba-p/2636778 (вендор, 2023)
46. https://www.servicenow.com/community/servicenow-otto-articles/what-s-new-in-mcp-server-console-from-skills-to-full-platform/ta-p/3541621 (вендор, 2026)
47. https://www.businesswire.com/news/home/20250922807297/en/Apromore-Expands-AI-Portfolio-With-Performance-Insights-Copilot (вендор, 2025-09-22)
48. https://apromore.com/blog/harnessing-the-power-of-agentforce-with-apromore-process-intelligence (вендор)
49. https://www.pega.com/about/news/press-releases/pega-launches-pega-process-mining-generative-ai-ready-apis-enable (вендор)
50. https://community.pega.com/blog/how-do-i-use-my-process-data-jump-start-legacy-transformation-pega-genai-blueprint (вендор, ~2025)
51. https://www.ibm.com/products/process-mining (вендор)

**Автоматизация**
52. https://docs.n8n.io/build/ways-of-building-workflows/ai-workflow-builder (док)
53. https://docs.n8n.io/connect/connect-to-n8n-mcp-server (док); https://community.n8n.io/t/introducing-instance-level-mcp-access-in-n8n-beta/223178 (вендор, 2025)
54. https://n8n.io/workflows/ (вендор); https://dev.to/retailboxautomation/what-n8ns-13491-public-templates-connect-2026-study-5h88 (3-я сторона, окт. 2026)
55. https://nvd.nist.gov/vuln/detail/CVE-2025-68613 (незав.)
56. https://www.rapid7.com/blog/post/etr-ni8mare-n8scape-flaws-multiple-critical-vulnerabilities-affecting-n8n/ (незав., 2026)
57. https://help.zapier.com/hc/en-us/articles/15703650952077-Use-the-power-of-AI-to-generate-Zap-workflows (док)
58. https://www.xray.tech/post/zapier-ai-copilot (3-я сторона, ~2025)
59. https://www.make.com/blog/waves-make-product-releases-2025 (вендор, 2025-10-16)
60. https://help.make.com/maia-by-make-system-card (док)
61. https://docs.camunda.io/docs/8.8/reference/announcements-release-notes/880/whats-new-in-88/ (док)
62. https://docs.camunda.io/docs/8.8/components/connectors/out-of-the-box-connectors/agentic-ai-aiagent/ (док)

**Агенты, MR, владение**
63. https://docs.github.com/en/copilot/concepts/agents/coding-agent/about-coding-agent (док)
64. https://docs.github.com/en/copilot/responsible-use/agents (док)
65. https://www.beyondtrust.com/blog/entry/github-copilot-hidden-prompt-injection-agent-takeover (3-я сторона, 2026)
66. https://about.gitlab.com/press/releases/2026-01-15-gitlab-announces-duo-agent-platform-general-availability/ (вендор, 2026-01-15)
67. https://mbees.med.uni-augsburg.de/gitlab/help/user/duo_agent_platform/flows/issue_to_mr.md (зеркало документации GitLab, версия beta 18.3; актуальную версию на docs.gitlab.com не сверяли)
68. https://docs.gitlab.com/user/model_context_protocol/mcp_server/ (док)
69. https://docs.sentry.io/api/seer/start-seer-issue-fix/ (док)
70. https://sentry.io/cookbook/self-healing-workflow-seer/ (вендор)
71. https://www.datadoghq.com/blog/bits-ai-dev-agent/ (вендор)
72. Ehsani R. et al. *Where Do AI Coding Agents Fail?* arXiv:2601.15195, 2026-01-21 (MSR'26), https://arxiv.org/html/2601.15195 (незав.)
73. *Comparing AI Coding Agents: A Task-Stratified Analysis of PR Acceptance*, arXiv:2602.08915, https://arxiv.org/html/2602.08915v1 (незав.)
74. *Investigating Autonomous Agent Contributions in the Wild*, arXiv:2604.00917, https://arxiv.org/pdf/2604.00917 (незав.)
75. He R. et al. *Automating Dependency Updates in Practice: An Exploratory Study on GitHub Dependabot*, IEEE TSE, arXiv:2206.07230, https://arxiv.org/html/2206.07230v2 (незав.)
76. https://backstage.io/docs/features/software-catalog/descriptor-format/ (док)
77. https://github.com/backstage/community-plugins/tree/main/workspaces/catalog/plugins/catalog-backend-module-codeowners (док/код)
78. https://github.com/backstage/backstage/issues/29993 (issue)
79. https://sourcegraph.com/docs/batch-changes (док)
80. https://moderne.ai/blog/how-to-modernize-at-scale-batch-changes-and-mass-pr-issuance-with-moderne (вендор)
81. https://github.com/OpenHands/OpenHands/issues/5210 (issue, 2025)
82. https://confluence.atlassian.com/cloud/blog/2026/01/atlassian-cloud-changes-jan-5-to-jan-12-2026 (вендор, янв. 2026)
83. https://github.com/github/github-mcp-server (код вендора; в этой сессии отдельно не открывался)

**Россия**
84. https://infomaximum.ru/process-mining (вендор)
85. https://processmi.com/blog/rossijskij-rynok-process-mining-obzor-luchshih-reshenij-issledovanie-processmi/ (3-я сторона, 2025–2026)
86. https://plusworld.ru/articles/69868/ (СМИ, янв. 2026)
87. https://perm.aif.ru/economic/details/bank-planiruet-v-2026-godu-vyvesti-na-rynok-ii-agenta-dlya-process-mining (СМИ, янв. 2026)
88. https://stormbpmn.com/ai/mcp (вендор)
89. https://stormbpmn.com/product/ai-instruments (вендор); https://stormbpmn.com/blog/bpmn/kak-ai-pomogaet-v-stormbpmn (вендор)
90. https://www.businessstudio.ru/news/item/business_studio_6/ (вендор, 2023-11-20)
91. https://www.businessstudio.ru/help/faq/doku.php/ru/versions/6.1.9014 (док)
92. https://elma365.com/ru/news/elma-day25-korporativnyj-ai-stanovitsya-chastyu-processov/ (вендор, нояб. 2025)
93. https://www.cnews.ru/news/line/2025-12-08_comindware_vstroila_ii-assistentov (СМИ/пресс-релиз, 2025-12-08)
94. https://tech.vk.ru/blog/vk-tech-predstavil-novye-vozmozhnosti-vk-process-mining-dlya-audita-i-optimizatsii-biznes-protsessov/ (вендор)
95. https://pix.ru/products/pix-pm/ (вендор)

**Прочее** (номер 96 не используется)

97. https://mcpservers.org/servers/zapier/zapier (3-я сторона: каталог MCP; официальную страницу Zapier не открывали)
98. https://www.lindy.ai/blog/devin-review (3-я сторона, 2026; первичной документации Devin не найдено)

**Не удалось проверить:**
- точный текущий статус Joule-агентов Signavio (GA или beta);
- отдаёт ли MCP Signavio данные Process Intelligence;
- коммерческую доступность ИИ-агента Сбера;
- наличие MCP у Pega, IBM, Proceset;
- генерацию Action Flows из текста в Celonis;
- версию GA MCP-сервера GitLab (только по сторонним сайтам).
