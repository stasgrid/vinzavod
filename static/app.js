'use strict';
const $ = s => document.querySelector(s);
const esc = v => String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const labels={draft:'Черновик',queued:'В очереди',generating:'В разработке',review:'На проверке',building:'Сборка',deploying:'Развёртывание',running:'Запущено',failed:'Ошибка',pending:'Ожидание',completed:'Завершено',complete:'Завершено',success:'Успешно',succeeded:'Успешно',in_progress:'В работе',active:'В работе',healthy:'Работает',available:'Доступно',unavailable:'Недоступно',ready:'Готово',ok:'Работает',error:'Ошибка',unknown:'Неизвестно',connected:'Подключено',disconnected:'Нет подключения',skipped:'Пропущено'};
const stageNames={generate:'Генерация',generation:'Генерация',generating:'Генерация',review:'Ревью кода',build:'Сборка',building:'Сборка',deploy:'Развёртывание',deployment:'Развёртывание',deploying:'Развёртывание',plan:'Планирование',planning:'Планирование',test:'Проверка',testing:'Проверка',validate:'Проверка',Задача:'Задача',Разработка:'Разработка',Ревью:'Проверка кода',Сборка:'Сборка',Деплой:'Запуск'};
const envNames = {development:'Разработка', staging:'Стенд', production:'Рабочая среда'};
const activeStatuses = ['queued','generating','building','deploying'];
const pipeline = [
  {filter:'preparing', label:'Подготовка', compact:'Задачи', statuses:['draft','queued']},
  {filter:'generating', label:'Разработка', compact:'Код', statuses:['generating']},
  {filter:'review', label:'На проверке', compact:'Ревью', statuses:['review']},
  {filter:'delivery', label:'Выпуск', statuses:['building','deploying']},
  {filter:'running', label:'В средах', statuses:['running']},
];
const taskTabs = [
  ['internals','Обзор'], ['checks','Проверки'], ['code','Код'], ['deploy','Выпуск']
];
const extraTabs = [['diff','Изменения'], ['logs','Журнал'], ['runtime','Логи приложения']];
const roleNames = {
  analyst:['Архитектор','Определяет, что должно уметь приложение.'],
  server:['Сервер','Пишет серверную часть.'],
  ui:['Интерфейс','Собирает экран и действия пользователя.'],
  reviewer:['Проверяющий','Сверяет сервер и интерфейс с задачей.'],
  devops:['DevOps-агент','Одобряет сборку и ведёт релиз по средам OpenChoreo.']
};
const logStageNames = {agent:'Агенты', review:'Ревью', build:'Сборка', deploy:'Выпуск', devops:'DevOps-агент', error:'Ошибка'};
const TASK_TEMPLATES = {accounting:{
  title:'Недостающие документы',
  prompt:'Создай приложение для бухгалтерии. Принимает два реестра CSV или XLSX: ожидаемые документы и полученные. Сверяет суммы по контрагенту и номеру документа, выделяет отсутствующие документы и расхождения, формирует текст запроса поставщику. Деньги считай в копейках. Пример: ожидаем 48 000 ₽, получено 45 000 ₽, расхождение 3 000 ₽. После исправления на 48 000 ₽ документ исчезает из нерешённых. Дай встроенный пример. Для приёмочного теста реализуй POST /api/reconcile: JSON с массивами expected и received, строки {party, document, amount}, amount в рублях. Ответ {rows:[{party, document, expected_kopecks, actual_kopecks, difference_kopecks, status}]}, где difference_kopecks = expected_kopecks − actual_kopecks, status для несовпадения — difference.'
},catalog:{
  title:'Каталог сервисов',
  prompt:'Сделай каталог внутренних сервисов. Покажи карточки с названиями и описаниями, добавь поиск по названию и покажи, сколько сервисов найдено.'
},"zakupki": {"title": "Заявки на закупку", "prompt": "Создай русскоязычный сервис «Заявки на закупку» для отдела закупок.\n\nСервер app.py — короткий, без HTML внутри: Python стандартной библиотеки, ThreadingHTTPServer на 0.0.0.0:8080, данные хранятся в памяти процесса. GET / читает файл index.html рядом с app.py и отдаёт его с заголовком Content-Type: text/html; charset=utf-8. Вся разметка и стили — только в index.html. GET /health возвращает HTTP 200 и JSON {\"status\":\"ok\"}.\nAPI:\n- GET /api/requests — список заявок;\n- POST /api/requests — новая заявка из JSON {\"item\",\"department\",\"amount\"}, статус «На согласовании»; проверь, что поля заполнены и сумма — положительное число, иначе HTTP 400 с понятной ошибкой;\n- POST /api/requests/<id>/approve и POST /api/requests/<id>/reject — меняют статус на «Одобрена» или «Отклонена», только из статуса «На согласовании», иначе HTTP 409.\n\nНачальные заявки (сумма в рублях):\n1 — Ноутбуки для разработчиков, ИТ, 1 200 000, Одобрена;\n2 — Лицензии IDE, ИТ, 340 000, На согласовании;\n3 — Мебель для переговорной, АХО, 280 000, На согласовании;\n4 — Серверы для стенда, Инфраструктура, 2 100 000, Одобрена;\n5 — Обучение команды, HR, 150 000, Отклонена.\nБюджет квартала — 5 000 000 ₽.\n\nСтраница index.html, только встроенные CSS и JavaScript:\n- тёмная тема: фон #1b1b1b, карточки #222222, акцент #26d07c, текст #f4f4f4, шрифт system-ui, прямые углы;\n- заголовок «Заявки на закупку» и подзаголовок «Отдел закупок · IV квартал»;\n- четыре карточки-показателя, пересчитываются после каждого действия: «Всего заявок», «На согласовании», «Одобрено на сумму» в рублях, «Освоено бюджета» в процентах с полосой прогресса;\n- форма «Новая заявка» с полями «Позиция», «Подразделение», «Сумма, ₽» и кнопкой «Создать заявку»; ошибки сервера показываются под формой; после успешного создания очисти поля через заранее сохранённую ссылку на форму (const form = document.getElementById(...)), а не через event.currentTarget после await;\n- фильтр по статусу: «Все», «На согласовании», «Одобрена», «Отклонена»;\n- таблица со столбцами «№», «Позиция», «Подразделение», «Сумма», «Статус», «Действия»; суммы с пробелами между разрядами и знаком ₽; статус — цветная метка: «Одобрена» зелёная, «На согласовании» жёлтая, «Отклонена» красная; для заявок на согласовании в столбце «Действия» кнопки «Одобрить» и «Отклонить»;\n- данные загружаются через /api/requests относительными путями (./api/requests), без перезагрузки страницы.\n\nБез базы, CDN, внешних шрифтов и внешних запросов."}, "oncall": {"title": "График дежурств", "prompt": "Создай русскоязычный сервис «График дежурств» для платформенной команды.\n\nСервер app.py — короткий, без HTML внутри: Python стандартной библиотеки, HTTPServer на 0.0.0.0:8080. GET / читает файл index.html рядом с app.py и отдаёт его с заголовком Content-Type: text/html; charset=utf-8. Вся разметка и стили — только в index.html. GET /health возвращает HTTP 200 и JSON {\"status\":\"ok\"}. GET /api/shifts возвращает JSON-список смен ниже.\n\nСмены на неделю 24–30 ноября, каждая с 09:00 до 21:00 МСК:\n24 ноября — Анна Смирнова, основной;\n25 ноября — Илья Петров, основной;\n26 ноября — Мария Козлова, основной;\n27 ноября — Олег Иванов, резервный;\n28 ноября — Анна Смирнова, резервный.\n\nСтраница index.html, только встроенные CSS и JavaScript:\n- тёмная тема: фон #1b1b1b, карточки #222222, акцент #26d07c, текст #f4f4f4, шрифт system-ui, прямые углы;\n- заголовок «График дежурств» и подзаголовок «Платформенная команда · неделя 24–30 ноября»;\n- блок «Сейчас дежурит» с зелёной рамкой: Мария Козлова, основной, 26 ноября, 09:00–21:00 МСК;\n- три карточки-показателя: «Смен на неделе: 5», «Дежурных: 4», «Часов: 60»;\n- поле ввода с подписью «Фильтр по имени»;\n- таблица со столбцами «Дата», «Время», «Дежурный», «Роль»; все пять смен уже отрисованы в HTML; роль показана меткой: «основной» — зелёная, «резервный» — серая;\n- фильтр скрывает строки, где имя не совпадает; если ничего не найдено, показывает строку «Никого не найдено».\n\nСервис только для чтения, без базы, CDN, внешних шрифтов и внешних запросов."}};
const roleLabels = {queued:'Ожидает',running:'В работе',done:'Готово',failed:'Ошибка'};
const state={tasks:[],selected:null,task:null,view:'overview',tab:'code',file:null,files:[],filesKey:null,diff:null,diffKey:null,busy:false,refreshing:false,status:null,infra:null,stage:null,runtimeEnv:null,runtimeRequest:0,checkIndex:1,draftProvider:null,draftDatabase:null,draftAutopilot:null,
  tasksFresh:null, tasksUpdatedAt:null, updatedAt:null, taskFresh:null, taskVersion:0, taskLoading:false, detailRefreshVersion:null, actionError:null};
function badge(status, label = labels[status] || status || 'Неизвестно'){return `<span class="badge ${esc(String(status).replace(/[^a-z_]/g,''))}">${esc(label)}</span>`;}
function date(v,time=false){if(!v)return '—';const d=new Date(v);return Number.isNaN(d.getTime())?String(v):d.toLocaleString('ru-RU',time?{hour:'2-digit',minute:'2-digit',second:'2-digit'}:{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'});}
async function api(path, body) {
  const headers = {Accept:'application/json'};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {
    method:body === undefined ? 'GET' : 'POST', headers,
    body:body === undefined ? undefined : JSON.stringify(body), signal:AbortSignal.timeout(25000)
  });
  const text = await response.text();
  let data;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    if (response.ok) throw new Error('Сервис вернул некорректный ответ');
  }
  if (!response.ok) {
    const detail = Array.isArray(data?.detail) ? data.detail[0]?.msg : data?.detail;
    const message = [detail,data?.error,data?.message].find(value => typeof value === 'string')?.replaceAll('«Системы»','«Сервисы»');
    const error = new Error(message?.replace(/^Value error, /,'') ||
      `Ошибка ${response.status}: ${text.slice(0,250) || response.statusText}`);
    error.status = response.status;
    throw error;
  }
  return data;
}
function notify(message){$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(notify.timer);notify.timer=setTimeout(()=>$('#toast').hidden=true,5000);}
function showError(message){$('#global-error').textContent=message;$('#global-error').hidden=!message;}
function taskPath(id,suffix=''){return `/api/tasks/${encodeURIComponent(id)}${suffix}`;}
function safeURL(url){if(!url)return null;try{const u=new URL(url || '',location.origin);return ['http:','https:'].includes(u.protocol)?u.href:null;}catch{return null;}}
function updateAddress(params = {}, replace = false) {
  const search = new URLSearchParams(params).toString();
  const url = location.pathname + (search ? '?' + search : '');
  if (url === location.pathname + location.search) return;
  const current = new URLSearchParams(location.search);
  const fromList = current.get('view') === 'tasks' && !current.has('create');
  const taskList = params.task && (fromList ? current.toString() : history.state?.taskList);
  const entry = taskList ? {taskList} : null;
  if (replace) history.replaceState(entry, '', url);
  else history.pushState(entry, '', url);
}
function focusHeading(selector, preventScroll = true) {
  const heading = $(selector);
  if (!heading) return;
  heading.tabIndex = -1;
  heading.focus({preventScroll});
}
function openTask(id, tab = 'internals') {
  updateAddress({task:id, ...(tab !== 'internals' ? {tab} : {})});
  setView('tasks');
  return selectTask(id, tab, true);
}
function previewURL(task) {
  return safeURL(latestEnvironment(task, deployment => safeURL(deployment.url))?.url);
}
function isE2B(task) {
  return task.agent_runtime === 'e2b' || task.agent?.name === 'E2B' || task.validation?.runtime === 'e2b';
}
function sandboxName(task) {
  if (task.agent_runtime === 'kata-clh' || task.validation?.runtime === 'kata-clh') return 'Kata';
  return isE2B(task) ? 'Архивная песочница' : null;
}
function roleStatus(task, role) {
  const status = role?.status;
  if (status === 'running' && sandboxName(task) && !role.sandbox_id) return 'queued';
  return Object.hasOwn(roleLabels, status) ? status : 'queued';
}
function checkClass(status) {
  return ['queued','running','passed','failed'].includes(status) ? status : '';
}
function operatorError(message) {
  if (message === 'Invalid reviewer issue') return 'Агент ревью вернул замечание, которое не прошло проверку формата.';
  if (message === 'Invalid role response JSON') return 'Агент вернул результат в неверном формате.';
  if (message === 'Invalid app API contract') return 'Агент описал требования в неверном формате.';
  const review = /^Swarm review found (\d+) material issue\(s\)$/.exec(message);
  return review ? `Проверяющий нашёл замечания к коду (${review[1]}).` : message;
}
function isTaskActive(task) {
  return activeStatuses.includes(task.status) || task.parallel_checks?.status === 'running';
}
function taskStatusMatches(task, filter) {
  if (filter === 'all') return true;
  if (filter === 'active') return isTaskActive(task);
  const stage = pipeline.find(item => item.filter === filter);
  return stage ? stage.statuses.includes(task.status) : task.status === filter;
}
function deployedLabel(environment) {
  return {development:'Работает в разработке', staging:'Работает на стенде', production:'Работает в рабочей среде'}[environment];
}
function taskRows(tasks, empty) {
  const titleCounts = new Map();
  for (const task of state.tasks) titleCounts.set(task.title, (titleCounts.get(task.title) || 0) + 1);
  return tasks.length ? tasks.map(task => {
    const release = latestEnvironment(task);
    const duplicate = titleCounts.get(task.title) > 1;
    const context = [duplicate ? 'ID ' + task.id : task.repository_selection?.name || task.slug, release && envNames[release.environment]].filter(Boolean);
    const status = task.status === 'running' && release ? deployedLabel(release.environment) : labels[task.status] || task.status;
    const name = ['Открыть задачу ' + task.title, duplicate && 'ID ' + task.id, status].filter(Boolean).join(', ');
    return `
    <button type="button" class="task-row${task.id === state.selected ? ' selected' : ''}"
        data-task="${esc(task.id)}" aria-label="${esc(name)}">
      <span class="task-description">
        <strong class="task-title">${esc(task.title)}</strong>
        <span class="task-meta">${esc(context.join(' · '))}</span>
      </span>
      ${badge(task.status, status)}
      <time class="task-meta" datetime="${esc(task.updated_at)}">${esc(date(task.updated_at))}</time>
    </button>`;
  }).join('') : `<p class="empty">${empty}</p>`;
}
function updateMarkup(element, html) {
  if (element.dataset.snapshot === html) return;
  const focused = document.activeElement;
  const identity = ['data-task','data-task-filter','data-task-environment','data-settings-target'].find(key =>
    element.contains(focused) && focused.hasAttribute(key));
  const value = identity && focused.getAttribute(identity);
  const previousScroll = element.querySelector('.operator-queue')?.scrollTop;
  element.dataset.snapshot = html;
  element.innerHTML = html;
  const queue = element.querySelector('.operator-queue');
  if (queue && previousScroll !== undefined) queue.scrollTop = previousScroll;
  if (!identity) return;
  const replacement = Array.from(element.querySelectorAll(`[${identity}]`)).find(item => !item.disabled &&
    item.getAttribute(identity) === value);
  if (!replacement) {
    const fallback = {'operator-active':'#active-heading', 'operator-queue':'#next-heading'}[element.id];
    if (fallback) focusHeading(fallback, false);
    return;
  }
  replacement.focus({preventScroll:true});
  if (queue) {
    const list = queue.getBoundingClientRect();
    const target = replacement.getBoundingClientRect();
    queue.scrollTop += Math.min(0, target.top - list.top) + Math.max(0, target.bottom - list.bottom);
  }
}
function focusReturningTask() {
  const id = state.focusListTask;
  if (!id || state.tasksFresh !== true) return;
  state.focusListTask = null;
  if (state.view === 'tasks' && !state.selected && document.activeElement === $('#tasks-heading')) {
    $('#task-list [data-task="' + CSS.escape(id) + '"]')?.focus();
  }
}
function renderTasks() {
  const query = $('#search').value.trim().toLowerCase();
  const filter = $('#filter').value;
  const environment = $('#environment-filter').value;
  const matches = state.tasks.filter(task => taskStatusMatches(task, filter) &&
    (environment === 'all' || task.deployments?.some(item => item.environment === environment && item.status === 'running')) &&
    [task.title, task.slug, task.id, task.repository_selection?.name].join(' ').toLowerCase().includes(query));
  $('#task-count').textContent = state.tasksFresh === true ? matches.length : '—';
  updateMarkup($('#task-list'), state.tasksFresh === true ? taskRows(matches, state.tasks.length ?
    'Нет задач по выбранным условиям.' : 'Задач пока нет.') :
    `<p class="empty">${state.tasksFresh === null ? 'Загружаем задачи…' : 'Список задач недоступен. Обновите данные.'}</p>`);
  focusReturningTask();
}
function renderOverview() {
  const freshness = $('#task-freshness');
  freshness.classList.toggle('stale', state.tasksFresh === false);
  freshness.textContent = state.tasksFresh === false ? 'Список задач устарел' : state.tasksUpdatedAt ?
    'Данные на ' + date(state.tasksUpdatedAt, true) : 'Загружаем задачи';
  updateMarkup($('#pipeline-lanes'), pipeline.map(({filter,label,compact}) => {
    const count = state.tasksFresh === true ? state.tasks.filter(task => taskStatusMatches(task,filter)).length : '—';
    return `<li><button type="button" class="pipeline-lane ${filter}" data-task-filter="${filter}"
      aria-label="${label} ${count}" ${state.tasksFresh === true?'':'disabled'}>
      <span class="pipeline-node" aria-hidden="true"></span><span class="pipeline-label" aria-hidden="true">${compact ?
        `<span class="pipeline-full">${label}</span><span class="pipeline-compact">${compact}</span>` : label}</span><strong>${count}</strong>
</button></li>`;
  }).join(''));
  const recent = [...state.tasks].sort((a,b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  renderSystems();
  renderActiveTasks(recent);
  const featured = recent.find(t => t.autopilot && isTaskActive(t)) || recent.find(t => t.autopilot && t.status !== 'failed')
    || recent.find(t => t.execution_mode === 'swarm' && isTaskActive(t));
  updateMarkup($('#overview-pdlc'), featured ? renderPDLC(featured, true) : '');
  renderOperatorQueue(recent);
  renderRelease(recent);
  renderActivity(recent);
}
function kataConfigured(status = state.status) {
  return status?.kata?.configured === true;
}
const CONSOLE_URL = 'https://console.platform.localhost:18443';
const OPENHANDS_URL = 'http://127.0.0.1:8791';
function conversationLink(role) {
  const id = role?.conversation_id;
  return /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id ?? '') ? OPENHANDS_URL + '/conversations/' + id : null;
}
function choreoLink(kind, name, suffix = '') {
  return name ? `${CONSOLE_URL}/catalog/default/${kind}/${encodeURIComponent(name)}${suffix}` : null;
}
function systemLink(url, label, className = 'system-link') {
  return url ? `<a class="${className}" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : '';
}
function renderSystems() {
  const host = $('#overview-systems');
  if (!host) return;
  const status = state.status;
  const choreo = status?.deployment?.available === true;
  const kata = status?.kata;
  const qwen = modelStatus('qwen4');
  const tile = (id, name, role, ready, detail, links) => `<article class="system-tile ${ready === true ? 'ready' : ready === false ? 'down' : ''}" aria-labelledby="system-${id}">
      <header><h3 id="system-${id}">${name}</h3>${ready == null ? '' : badge(ready ? 'ready' : 'error', ready ? 'Работает' : 'Недоступна')}</header>
      <p class="system-role">${role}</p>
      <p class="system-detail">${detail}</p>
      <div class="system-actions">${links}</div>
    </article>`;
  updateMarkup(host, `
    <div class="systems-head"><h2>Системы</h2></div>
    <ol class="systems-flow">
      <li>${tile('model', 'Qwen4', 'Генерация кода', qwen.ready, 'Локальная модель Qwen4 в OpenHands.', '')}</li>
      <li>${tile('kata', 'Kata', 'Песочницы агентов и проверка запуска', kata?.available, esc(kata?.detail || 'Ожидаем данные пула песочниц.'), '')}</li>
      <li>${tile('openchoreo', 'OpenChoreo', 'Платформа выпуска', choreo, 'Проект software-factory, среды разработки, стенда и рабочая.',
        systemLink(choreoLink('system', 'software-factory'), 'Проект', 'button outline') + systemLink(CONSOLE_URL + '/', 'Консоль', 'button outline'))}</li>
      <li>${tile('openhands', 'OpenHands', 'Агентная среда разработки', status?.openhands?.available ?? null, 'Профили агентов, разговоры и события выполнения ролей.',
        systemLink(OPENHANDS_URL + '/', 'Открыть', 'button outline'))}</li>
    </ol>`);
}
function modelStatus(provider) {
  const model = provider === 'qwen4' ? state.status?.qwen4_model : provider === 'openai' ? state.status?.openai_model : provider === 'codex' ? state.status?.codex_model : state.status?.model;
  return {name:model?.name, ready:provider === 'openai' ? model?.connected === true : model?.available === true};
}
function modelLabel(provider) {
  const name = modelStatus(provider).name;
  return [{openai:'OpenAI', codex:'Codex', qwen4:'Qwen4'}[provider] || 'Ollama', name].filter(Boolean).join(' · ');
}
function availability(ready, label, availableData = !!state.status) {
  return availableData ? badge(ready ? 'ready' : 'unavailable', label) : badge('unknown', 'Нет данных');
}
function renderReadiness() {
  const status = state.status;
  const ready = kataConfigured();
  const model = modelStatus('qwen4');
  const releases = status?.deployment?.available === true;
  updateMarkup($('#overview-readiness'), [
    ['Kata', 'settings-kata', availability(ready, ready ? 'Пул настроен' : 'Проверить Kata')],
    ['Qwen4', 'settings-qwen4', availability(model.ready, model.ready ? 'Модель доступна' : 'Модель недоступна')],
    ['OpenChoreo', 'settings-release', availability(releases, releases ? 'Выпуск доступен' : 'Выпуск недоступен')]
  ].map(([label, target, indicator]) => `<li><button type="button" data-open-systems data-settings-target="${target}">
    <strong>${label}</strong>${indicator}</button></li>`).join(''));
}
function renderServices() {
  const status = state.status;
  const kata = status?.kata;
  const local = modelStatus('ollama');
  const qwen = modelStatus('qwen4');
  const openai = modelStatus('openai');
  const releases = status?.deployment?.available === true;
  const component = name => status?.components?.find(item => item.name === name);
  const card = (id, title, indicator, content) => `<article id="${id}" class="service-card">
    <div class="service-card-header"><h3 tabindex="-1">${esc(title)}</h3>${indicator}</div>${content}</article>`;
  const cards = [
    card('settings-kata', 'Kata Agent Sandbox', availability(kata?.available, kata?.available ? 'Готова' : kataConfigured() ? 'Ожидание песочницы' : 'Проверить Kata', kata?.available != null), `
      <p>${esc(kata?.detail || 'Проверьте пул application-check в Kubernetes.')}</p>
      <p>Пул <code>application-check</code> · пространство <code>vinzavod-validation</code></p>`),
    card('settings-qwen4', 'Qwen4 · OpenHands', availability(qwen.ready, qwen.ready ? 'Доступна' : 'Недоступна', !!status?.qwen4_model), `
      <p>Локальная модель для запуска задач. Профиль Qwen-4 · контекст 128K.</p>
      ${systemLink(OPENHANDS_URL + '/settings/agents', 'Профили агентов OpenHands', 'button outline')}`),
    card('settings-ollama', 'Ollama', availability(local.ready, local.ready ? 'Доступна' : 'Недоступна'), `
      <p>${esc(modelLabel('ollama'))}</p>
      ${status && !local.ready ? '<p>Запустите Ollama на Fedora и проверьте, что нужная модель загружена.</p>' : ''}`),
    card('settings-openai', 'OpenAI', state.status ? badge(openai.ready ? 'ready' : 'unconfigured', openai.ready ? 'Ключ настроен' : 'Не подключено') : badge('unknown', 'Нет данных'), `
      <p>${openai.name ? esc(openai.name) + ' · ' : ''}Дополнительная модель.</p>
      <p>${openai.ready ? 'API-ключ найден на сервере.' : 'Администратор задаёт <code>OPENAI_API_KEY</code> в окружении службы фабрики.'}</p>`),
    card('settings-release', 'OpenChoreo', availability(releases, releases ? 'Выпуск доступен' : 'Недоступен'), `
      <p>${releases ? 'Выпускает приложения в разработку, на стенд и в рабочую среду.' :
        status ? 'Проверьте доступ к кластеру и готовность узлов OpenChoreo.' : 'Обновите данные, чтобы проверить доступ к выпуску.'}</p>
      ${!releases && (status?.deployment?.detail || component('OpenChoreo')?.detail) ? `<p>${esc(status?.deployment?.detail || component('OpenChoreo')?.detail)}</p>` : ''}
      <a class="button outline" href="https://console.platform.localhost:18443/" target="_blank" rel="noopener noreferrer">Открыть OpenChoreo</a>`),
  ];
  updateMarkup($('#services'), cards.filter(Boolean).join(''));
  const order = Object.keys(envNames);
  const environments = [...(state.infra?.environments || [])].sort((a, b) => order.indexOf(a.name) - order.indexOf(b.name)).map(env => {
    const applications = env.workloads || [];
    const ready = applications.filter(item => item.ready).length;
    return `<article class="service-card">
      <h3>${esc(envNames[env.name] || env.name)}</h3>
      <p>${applications.length ? `Готово ${ready} из ${applications.length}` : 'Нет рабочих нагрузок'}</p>
      ${applications.length ? `<details class="service-detail"><summary>Рабочие нагрузки</summary>
        ${applications.map(item => `<div class="workload"><strong>${esc(item.display_name || item.component || item.name)}</strong>
          <span>${item.ready ? 'Готова' : 'Не готова'}</span></div>`).join('')}
      </details>` : ''}
    </article>`;
  });
  updateMarkup($('#service-environments'), environments.join('') || '<p class="subtle">Нет данных о средах.</p>');
}
function renderOverviewEnvironments(infraError = false) {
  const environments = state.infra?.environments;
  updateMarkup($('#overview-environments'), Object.entries(envNames).map(([name,label]) => {
    const workloads = infraError ? null : environments?.find(env => env.name === name)?.workloads;
    const ready = workloads?.filter(workload => workload.ready).length;
    const status = !workloads?.length ? 'unknown' : ready === workloads.length ? 'ready' : 'degraded';
    const detail = workloads?.length ? `${ready} / ${workloads.length} готово` : workloads ? 'Нет нагрузок' : 'Нет данных';
    const action = state.tasksFresh === true ?
      `data-task-environment="${name}" title="Показать работающие выпуски в этой среде"` :
      'data-open-systems data-settings-target="environment-settings-heading"';
    return `<li><button type="button" ${action}><span><span class="environment-dot ${status}" aria-hidden="true"></span>${esc(label)}</span>
      <span title="Готовность рабочих нагрузок">${detail}</span></button></li>`;
  }).join(''));
}
function renderWorkspace() {
  const {view, selected} = state;
  const creating = !$('#create-panel').hidden;
  $('#workspace-heading').hidden = !['overview','tasks'].includes(view);
  $('#workspace-title').textContent = view === 'tasks' ? 'Задачи' : 'Контрольный центр';
  $('#overview-content').hidden = creating || view !== 'overview';
  $('#tasks-section').hidden = creating || !!selected || view !== 'tasks';
  $('#detail-section').hidden = creating || !selected || view !== 'tasks';
}
function setView(view) {
  state.view = view;
  document.querySelectorAll('[data-view]').forEach(button => {
    const active = button.dataset.view === view;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  showCreateForm(false);
  $('#section-heading').hidden = view !== 'services';
  $('#repositories-section').hidden = view !== 'repositories';
  $('#services-section').hidden = view !== 'services';
  $('#guide-section').hidden = view !== 'guide';
  $('#substrate-checks').hidden = view !== 'services' ||
    new URLSearchParams(location.search).get('system') !== 'substrate';
  renderSubstrateChecks();
  window.scrollTo({top:0, behavior:'instant'});
}
async function selectTask(id, tab = 'internals', focus = false) {
  id = String(id);
  const version = ++state.taskVersion;
  Object.assign(state, {
    selected:id, task:null, stage:null, file:null, filesKey:null, diffKey:null,
    checkIndex:1, draftProvider:null, draftDatabase:null, draftAutopilot:null, taskLoading:true, taskFresh:null, actionError:null, tab
  });
  renderTaskAlerts();
  renderWorkspace();
  $('#task-detail').innerHTML = '<div class="empty">Загружаем задачу…</div>';
  renderTasks();
  try {
    const task = await api(taskPath(id));
    if (state.taskVersion !== version) return;
    state.taskLoading = false;
    state.task = task;
    state.taskFresh = true;
    state.files = task.files || [];
    renderDetail();
    if (tab === 'code') void loadFiles();
    if (state.taskVersion !== version || state.view !== 'tasks') return;
    const panel = tab !== 'internals' && $('#tab-content');
    if (focus || panel) focusHeading(panel ? '#tab-content' : '#task-detail .detail-header h2');
    (panel || $('#detail-section')).scrollIntoView({
      behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block:'start'
    });
  } catch (error) {
    if (state.taskVersion === version) {
      state.taskFresh = false;
      $('#task-detail').innerHTML = `<div class="alert" role="alert">${esc(error.message)}</div>`;
    }
  } finally {
    if (state.taskVersion === version) state.taskLoading = false;
  }
}
async function loadFiles() {
  if (!state.task) return;
  const id = state.selected;
  const version = state.taskVersion;
  const updatedAt = state.task.updated_at;
  const key = `${id}:${updatedAt}`;
  if (state.filesKey === key) return;
  const isCurrent = () => version === state.taskVersion && state.task?.updated_at === updatedAt;
  try {
    const result = await api(taskPath(id,'/files'));
    if (!isCurrent()) return;
    const files = result.files || [];
    const changed = JSON.stringify(files) !== JSON.stringify(state.files);
    state.files = files;
    state.filesKey = key;
    if (state.tab === 'code' && (changed || $('#tab-content [data-action="retry-files"]'))) renderPanel();
  } catch (error) {
    if (isCurrent() && state.tab === 'code') {
      $('#tab-content').innerHTML = `<div class="alert" role="alert">Не удалось загрузить файлы: ${esc(error.message)}
        <button class="button" data-action="retry-files">Повторить</button></div>`;
    }
  }
}
const previousEnvironment = {staging:'development', production:'staging'};
function sequentialRelease(task) {
  return Boolean(sandboxName(task)) || task.execution_mode === 'swarm';
}
function latestEnvironment(task, matches = () => true) {
  const order = Object.keys(envNames).reverse();
  return order.map(environment => task.deployments?.find(deployment =>
    deployment.environment === environment && deployment.status === 'running' && matches(deployment))).find(Boolean);
}
function deploymentBlocker(task, environment) {
  if (state.selected === task.id && state.taskFresh === false) return 'Обновите состояние задачи перед выпуском.';
  if (state.busy || isTaskActive(task)) return 'Дождитесь завершения текущего этапа.';
  if (!task.approved_at) return 'Сначала одобрите код и дождитесь сборки.';
  if (!task.image) return 'Нужен собранный образ приложения.';
  if (!['running','failed'].includes(task.status)) return 'Дождитесь готовности выпуска.';
  if (!state.status) return 'Обновите данные, чтобы проверить OpenChoreo.';
  if (state.status.deployment?.available !== true) return 'Для выпуска нужен доступный OpenChoreo.';
  const prior = previousEnvironment[environment];
  if (prior && sequentialRelease(task)) {
    if (task.deployment_errors?.[prior]) return `Повторите выпуск в среде «${envNames[prior]}» и дождитесь успешных проверок.`;
    const verified = task.deployments?.some(item =>
      item.environment === prior && item.status === 'running' && item.tests_passed === true);
    if (!verified) {
      return `Дождитесь успешных проверок в среде «${envNames[prior]}».`;
    }
  }
  return '';
}

function repositoryMeta(task) {
  const source = task.repository_selection;
  if (!source) return '';
  return `<p class="repository-meta">GitHub · stasgrid/${esc(source.name)} · ${esc(source.branch)} · ${esc(source.sha.slice(0,12))}</p>`;
}

function startBlocker(provider) {
  if (!state.status) return 'Обновите данные, чтобы проверить готовность фабрики.';
  if (!kataConfigured()) return 'Проверьте доступность пула песочниц Kata.';
  if (!modelStatus(provider).ready) {
    if (provider === 'openai') return 'Настройте API-ключ OpenAI на сервере или выберите Ollama.';
    if (provider === 'qwen4') return 'Проверьте локальный инференс Qwen4 и профиль в OpenHands.';
    if (provider === 'codex') return 'Установите и авторизуйте Codex CLI на сервере фабрики или выберите Ollama.';
    return modelStatus('openai').ready ? 'Запустите Ollama и проверьте модель на Fedora или выберите OpenAI.' :
      'Запустите Ollama и проверьте модель на Fedora.';
  }
  return '';
}
function roleFlowNote(provider) {
  if (provider === 'openai' || provider === 'codex') return 'Сервер и интерфейс готовятся параллельно.';
  if (provider === 'ollama' || provider === 'qwen4') return 'Сервер и интерфейс готовятся отдельно. Локальная модель обрабатывает запросы по очереди.';
  return 'Сервер и интерфейс готовятся в отдельных песочницах.';
}
function taskNavigation(id) {
  return `<nav class="task-navigation" aria-label="Навигация по задаче">
    <button class="task-back" data-action="close">К списку задач</button>
    <a class="task-live" href="/control-center?task=${encodeURIComponent(id)}">Ход задачи →</a>
  </nav>`;
}
function renderDraft(task) {
  const provider = state.draftProvider || task.model_provider || 'qwen4';
  const blocker = state.taskFresh === false ? 'Обновите состояние задачи перед запуском.' : startBlocker(provider);
  const openai = modelStatus('openai');
  const settings = !kataConfigured() ? 'settings-kata' : provider === 'qwen4' ? 'settings-qwen4' : provider === 'openai' ? 'settings-openai' : provider === 'codex' ? 'connections-heading' : 'settings-ollama';
  $('#task-detail').innerHTML = `
    <article class="detail-card">
    ${taskNavigation(task.id)}
      <div class="detail-header"><div><h2 id="task-heading" tabindex="-1">${esc(task.title)}</h2></div><div class="detail-actions">${badge('draft')}</div></div>
      ${repositoryMeta(task)}
      <p class="detail-prompt">${esc(task.prompt)}</p>
      <section class="team-picker" aria-labelledby="team-title">
        <h3 id="team-title">Запустите команду</h3>
        <ol class="team-route" aria-label="Порядок работы команды">
          <li>Архитектор</li><li>Сервер и интерфейс</li><li>Проверяющий</li><li>DevOps-агент</li>
        </ol>
        <p class="subtle">${roleFlowNote(provider)}</p>
        <div class="draft-model">
          <label for="model-provider">Модель</label>
          <select id="model-provider" name="model_provider" aria-describedby="model-hint">
            <option value="qwen4" ${provider==='qwen4'?'selected':''} ${modelStatus('qwen4').ready?'':'disabled'}>${esc(modelLabel('qwen4'))}</option>
            <option value="codex" ${provider==='codex'?'selected':''} ${modelStatus('codex').ready?'':'disabled'}>${esc(modelLabel('codex'))}</option>
            <option value="ollama" ${provider==='ollama'?'selected':''}>${esc(modelLabel('ollama'))}</option>
            <option value="openai" ${provider==='openai'?'selected':''} ${openai.ready?'':'disabled'}>${esc(modelLabel('openai'))}${openai.ready?'':' · требуется API-ключ'}</option>
          </select>
          <p id="model-hint" class="subtle" ${['openai','codex'].includes(provider)?'':'hidden'}>Описание задачи будет отправлено в OpenAI.</p>
        </div>
        <label class="database-option autopilot-option"><input id="use-autopilot" type="checkbox" ${(state.draftAutopilot ?? true)?'checked':''}>
          <span><strong>Автопилот до production</strong><small>DevOps-агент одобрит сборку и выпустит релиз в среды разработки, стенда и рабочую.</small></span>
        </label>
        <label class="database-option"><input id="use-postgres" type="checkbox" ${(state.draftDatabase ?? (task.database === 'postgres'))?'checked':''}>
          <span><strong>PostgreSQL</strong><small>Постоянное хранилище приложения.</small></span>
        </label>
        <div class="start-actions">
          <button class="button primary" data-action="start" ${blocker||state.busy?'disabled':''} ${blocker?'aria-describedby="start-blocker"':''}>Запустить разработку</button>
          ${blocker && state.status ? `<button class="button outline" data-open-systems data-settings-target="${settings}">${settings==='settings-kata'?'Проверить Kata':'Открыть настройки'}</button>` : ''}
        </div>
        ${blocker ? `<p id="start-blocker" class="blocker" role="status">${blocker}</p>` : ''}
      </section>
    </article>`;
}

function teamSize(task) {
  return task.autopilot || task.swarm?.some(r => r.id === 'devops') ? 5 : 4;
}
function autopilotSteps(task, goTo) {
  if (!task.autopilot) return {};
  return {
    building:{title:'Идёт сборка',text:'DevOps-агент одобрил код, идёт сборка образа.',actions:goTo('logs','Открыть журнал')},
    deploying:{title:'Идёт выпуск',text:'DevOps-агент проверяет среду и продвигает релиз.',actions:goTo('deploy','Следить за выпуском')}
  };
}
function duration(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—';
  const s = Math.round(ms / 1000), m = Math.floor(s / 60), h = Math.floor(m / 60);
  return h ? `${h} ч ${m % 60} мин` : m ? `${m} мин ${String(s % 60).padStart(2,'0')} с` : `${s} с`;
}
function pdlcNodes(task) {
  const role = id => (task.swarm || []).find(r => r.id === id);
  const roleState = id => roleStatus(task, role(id));
  const roleSystem = id => {
    const link = conversationLink(role(id));
    return link ? {system:'OpenHands',link} : {system:sandbox};
  };
  const deployment = env => (task.deployments || []).find(d => d.environment === env);
  const failed = task.status === 'failed';
  const reviewer = roleState('reviewer');
  const validation = task.validation || {};
  const sandbox = sandboxName(task) || 'Песочница';
  const sandboxCheck = validation.ok === true ? 'done' : validation.ok === false || (reviewer === 'done' && failed) ? 'failed'
    : reviewer === 'done' && task.status === 'generating' ? 'running' : 'queued';
  const devops = role('devops');
  const approvedBy = task.approved_by === 'devops-agent' ? 'DevOps-агент' : task.approved_at ? 'Оператор' : null;
  const gate = task.approved_at ? 'done' : task.status === 'review' ? 'waiting'
    : devops?.status === 'failed' && !task.image ? 'failed' : devops?.status === 'running' ? 'running' : 'queued';
  const build = task.image ? 'done' : task.status === 'building' ? 'running'
    : failed && task.approved_at && !task.image ? 'failed' : 'queued';
  const env = name => {
    const d = deployment(name);
    if (d?.status === 'running') return 'done';
    if (task.deployment_errors?.[name]) return 'failed';
    const order = ['development','staging','production'];
    const previous = order[order.indexOf(name) - 1];
    const prevDone = !previous || deployment(previous)?.status === 'running';
    if (task.status === 'deploying' && prevDone) return 'running';
    if (name === 'development' && task.status === 'building') return 'queued';
    if (devops?.status === 'running' && prevDone && task.image && name !== 'development') return 'running';
    if (devops?.status === 'failed' && prevDone && task.image) return 'held';
    return 'queued';
  };
  return [
    {id:'brief', name:'Задача', hint:'Текст задачи', status:'done', tab:'internals', system:'Фабрика'},
    {id:'analyst', name:'Архитектор', hint:'API-контракт', status:roleState('analyst'), tab:'internals', agent:true, ...roleSystem('analyst')},
    {id:'server', name:'Сервер', hint:'app.py', status:roleState('server'), tab:'code', agent:true, ...roleSystem('server')},
    {id:'ui', name:'Интерфейс', hint:'index.html', status:roleState('ui'), tab:'code', agent:true, ...roleSystem('ui')},
    {id:'reviewer', name:'Ревьюер', hint:'Ревью кода', status:reviewer, tab:'diff', agent:true, ...roleSystem('reviewer')},
    {id:'sandbox', name:'Проверка · ' + sandbox, hint:validation.health_status ? `/health: ${validation.health_status}` : 'Запуск приложения', status:sandboxCheck, tab:'checks', system:sandbox},
    {id:'gate', name:'Одобрение', hint:approvedBy || (task.autopilot ? 'DevOps-агент' : 'Оператор'), status:gate, tab:'internals', agent:!!task.autopilot, system:'Фабрика'},
    {id:'build', name:'Сборка', hint:'Образ OCI', status:build, tab:'logs', system:'Docker'},
    {id:'development', name:envNames.development, hint:'OpenChoreo', status:env('development'), tab:'deploy', env:true, system:'OpenChoreo', link:deployment('development') ? choreoLink('component', task.component, '/environments/release/development') : null},
    {id:'staging', name:envNames.staging, hint:'OpenChoreo', status:env('staging'), tab:'deploy', env:true, system:'OpenChoreo', link:deployment('staging') ? choreoLink('component', task.component, '/environments/release/staging') : null},
    {id:'production', name:envNames.production, hint:'OpenChoreo', status:env('production'), tab:'deploy', env:true, system:'OpenChoreo', link:deployment('production') ? choreoLink('component', task.component, '/environments/release/production') : null},
  ];
}
const pdlcLabels = {queued:'Ожидает', running:'В работе', done:'Готово', failed:'Ошибка', waiting:'Ждёт решения', held:'Остановлено'};
function renderPDLC(task, overview = false) {
  const nodes = pdlcNodes(task);
  const done = nodes.filter(n => n.status === 'done').length;
  const progress = Math.round(done / nodes.length * 100);
  const start = Date.parse(task.created_at);
  const finished = nodes.at(-1).status === 'done';
  const end = finished ? Date.parse((task.devops || []).at(-1)?.time || task.updated_at) : Date.now();
  const sandboxes = new Set([...(task.swarm || []).map(r => r.sandbox_id), task.validation?.sandbox_id].filter(Boolean)).size;
  const live = (task.deployments || []).filter(d => d.status === 'running').length;
  const humans = task.manual_actions ?? (task.approved_by === 'devops-agent' ? 0 : (task.approved_at ? 1 : 0) + Math.max(0, live - 1));
  const releaseIds = [...new Set((task.deployments || []).map(d => d.release).filter(Boolean))];
  const decisions = task.devops || [];
  const active = nodes.find(n => ['running','waiting'].includes(n.status));
  const node = n => `<li class="pdlc-node ${n.status} ${n.agent?'agent':''} ${n.env?'env':''}" ${n.status==='running'?'aria-current="step"':''}><div class="pdlc-card">
      <button type="button" ${overview ? `data-task="${esc(task.id)}" data-task-tab="${n.tab}"` : `data-tab="${n.tab}"`} aria-label="${esc(n.name)}: ${pdlcLabels[n.status]}">
        <span class="pdlc-dot" aria-hidden="true">${n.status==='done'?'✓':n.status==='failed'?'!':n.status==='held'?'II':n.agent?'AI':''}</span>
        <strong>${esc(n.name)}</strong>
        <small>${esc(n.hint)}</small>
        <em>${pdlcLabels[n.status]}</em>
      </button>
      <span class="pdlc-system">${n.link ? `<a href="${esc(n.link)}" target="_blank" rel="noopener noreferrer" aria-label="Открыть «${esc(n.name)}» в ${esc(n.system)}">${esc(n.system)}</a>` : esc(n.system || '')}</span></div></li>`;
  const repairs = (task.self_heal || []).length;
  if (repairs) nodes.find(n => n.id === 'sandbox').hint = `Исправлений: ${repairs}`;
  const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
  const items = ids => ids.map(id => node(byId[id])).join('');
  const parallelDone = byId.server.status === 'done' && byId.ui.status === 'done';
  const lane = (title, html) => `<div class="pdlc-lane">
      <div class="pdlc-lane-title"><span>${title}</span></div>
      <ol class="pdlc-track">${html}</ol></div>`;
  const development = items(['brief','analyst']) +
    `<li class="pdlc-parallel ${parallelDone?'done':''}"><ol>${items(['server','ui'])}</ol></li>` + items(['reviewer','sandbox']);
  const release = items(['gate','build','development','staging','production']);
  return `<section class="pdlc ${finished?'finished':''}" aria-labelledby="pdlc-heading">
    <header class="pdlc-head">
      <div>
        ${overview ? `<p class="pdlc-task">${esc(task.title)}</p>` : ''}
        <h3 id="pdlc-heading">${finished ? 'Выпущено в рабочую среду' : active ? `Этап: ${esc(active.name)}` : task.status === 'failed' ? 'Конвейер остановлен' : 'Конвейер готовится'}</h3>
      </div>
      ${overview ? `<button class="button primary pdlc-open" type="button" data-task="${esc(task.id)}">Открыть задачу</button>` : ''}
      <div class="pdlc-progress" role="img" aria-label="Пройдено ${progress}% конвейера">
        <span>${progress}<small>%</small></span>
        <i aria-hidden="true">${nodes.map(n => `<b class="${n.status}"></b>`).join('')}</i>
      </div>
    </header>
    ${lane('Разработка', development)}
    ${lane('Выпуск в OpenChoreo', release)}
    <dl class="pdlc-metrics">
      <div><dt>Длительность</dt><dd data-pdlc-clock="${Number.isFinite(start)?start:''}" data-pdlc-end="${finished?end:''}">${duration(end - start)}</dd></div>
      <div><dt>Роли</dt><dd>${(task.swarm || []).filter(r => r.status === 'done').length}<small> / ${teamSize(task)}</small></dd></div>
      <div><dt>Песочницы</dt><dd>${sandboxes}</dd></div>
      <div class="${humans===0&&task.approved_at?'zero':''}"><dt>Ручных шагов</dt><dd>${humans}</dd></div>
      <div><dt>Среды</dt><dd>${live}<small> / 3</small></dd></div>
      <div><dt>Релиз</dt><dd class="mono">${releaseIds.length ? esc(releaseIds[0].split('-').slice(-1)[0]) + (releaseIds.length===1 && live>1 ? '<small> во всех средах</small>' : '') : '—'}</dd></div>
    </dl>
    ${decisions.length ? `<div class="pdlc-decisions" aria-label="Решения DevOps-агента">
      <h4>Решения DevOps-агента</h4>
      <ol>${decisions.map(d => {
        const e = d.evidence || {};
        const chips = [
          e.release_binding_ready != null && ['ReleaseBinding готов', e.release_binding_ready],
          e.pods_ready != null && [`Готовых подов: ${e.pods_ready}`, e.pods_ready > 0],
          e.pod_restarts != null && [`Перезапусков: ${e.pod_restarts}`, e.pod_restarts < 3],
          e.live_health != null && [`/health: ${e.live_health}`, e.live_health === 200],
          e.tests_passed != null && ['Проверки среды', e.tests_passed],
        ].filter(Boolean);
        return `<li class="decision ${esc(d.decision)}">
          <div class="decision-head"><strong>${esc(d.step)}</strong>
            <span class="decision-verdict">${{approve:'Одобрено',promote:'Выпуск',hold:'Остановлено',done:'Готово'}[d.decision] || esc(d.decision)}</span>
            <small>${d.by === 'model' ? 'решение модели' : 'политика выпуска'} · ${esc(date(d.time,true))}</small></div>
          <p>${esc(d.reason || '')}</p>
          ${chips.length ? `<ul class="evidence">${chips.map(([label, ok]) => `<li class="${ok?'ok':'bad'}">${esc(label)}</li>`).join('')}</ul>` : ''}
        </li>`;
      }).join('')}</ol></div>` : ''}
  </section>`;
}
function tickPDLC() {
  for (const el of document.querySelectorAll('[data-pdlc-clock]')) {
    const start = Number(el.dataset.pdlcClock);
    if (!start || el.dataset.pdlcEnd) continue;
    el.textContent = duration(Date.now() - start);
  }
}
setInterval(tickPDLC, 1000);
function renderTeam(task) {
  const roles = task.swarm || [];
  const finished = roles.filter(role => role.status === 'done').length;
  const team = sandboxName(task) ? (isE2B(task) ? 'Команда' : 'Команда Kata') : task.agent?.name === 'OpenHands' ? 'Команда OpenHands' : 'Команда';
  const model = [task.agent?.model, task.database === 'postgres' && 'PostgreSQL'].filter(Boolean).join(' · ');
  return `
    <section class="team-board" aria-labelledby="team-heading">
      <header><div><h3 id="team-heading">${team}</h3>${model ? `<p>${esc(model)}</p>` : ''}</div>
        <strong class="team-count" aria-label="Готово ролей: ${finished} из ${teamSize(task)}">${finished}<span> / ${teamSize(task)}</span></strong></header>
      <p class="team-flow-note">${sandboxName(task) ? roleFlowNote(task.model_provider) : 'Сервер и интерфейс готовятся параллельно.'}</p>
      <div class="team-roles">${Object.entries(roleNames).filter(([id]) => id !== 'devops' || task.autopilot || roles.some(r => r.id === 'devops')).map(([id,[name,description]]) => {
        const role = roles.find(item => item.id === id);
        const status = roleStatus(task, role);
        return `<article class="team-role ${['running','done','failed'].includes(status)?status:''}">
          <div class="team-role-title"><strong>${name}</strong><span>${roleLabels[status]}</span></div>
          <p>${esc(role?.summary || description)}</p>
          ${systemLink(conversationLink(role), 'Разговор в OpenHands · ' + name)}
          ${role?.artifact ? `<code>${esc(role.artifact)}</code>` : ''}
          ${role?.sandbox_id ? `<p class="role-sandbox">Песочница <code>${esc(role.sandbox_id)}</code></p>` : ''}
          ${role?.duration_ms != null ? `<small>${(role.duration_ms/1000).toLocaleString('ru-RU',{maximumFractionDigits:1})} с</small>` : ''}
        </article>`;
      }).join('')}</div>
    </section>`;
}

function renderTaskAlerts() {
  $('#task-snapshot-alert').hidden = !state.task || state.taskFresh !== false;
  const error = $('#task-action-error');
  error.textContent = state.actionError || '';
  error.hidden = !state.actionError;
}
function renderDetail(preserveDisclosure = true) {
  renderTaskAlerts();
  const detail = $('#task-detail');
  const focused = document.activeElement;
  const moreWasOpen = preserveDisclosure && detail.querySelector('.more-tabs')?.open;
  const focusedSummary = preserveDisclosure && detail.contains(focused) && focused.matches('.more-tabs summary');
  const focusAttribute = detail.contains(focused) && ['id','data-tab','data-task-section','data-stage','data-action','data-deploy','data-file','data-check-index']
    .find(attribute => focused.hasAttribute(attribute));
  renderDetailContent();
  if (moreWasOpen && detail.querySelector('.more-tabs')) detail.querySelector('.more-tabs').open = true;
  if (focusedSummary) detail.querySelector('.more-tabs summary')?.focus({preventScroll:true});
  else if (focusAttribute) {
    const replacement = detail.querySelector(`[${focusAttribute}="${CSS.escape(focused.getAttribute(focusAttribute))}"]`);
    if (replacement && !replacement.disabled) replacement.focus({preventScroll:true});
  }
}
function taskNextAction(task) {
  const goTo = (tab, label) => state.tab === tab ? '' : `<button class="button outline" type="button" data-task-section="${tab}">${label}</button>`;
  if (task.status === 'review') {
    const waiting = task.parallel_checks?.status === 'running';
    const releaseAvailable = state.status?.deployment?.available === true;
    const blocked = waiting || !releaseAvailable || state.busy || state.taskFresh === false;
    return {title:waiting ? 'Проверки ещё идут' : 'Проверьте результат',
      text:waiting ? 'Дождитесь завершения проверок.' : !releaseAvailable ?
        'Выпуск станет доступен, когда восстановится подключение к OpenChoreo.' :
        'После одобрения приложение запустится в среде разработки.',
      actions:goTo('checks','Посмотреть проверки') +
        (task.execution_mode === 'swarm' ? `<button class="button outline" type="button" data-action="autopilot" ${blocked?'disabled':''}>Передать DevOps-агенту</button>` : '') +
        `<button class="button primary" type="button" data-action="approve" ${blocked?'disabled':''}>Одобрить и выпустить</button>`};
  }
  if (task.status === 'running' && task.autopilot && task.swarm?.some(r => r.id === 'devops' && r.status === 'running'))
    return {title:'Идёт выпуск',text:'DevOps-агент проверяет среду и продвигает релиз.',actions:goTo('deploy','Следить за выпуском')};
  if (task.status === 'running') {
    const release = latestEnvironment(task);
    const failed = failedEnvironment(task);
    const next = failed || nextEnvironment(task);
    if (next) return {title:failed ? 'Проверьте сбой выпуска' : 'Продолжите выпуск',
      text:failed ? `Последняя попытка завершилась ошибкой в среде «${envNames[failed]}».` : `Следующая среда — ${envNames[next]}.`,
      actions:goTo('deploy','Перейти к выпуску')};
    if (release) return {title:'Приложение выпущено',text:'Рабочая версия доступна по кнопке «Открыть приложение».'};
  }
  if (task.status === 'failed') {
    if (hasBuildFailure(task) && task.files?.length) {
      const blocked = !state.status?.deployment?.available || state.busy || state.taskFresh === false;
      return {title:'Повторите сборку',text:'Фабрика соберёт уже одобренный код.',
        actions:`<button class="button primary" type="button" data-action="retry" ${blocked?'disabled':''}>Повторить сборку</button>`};
    }
    return task.image ? {title:'Проверьте сбой выпуска',text:'Причина и повторный выпуск доступны в разделе «Выпуск».',actions:goTo('deploy','Перейти к выпуску')} :
      {title:'Разберите ошибку',text:'Откройте журнал задачи и посмотрите, на каком этапе остановилась работа.',actions:goTo('logs','Открыть журнал')};
  }
  return {
    queued:{title:'Задача в очереди',text:'Работа начнётся, когда освободится команда.'},
    generating:{title:'Идёт разработка',text:task.execution_mode === 'swarm' ? `Готово ролей: ${(task.swarm || []).filter(r => r.status === 'done').length} из ${teamSize(task)}.` : 'Агент готовит файлы приложения.',actions:goTo('internals','Смотреть работу')},
    building:{title:'Идёт сборка',text:'Фабрика собирает и проверяет приложение.',actions:goTo('logs','Открыть журнал')},
    deploying:{title:'Идёт выпуск',text:'Приложение станет доступно после проверок среды.',actions:goTo('deploy','Следить за выпуском')},
    ...autopilotSteps(task, goTo),
  }[task.status];
}
function renderDetailContent() {
  const t = state.task;
  if (!t) return;
  if (t.status === 'draft') return renderDraft(t);
  const stages = t.stages || [];
  const historic = !isE2B(t) && (t.agent?.name === 'OpenHands' || t.validation?.runtime === 'agent-substrate-gvisor');
  const extra = extraTabs.find(([id]) => id === state.tab);
  const preview = previewURL(t);
  const next = taskNextAction(t);
  $('#task-detail').innerHTML = `
    <article class="detail-card">
      ${taskNavigation(t.id)}
      <div class="detail-header">
        <div>
          <h2 id="task-heading" tabindex="-1">${esc(t.title)}</h2>
          ${repositoryMeta(t)}
          <div class="task-meta">Обновлено ${esc(date(t.updated_at))}</div>
        </div>
        <div class="detail-actions">
          ${badge(t.status, t.status === 'running' ? deployedLabel(latestEnvironment(t)?.environment) : undefined)}
          ${preview ? `<a class="button primary" href="${esc(preview)}" target="_blank" rel="noopener noreferrer">Открыть приложение</a>` : ''}
          ${t.files?.length && state.tab==='code' ? `<a class="button outline" href="${taskPath(t.id,'/source.zip')}">Скачать код ↓</a>` : ''}
        </div>
      </div>
      ${historic ? `<p class="historic-note">${t.id === '62bafb7b06e3' ? 'Исторический пример' : 'Историческая задача'} · ${t.validation?.runtime === 'agent-substrate-gvisor' ? 'OpenHands и Agent Substrate' : 'OpenHands'}</p>` : ''}
      ${t.error ? `<div class="alert" role="alert">${esc(operatorError(t.error))}</div>` : ''}
      ${next && !(state.tab === 'logs' && t.status === 'failed' && !next.actions) ? `<section class="next-step${t.status === 'failed' ? ' needs-attention' : ''}" aria-label="Следующий шаг">
        <div><h3>${next.title}</h3><p>${next.text}</p></div>
        ${next.actions ? `<div class="next-step-actions">${next.actions}</div>` : ''}
      </section>` : ''}
      ${t.execution_mode === 'swarm' && state.tab === 'internals' ? renderPDLC(t) : ''}
      <div class="stage-track" ${t.execution_mode === 'swarm' || state.tab !== 'internals' ? 'hidden' : ''}>${stages.length ? stages.map(s => {
        const awaitingReview = t.status === 'review' && ['Ревью','review'].includes(s.name) && s.status === 'running';
        const executing = s.status === 'running' && !awaitingReview;
        const status = awaitingReview ? badge('review','Ждёт ревью') : badge(executing ? 'active' : s.status);
        return `<button class="stage ${state.stage===s.name?'current':''} ${executing?'operating':''}" data-stage="${esc(s.name)}">
          <strong>${esc(stageNames[s.name]||s.name)}</strong>${status}
        </button>`;
      }).join('') : '<span class="subtle">Этапы ещё не начались</span>'}</div>
      <div class="task-tabs-bar">
        <div class="tabs" role="tablist" aria-label="Рабочая область задачи">${taskTabs.map(([id,label], i) => `
          <button id="tab-${id}" class="tab ${state.tab===id?'active':''}" role="tab" aria-selected="${state.tab===id}" aria-controls="tab-content" tabindex="${state.tab===id || (extra && i===0)?0:-1}" data-tab="${id}">${id==='internals'&&t.execution_mode==='swarm'?'Команда':label}</button>`).join('')}</div>
        <details class="more-tabs"><summary>${extra ? extra[1] : 'Ещё'}</summary>
          <div class="more-tab-menu">${extraTabs.map(([id,label]) => `<button type="button" data-tab="${id}">${label}</button>`).join('')}</div>
        </details>
      </div>
      <div id="tab-content" class="tab-panel" ${extra ? `role="region" aria-label="${extra[1]}"` : `role="tabpanel" aria-labelledby="tab-${state.tab}"`}></div>
    </article>`;
  renderPanel();
}
function renderInternals(panel) {
  const task = state.task;
  const checked = task.validation?.ok;
  const release = latestEnvironment(task);
  const files = task.files || [];
  panel.innerHTML = `
    ${task.execution_mode === 'swarm' ? renderTeam(task) : task.agent?.model ? `<p class="subtle">${esc([task.agent.name, task.agent.model].filter(Boolean).join(' · '))}</p>` : ''}
    <div class="internals-grid">
      <article class="internals-card">
        <h3>Код</h3>
        <p>${files.length ? `Файлов подготовлено: ${files.length}` : 'Файлы появятся после разработки.'}</p>
        <button class="button outline" data-tab="code" ${files.length?'':'disabled'}>Посмотреть код</button>
      </article>
      <article class="internals-card">
        <h3>Проверки</h3>
        <p>${checked === true ? 'Приложение прошло проверку запуска.' : checked === false ? 'Проверка запуска завершилась ошибкой.' : 'Результатов пока нет.'}</p>
        <button class="button outline" data-tab="checks">Смотреть проверки</button>
      </article>
      <article class="internals-card">
        <h3>Выпуск</h3>
        <p>${release ? esc(envNames[release.environment]) : 'Приложение ещё не выпущено.'}</p>
        <button class="button outline" data-tab="deploy">Открыть выпуск</button>
      </article>
    </div>
    <details class="internals-detail">
      <summary>Описание задачи</summary>
      <p class="detail-prompt">${esc(task.prompt)}</p>
    </details>`;
}
function renderChecks(panel) {
  const task = state.task;
  const validation = task.validation;
  if (sandboxName(task)) {
    const runtime = validation?.runtime === 'e2b' ? 'архивной песочнице' : sandboxName(task);
    panel.innerHTML = ['e2b','kata-clh'].includes(validation?.runtime) ? `
      <section class="validation-card" aria-labelledby="validation-heading">
        <div class="service-card-header"><h3 id="validation-heading">Проверка запуска в ${runtime}</h3>
          ${validation.ok === true ? badge('success','Пройдена') : validation.ok === false ? badge('failed','Ошибка') : badge('unknown')}</div>
        <dl class="validation-evidence">
          ${validation.sandbox_id ? `<dt>Песочница</dt><dd><code>${esc(validation.sandbox_id)}</code></dd>` : ''}
          ${validation.health_status != null ? `<dt>GET /health</dt><dd>HTTP ${esc(validation.health_status)}</dd>` : ''}
        </dl>
        ${task.business_scenario === 'missing-documents-v1' ? `<a class="button outline" href="/control-center?task=${encodeURIComponent(task.id)}&amp;stage=${encodeURIComponent('Проверка в Kata')}">Бизнес-проверка на станции контроля качества →</a>` : ''}
        ${validation.error ? `<p class="form-error">${esc(validation.error)}</p>` : ''}
      </section>` : `<p class="empty">Результат проверки запуска появится после выполнения в ${runtime}.</p>`;
    return;
  }
  const batch = task.parallel_checks;
  if (!batch) {
    panel.innerHTML = validation?.runtime === 'agent-substrate-gvisor' ? `
      <section class="validation-card">
        <h3>Проверка запуска в Agent Substrate</h3>
        <p>${validation.ok ? 'Проверка пройдена' : 'Проверка не пройдена'}${validation.health_status != null ? ` · HTTP ${esc(validation.health_status)}` : ''}</p>
        ${validation.actor ? `<code>${esc(validation.actor)}</code>` : ''}
      </section>` : '<p class="empty">Сохранённых результатов пока нет.</p>';
    return;
  }
  const checks = batch?.checks?.length ? batch.checks : Array.from({length:20}, (_, i) => ({index:i + 1, status:'queued'}));
  const passed = checks.filter(item => item.status === 'passed').length;
  const running = checks.filter(item => item.status === 'running').length;
  const failed = checks.filter(item => item.status === 'failed').length;
  const done = passed + failed;
  const queued = checks.length - running - done;
  const checkLabels = {queued:batch?'В очереди':'Ожидает', running:'В работе', passed:'Успешно', failed:'Ошибка'};
  const selected = checks.find(item => item.index === state.checkIndex) || checks[0];
  const focused = panel.contains(document.activeElement) && document.activeElement.dataset.checkIndex;
  const elapsed = selected.elapsed_ms == null ? '' :
    `${(selected.elapsed_ms/1000).toLocaleString('ru-RU', {maximumFractionDigits:1})} с`;
  panel.innerHTML = `
    <section class="checks-board" aria-labelledby="checks-board-heading">
      <div class="checks-heading">
        <div>
          <h3 id="checks-board-heading">Проверки Agent Substrate</h3>
          <p>Каждая карточка — отдельный запуск приложения. До ${batch?.concurrency || 4} одновременно.</p>
        </div>
      </div>
      <div class="checks-summary">
        <strong>${done}<span> / ${checks.length}</span></strong>
        <div role="status" aria-live="polite">${batch ? [`${passed} успешно`,running && `${running} в работе`,queued && `${queued} в очереди`,failed && `${failed} с ошибкой`].filter(Boolean).join(' · ') : 'Готово к запуску'}</div>
      </div>
      <progress value="${done}" max="${checks.length}" aria-label="Завершено проверок"></progress>
      <ol class="check-tiles" aria-label="Запуски Agent Substrate">${checks.map(item => {
        const name = String(item.index).padStart(2,'0');
        const label = esc(checkLabels[item.status] || item.status);
        return `<li><button class="check-tile ${checkClass(item.status)}" type="button" data-check-index="${esc(item.index)}" aria-pressed="${item.index===selected.index}" aria-controls="check-inspector" aria-label="Запуск ${name} · ${label}">
          <span class="check-tile-top"><strong>${name}</strong><span aria-hidden="true"></span></span>
          <span class="check-tile-status">${label}</span>
        </button></li>`;
      }).join('')}</ol>
      <div id="check-inspector" class="check-inspector" aria-live="polite">
        <strong>Запуск ${String(selected.index).padStart(2,'0')}</strong>
        <span>${selected.health_status != null ? `HTTP ${esc(selected.health_status)}` : esc(checkLabels[selected.status])}${elapsed ? ` · ${elapsed}` : ''}</span>
        ${selected.actor ? `<code>${esc(selected.actor)}</code>` : ''}
        ${selected.error ? `<code>${esc(selected.error)}</code>` : ''}
      </div>
      ${done === checks.length && failed === 0 && task.status === 'review' ?
        '<p class="check-complete">Все запуски успешны. Можно проверить код и одобрить выпуск.</p>' : ''}
    </section>`;
  if (focused) panel.querySelector(`[data-check-index="${Number(focused)}"]`)?.focus({preventScroll:true});
}
function renderPanel() {
  const panel = $('#tab-content');
  if (!state.task || !panel) return;
  const focused = document.activeElement;
  const key = ['data-file','data-check-index'].find(attribute => panel.contains(focused) && focused.hasAttribute(attribute));
  const value = key && focused.getAttribute(key);
  renderPanelContent(panel);
  if (key) panel.querySelector(`[${key}="${CSS.escape(value)}"]`)?.focus({preventScroll:true});
}
function renderPanelContent(panel){if(state.tab==='internals'){renderInternals(panel);}else if(state.tab==='checks'){renderChecks(panel);}else if(state.tab==='code'){const files=state.files;if(!files.length){panel.innerHTML='<div class="empty">Файлов пока нет. Они появятся после генерации.</div>';return;}const file=files.find(f=>f.path===state.file)||files[0];state.file=file.path;panel.innerHTML=`<div class="code-layout"><div class="file-tree" aria-label="Файлы проекта">${files.map(f=>`<button class="file-button ${f.path===state.file?'active':''}" data-file="${esc(f.path)}">${esc(f.path)}</button>`).join('')}</div><div class="code-main"><div class="code-toolbar"><span>${esc(file.path)}</span><button class="button outline" data-action="copy">Копировать</button></div><pre class="code"><code>${esc(file.content).split('\n').map((l,i)=>`<span class="code-line"><span class="line-number">${i+1}</span>${l}</span>`).join('')}</code></pre></div></div>`;}else if(state.tab==='logs'){const logs=(state.task.logs||[]).filter(l=>!state.stage||l.stage===({'Разработка':'agent','Ревью':'review','Сборка':'build','Деплой':'deploy'}[state.stage]||state.stage));panel.innerHTML=`<div class="section-title"><span class="subtle">${state.stage?'Этап: '+esc(stageNames[state.stage]||state.stage):'Все события задачи'} · ${logs.length} записей</span>${state.stage?'<button class="button" data-action="all-logs">Все этапы</button>':''}</div>${logs.length?`<div class="logs">${logs.map(l=>`<div class="log-line"><span class="log-time">${esc(date(l.time,true))}</span><span class="log-stage">${esc(logStageNames[l.stage] || l.stage)}</span><span class="log-message">${esc(l.message)}</span></div>`).join('')}</div>`:'<div class="empty">Событий пока нет.</div>'}`;}else if(state.tab==='runtime'){renderRuntime();}else if(state.tab==='deploy'){renderDeployments(panel);}else{panel.innerHTML='<div class="empty">Загружаем изменения…</div>';loadDiff();}}
function renderDeployments(panel) {
  const task = state.task;
  const actions = {development:'Запустить в разработке',staging:'Выпустить на стенд',production:'Выпустить в рабочую среду'};
  panel.innerHTML = `
    <div class="release-panel-heading"><h3>Выпуск через OpenChoreo</h3>
      ${sequentialRelease(task) ? '<p class="subtle">Каждая среда открывается после успешных проверок предыдущей.</p>' : ''}
    </div>
    <ol class="deploy-grid" aria-label="Порядок выпуска">${Object.entries(envNames).map(([environment, label]) => {
      const release = task.deployments?.find(item => item.environment === environment);
      const url = release?.status === 'running' && safeURL(release.url);
      const error = task.deployment_errors?.[environment];
      const blocker = deploymentBlocker(task, environment);
      const results = release?.checks || [];
      return `<li class="deploy-card">
        <h3>${label}</h3>
        ${release ? badge(release.status) : '<p>Ожидает выпуска</p>'}
        ${release?.release ? `<p class="release-id"><code>${esc(release.release)}</code></p>` : ''}
        ${release?.tests_passed === true ? `<p class="deployment-tests"><strong>Проверки пройдены</strong></p>
          ${results.length ? `<details><summary>Результаты (${results.length})</summary><ul>${results.map(test=>`<li>${esc(test.name)} · HTTP ${esc(test.status)}</li>`).join('')}</ul></details>` : ''}` : ''}
        ${release || error ? systemLink(choreoLink('component',task.component,'/environments/release/'+environment),'Релиз в OpenChoreo') : ''}
        ${url ? `<a class="button outline deployment-url" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Открыть приложение</a>` : ''}
        ${error ? `<p class="form-error">${esc(error)}</p>` : ''}
        ${blocker ? `<p id="blocker-${environment}" class="blocker">${blocker}</p>` : ''}
        <button class="${release ? 'text-button deploy-retry' : 'button primary'}" data-deploy="${environment}" ${blocker?`disabled aria-describedby="blocker-${environment}"`:''} ${release||error?`aria-label="Повторить выпуск в среде «${label}»"`:''}>${release||error?'Повторить выпуск':actions[environment]}</button>
      </li>`;
    }).join('')}</ol>`;
}
function renderRuntime(){const environments=[...new Set((state.task.deployments||[]).map(d=>d.environment))].filter(e=>envNames[e]);const panel=$('#tab-content');if(!environments.length){panel.innerHTML='<div class="empty">Приложение ещё не развёрнуто. Логи появятся после развёртывания.</div>';return;}if(!environments.includes(state.runtimeEnv))state.runtimeEnv=environments[0];panel.innerHTML=`<div class="section-title"><label class="subtle" for="runtime-environment">Окружение <select id="runtime-environment">${environments.map(e=>`<option value="${esc(e)}" ${e===state.runtimeEnv?'selected':''}>${esc(envNames[e])}</option>`).join('')}</select></label><button class="button" data-action="runtime-refresh">Обновить логи</button></div><pre id="runtime-output" class="logs" aria-live="polite">Загружаем логи приложения…</pre>`;loadRuntime();}
async function loadRuntime(){const id=state.selected,environment=state.runtimeEnv,request=++state.runtimeRequest;try{const result=await api(taskPath(id,'/runtime-logs')+'?environment='+encodeURIComponent(environment));if(state.selected!==id||state.tab!=='runtime'||state.runtimeEnv!==environment||request!==state.runtimeRequest)return;$('#runtime-output').textContent=result.logs||'Приложение пока не записало логи.';}catch(e){if(state.selected===id&&state.tab==='runtime'&&state.runtimeEnv===environment&&request===state.runtimeRequest){$('#runtime-output').textContent='Не удалось загрузить логи: '+e.message;}}}
async function loadDiff() {
  const id = state.selected;
  const key = `${id}:${state.task.updated_at}`;
  try {
    let result = state.diff;
    if (state.diffKey !== key) {
      result = await api(taskPath(id,'/diff'));
      if (state.selected !== id) return;
      state.diff = result;
      state.diffKey = key;
    }
    if (state.tab !== 'diff') return;
    const repo = result.repository || {};
    const commitLink = repo.type === 'github' && safeURL(repo.url + '/commit/' + repo.base_commit);
    $('#tab-content').innerHTML = `
      <div class="section-title">
        <div><strong>Изменения</strong>
          <p class="subtle">${esc(repo.branch || 'Ветка ещё не создана')}${repo.commit ? ' · коммит '+esc(repo.commit.slice(0,12)) : ''}</p>
          ${commitLink ? `<a class="repository-base" href="${esc(commitLink)}" target="_blank" rel="noopener noreferrer">Исходный коммит ${esc(repo.base_commit.slice(0,12))}</a>` : ''}
        </div>
        ${repo.type === 'github' ? `<a class="button outline" href="${taskPath(id,'/changes.patch')}">Скачать Git-патч ↓</a>` : '<span class="subtle">Локальный Git-репозиторий</span>'}
      </div>
      ${result.diff ? `<pre class="code diff-code"><code>${esc(result.diff).split('\n').map(line =>
        `<span class="code-line ${line.startsWith('+')?'added':line.startsWith('-')?'removed':''}">${line}</span>`).join('')}</code></pre>` :
        '<div class="empty">Изменения ещё не подготовлены.</div>'}`;
  } catch (error) {
    if (state.selected === id && state.tab === 'diff') {
      $('#tab-content').innerHTML = `<div class="alert" role="alert">Не удалось загрузить изменения: ${esc(error.message)}</div>`;
    }
  }
}
async function mutate(action, body) {
  if (state.busy || !state.task || state.taskFresh === false) return;
  const id = state.selected;
  const version = ++state.taskVersion;
  state.busy = true;
  state.actionError = null;
  renderDetail();
  try {
    const task = await api(taskPath(id, '/'+action), body);
    if (state.taskVersion === version) {
      Object.assign(state, {task, files:task.files || state.files, filesKey:null, diffKey:null});
      renderDetail();
      if (state.view === 'tasks' && document.activeElement === document.body) focusHeading('#task-detail h2');
    }
    notify({start:'Разработка запущена.', 'parallel-checks':'Проверки запущены.', approve:'Код одобрен. Началась сборка.',
      retry:'Повторная сборка запущена.', deploy:'Запрос на выпуск принят.', autopilot:'Выпуск передан DevOps-агенту.'}[action]);
    await refresh();
  } catch (error) {
    const message = error.status ? error.message : 'Не удалось подтвердить операцию. Обновите задачу и проверьте её состояние.';
    if (state.taskVersion === version) {
      state.actionError = message;
    } else notify(message);
  } finally {
    state.busy = false;
    if (state.task) renderDetail();
  }
}

function renderActiveTasks(tasks) {
  const current = state.tasksFresh === true ? tasks.filter(isTaskActive) : [];
  const control = $('#active-tasks-link');
  control.hidden = current.length <= 3;
  const content = current.length ? `<ul class="operator-active">${current.slice(0, 3).map(task => {
    const checking = task.parallel_checks?.status === 'running';
    const swarm = task.status === 'generating' && task.execution_mode === 'swarm';
    const [tab, action] = checking ? ['checks', 'Открыть проверки'] : {
      building:['logs', 'Открыть журнал'], deploying:['deploy', 'Открыть выпуск'],
    }[task.status] || ['internals', swarm ? 'Открыть команду' : 'Открыть задачу'];
    const roles = swarm && task.swarm?.length ? `<ul class="operator-roles" aria-label="Роли команды">${Object.entries(roleNames).map(([id,[name]]) => {
      const role = task.swarm.find(item => item.id === id);
      const status = roleStatus(task, role);
      return `<li class="operator-role ${status}"><strong>${name}</strong><span>${roleLabels[status]}</span></li>`;
    }).join('')}</ul>` : '';
    return `<li>
      <div class="active-task-row"><div><strong class="active-task-title">${esc(task.title)}</strong>
        ${checking ? badge('active','Параллельные проверки') : badge(task.status)}</div>
        <button type="button" class="button active-task-action" data-task="${esc(task.id)}" data-task-tab="${tab}"
          aria-label="${action} · ${esc(task.title)}">${action}</button></div>
      ${roles}
    </li>`;
  }).join('')}</ul>` : `<p class="empty">${state.tasksFresh === null ? 'Загружаем задачи…' :
    state.tasksFresh === false ? 'Состояние задач недоступно.' : 'Активных задач пока нет.'}</p>`;
  updateMarkup($('#operator-active'), content);
}

function renderOperatorQueue(tasks) {
  const queue = $('#operator-queue');
  const count = $('#attention-count');
  count.hidden = state.tasksFresh !== true;
  if (state.tasksFresh !== true) {
    updateMarkup(queue, `<p class="empty">${state.tasksFresh === null ?
      'Загружаем задачи…' : 'Действия появятся, когда список задач обновится.'}</p>`);
    return;
  }
  const entries = tasks.flatMap(task => {
    if (isTaskActive(task)) return [];
    const environment = failedEnvironment(task);
    if (environment || task.status === 'failed') {
      const build = hasBuildFailure(task);
      const reason = environment ? task.deployment_errors[environment] : task.error || (build && task.deployment_errors?.development);
      return [{task, priority:0, label:environment ? `Сбой · ${envNames[environment]}` : build ? 'Сбой сборки' : 'Сбой задачи',
        reason:reason ? operatorError(reason) : 'Откройте задачу и проверьте последний этап.', tab:task.image ? 'deploy' : 'logs', action:'Посмотреть ошибку'}];
    }
    if (task.status === 'review') return [{task, priority:1, label:'Ждёт ревью',
      reason:'Проверьте код и результаты проверок.', tab:'checks', action:'Проверить результат'}];
    const next = nextEnvironment(task);
    if (task.status === 'running' && next && !deploymentBlocker(task,next)) return [{
      task, priority:2, label:'Готов к выпуску', reason:`Следующая среда · ${envNames[next]}`, tab:'deploy', action:'Перейти к выпуску'}];
    if (task.status === 'draft') return [{task, priority:3, label:'Черновик',
      reason:startBlocker(task.model_provider || 'ollama') || 'Выберите модель и запустите команду.', tab:'internals', action:'Настроить запуск'}];
    return [];
  }).sort((a,b) => a.priority - b.priority);
  count.textContent = entries.length;
  updateMarkup(queue, entries.length ? `<ul class="operator-queue">${entries.map(({task,priority,label,reason,tab,action}) => `
    <li data-priority="${priority}"><div class="operator-item">
      ${badge(['failed','review','ready','draft'][priority],label)}
      <strong>${esc(task.title)}</strong><p title="${esc(reason)}">${esc(reason)}</p>
      ${task.updated_at ? `<time datetime="${esc(task.updated_at)}">Обновлено ${esc(date(task.updated_at))}</time>` : ''}
    </div><button class="button outline" type="button" data-task="${esc(task.id)}" data-task-tab="${tab}"
      aria-label="${action} · ${esc(task.title)}">${action}</button></li>`
  ).join('')}</ul>` : '<p class="empty">Нет задач, требующих решения оператора.</p>');
}
function hasBuildFailure(task) {
  return task.status === 'failed' && Boolean(task.approved_at) && !task.image;
}
function failedEnvironment(task) {
  if (hasBuildFailure(task)) return null;
  return Object.keys(envNames).reverse().find(environment => task.deployment_errors?.[environment]);
}
function nextEnvironment(task) {
  const environment = latestEnvironment(task)?.environment;
  return {development:'staging', staging:'production'}[environment] || (!environment ? 'development' : null);
}
function renderActivity(tasks) {
  const stages = {agent:'Разработка', review:'Ревью', build:'Сборка', deploy:'Выпуск', error:'Ошибка', task:'Задача', test:'Проверка'};
  const entries = state.tasksFresh === true ? tasks.flatMap(task => (task.logs || []).slice(-6)
    .filter(entry => stages[entry.stage] && Number.isFinite(Date.parse(entry.time)))
    .map(entry => ({task, entry}))).sort((a,b) => Date.parse(b.entry.time) - Date.parse(a.entry.time)).slice(0,5) : [];
  updateMarkup($('#operator-activity'), entries.length ? `<ol class="operator-activity">${entries.map(({task,entry}) => `
    <li><button type="button" data-task="${esc(task.id)}" data-task-tab="logs">
      <time datetime="${esc(entry.time)}" title="${esc(date(entry.time))}">${esc(date(entry.time,true))}</time>
      <span><span class="event-stage">${stages[entry.stage]}</span><strong>${esc(task.title)}</strong>
      <span class="event-message">${esc(String(entry.message || '').trim().split('\n')[0].slice(0,110))}</span></span>
    </button></li>`).join('')}</ol>` : `<p class="empty">${state.tasksFresh === true ? 'Событий пока нет.' : 'Журнал недоступен до обновления задач.'}</p>`);
}
function renderRelease(tasks) {
  const panel = $('#latest-release');
  const task = state.tasksFresh === true && (
    tasks.find(candidate => failedEnvironment(candidate)) ||
    tasks.find(candidate => latestEnvironment(candidate)?.environment === 'production') ||
    tasks.find(candidate => latestEnvironment(candidate)));
  if (!task) {
    updateMarkup(panel, `<h3 id="latest-heading">Выпуск приложения</h3><p>${state.tasksFresh === true ?
      'Выпуск появится после одобрения кода.' : 'Данные о выпусках недоступны.'}</p>`);
    return;
  }
  const release = latestEnvironment(task);
  const failed = failedEnvironment(task);
  const workloads = release && state.infra?.environments?.find(item => item.name === release.environment)?.workloads;
  const matching = task.component && workloads?.filter(workload => workload.component === task.component);
  const health = matching?.length ? matching.every(workload => workload.ready === true) : null;
  const next = nextEnvironment(task);
  const url = previewURL(task);
  const detail = failed ? `Последняя попытка в среде «${envNames[failed]}» завершилась ошибкой.` :
    next && (deploymentBlocker(task,next) || `Можно выпустить в среду «${envNames[next]}».`);
  updateMarkup(panel, `
    <div class="release-heading"><h3 id="latest-heading">Выпуск приложения</h3>
      ${failed ? badge('failed','Ошибка выпуска') : health === false ? badge('failed','Нагрузка не готова') :
        health === true ? badge('ready',envNames[release.environment]) : badge('unknown','Готовность не подтверждена')}</div>
    <p class="release-title">${esc(task.title)}</p>
    ${task.updated_at ? `<p class="release-date">Обновлено <time datetime="${esc(task.updated_at)}">${esc(date(task.updated_at))}</time></p>` : ''}
    ${detail ? `<p class="release-date">${detail}</p>` : ''}
    ${failed && release ? `<p class="release-date">${health === true ? 'Работающая версия' : 'Предыдущая версия'} · ${envNames[release.environment]}</p>` : ''}
    <ol class="release-steps" aria-label="Среды выбранного выпуска">${Object.entries(envNames).map(([environment,label]) => {
      const deployment = task.deployments?.find(item => item.environment === environment);
      const step = task.deployment_errors?.[environment] ? 'failed' :
        deployment?.status === 'running' ? 'released' : '';
      return `<li class="${step}"><span>${label}</span><strong>${step === 'failed' ? 'Ошибка' :
        step === 'released' ? deployment.tests_passed ? 'Проверки пройдены' : 'Развёрнут' : 'Ожидает'}</strong></li>`;
    }).join('')}</ol>
    <div class="release-actions">
      ${url ? `<a class="button primary" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Открыть приложение</a>` : ''}
      <button class="button outline" data-task="${esc(task.id)}" data-task-tab="deploy">Открыть выпуск</button>
    </div>`);
}

function renderSubstrateChecks() {
  if ($('#substrate-checks').hidden) return;
  const checks = state.tasks.filter(t => !isE2B(t) && t.validation?.runtime === 'agent-substrate-gvisor');
  updateMarkup($('#substrate-runs'), checks.length ? checks.map(t => {
    const url = '/?task=' + encodeURIComponent(t.id);
    const passed = t.parallel_checks?.checks?.filter(item => item.status === 'passed').length;
    return `
    <div class="check-row">
      <a href="${url}">${esc(t.title)}</a>
      ${badge(t.validation.ok ? 'completed' : 'failed')}
      ${t.validation.health_status != null ? `<span class="subtle">HTTP ${esc(t.validation.health_status)}</span>` : ''}
      <code>${esc(t.validation.actor)}</code>
      ${t.parallel_checks ? `<a class="checks-row-action" href="${url}&amp;tab=checks">${passed != null ? `${passed} из ${t.parallel_checks.checks.length} успешно` : '20 проверок'}</a>` : ''}
    </div>`;
  }).join('') : '<p class="subtle">Сохранённых результатов пока нет.</p>');
}

async function refreshTask() {
  if (state.view !== 'tasks' || !state.selected || state.taskLoading || state.busy) return;
  const version = state.taskVersion;
  if (state.detailRefreshVersion === version) return;
  state.detailRefreshVersion = version;
  const isCurrent = () => state.view === 'tasks' && state.taskVersion === version && !state.busy;
  try {
    const task = await api(taskPath(state.selected));
    if (!isCurrent()) return;
    const changed = state.taskFresh !== true || JSON.stringify(task) !== JSON.stringify(state.task);
    state.taskFresh = true;
    if (changed) {
      state.task = task;
      state.files = task.files || state.files;
      renderDetail();
      if (state.tab === 'code') void loadFiles();
    } else if (state.tab === 'runtime' && $('#runtime-output')) loadRuntime();
  } catch (error) {
    if (!isCurrent()) return;
    const wasFresh = state.taskFresh;
    state.taskFresh = false;
    if (!state.task) $('#task-detail').innerHTML = `<p class="alert" role="alert">${esc(error.message)}</p>`;
    else if (wasFresh !== false) renderDetail();
  } finally {
    if (state.detailRefreshVersion === version) state.detailRefreshVersion = null;
  }
}

async function refresh() {
  void refreshTask();
  if (state.refreshing) return;
  state.refreshing = true;
  try {
    const [status, tasks, infra] = await Promise.allSettled([
      api('/api/status'), api('/api/tasks'), api('/api/infrastructure')
    ]);
    const errors = [];
    const before = state.status;
    state.status = status.status === 'fulfilled' ? status.value : null;
    if (status.status === 'rejected') errors.push('Состояние сервисов: ' + status.reason.message);
    const statusChanged = JSON.stringify(before) !== JSON.stringify(state.status);
    renderReadiness();
    state.tasksFresh = tasks.status === 'fulfilled' && Array.isArray(tasks.value);
    if (state.tasksFresh) {
      state.tasks = tasks.value;
      state.tasksUpdatedAt = new Date();
    } else {
      errors.push('Задачи: ' + (tasks.reason?.message || 'Некорректный ответ сервера'));
    }
    renderTasks();
    renderSubstrateChecks();
    state.infra = infra.status === 'fulfilled' ? infra.value : null;
    renderOverview();
    if (infra.status === 'rejected') errors.push('Среды: ' + infra.reason.message);
    renderOverviewEnvironments(infra.status === 'rejected');
    if (state.task && statusChanged && state.view === 'tasks') renderDetail();
    renderServices();
    const connection = errors.length ? 'Ошибка обновления' : 'Подключено к фабрике';
    if ($('#connection').textContent !== connection) $('#connection').textContent = connection;
    $('.live-dot').classList.toggle('connected', !errors.length);
    $('.live-dot').classList.toggle('problem', !!errors.length);
    showError(errors.join('\n'));
    if (!errors.length) state.updatedAt = new Date();
    $('#last-update').textContent = !errors.length ? 'Обновлено ' + date(state.updatedAt,true) :
      state.updatedAt ? 'Последнее полное обновление ' + date(state.updatedAt,true) : 'Полное обновление недоступно';
  } finally {
    state.refreshing = false;
  }
}
function showCreateForm(open = true) {
  const dedicated = open && new URLSearchParams(location.search).get('from') === 'control-center';
  document.body.classList.toggle('creating-from-center', dedicated);
  $('#create-hint').textContent = dedicated ? 'Сохраните задачу, затем нажмите «Запустить цикл».' :
    'Опишите приложение. Команду можно запустить на следующем экране.';
  $('#workspace-title').hidden = open;
  $('#create-panel').hidden = !open;
  $('#start-project').setAttribute('aria-expanded', String(open));
  $('#start-project').classList.toggle('primary', !open);
  $('#start-project .create-icon').hidden = open;
  $('#create-trigger-label').textContent = open ? 'Закрыть форму' : 'Новая задача';
  renderWorkspace();
  if (open) {
    $('#create-heading').scrollIntoView({block:'start'});
    $('#title').focus({preventScroll:true});
  }
}
$('#create-form').addEventListener('invalid', event => {
  const options = event.target.closest('#repository-options');
  if (options) options.open = true;
}, true);
$('#start-project').addEventListener('click', () => {
  const open = $('#create-panel').hidden;
  if (!open && new URLSearchParams(location.search).has('create')) updateAddress({view:'tasks'});
  showCreateForm(open);
  if ($('#create-panel').hidden) $('#start-project').focus();
});
const repositoryName = $('#repository-name');
const repositoryBranch = $('#repository-branch');
const repositoryHint = $('#repository-hint');
const repositoryRetry = $('#retry-repository-list');
let taskRepositoryRequest;
let taskRepositoriesLoaded = false;
let taskBranchRequest = 0;
const githubWorkspace = {repositories:[], branches:[], writable:null, refreshing:false, saving:false, revision:0};
const workspaceRepository = $('#workspace-repository');
const sourceBranch = $('#source-branch');
const branchInput = $('#new-branch');
function branchPath(repo) {
  return '/api/repositories/' + encodeURIComponent(repo) + '/branches';
}
function setOptions(select, entries, placeholder, selected = '') {
  select.replaceChildren(new Option(placeholder, ''));
  for (const entry of entries) {
    const option = new Option(entry.full_name || entry.name, entry.name);
    if (entry.sha) option.dataset.sha = entry.sha;
    if (entry.default_branch) option.dataset.defaultBranch = entry.default_branch;
    select.add(option);
  }
  select.value = entries.some(entry => entry.name === selected) ? selected : '';
}

function setTaskRepositories(repositories, selected = repositoryName.value) {
  setOptions(repositoryName, repositories, 'Выберите репозиторий', selected);
  repositoryName.disabled = repositories.length === 0;
  repositoryHint.textContent = repositories.length ?
    'Фабрика создаст локальную ветку от выбранного коммита.' : 'Публичные репозитории не найдены.';
  taskRepositoriesLoaded = true;
}
function loadRepositories() {
  if (taskRepositoriesLoaded || taskRepositoryRequest) return;
  repositoryName.disabled = true;
  repositoryRetry.hidden = true;
  repositoryHint.textContent = 'Загружаем публичные репозитории…';
  taskRepositoryRequest = api('/api/repositories').then(({repositories}) => {
    if (!taskRepositoriesLoaded) setTaskRepositories(repositories);
  }).catch(error => {
    if (!taskRepositoriesLoaded) {
      repositoryHint.textContent = error.message;
      repositoryRetry.hidden = false;
    }
  }).finally(() => {
    taskRepositoryRequest = null;
  });
}
function setTaskBranches(branches, selected) {
  setOptions(repositoryBranch, branches, 'Выберите ветку', selected);
  repositoryBranch.disabled = branches.length === 0;
  repositoryRetry.hidden = true;
  repositoryHint.textContent = branches.length ?
    'Фабрика зафиксирует коммит при создании задачи.' : 'Доступные ветки не найдены.';
}

async function loadRepositoryBranches() {
  const request = ++taskBranchRequest;
  const name = repositoryName.value;
  repositoryBranch.disabled = true;
  repositoryBranch.replaceChildren(new Option('Сначала выберите репозиторий', ''));
  if (!name) return;
  repositoryBranch.replaceChildren(new Option('Загружаем ветки…', ''));
  try {
    const {branches} = await api(branchPath(name));
    if (request !== taskBranchRequest) return;
    setTaskBranches(branches, repositoryName.selectedOptions[0]?.dataset.defaultBranch);
  } catch (error) {
    if (request !== taskBranchRequest) return;
    repositoryBranch.replaceChildren(new Option('Ветки недоступны', ''));
    repositoryHint.textContent = error.message;
    repositoryRetry.hidden = false;
  }
}

$('#repository-options').addEventListener('toggle', event => {
  if (event.currentTarget.open) loadRepositories();
});
repositoryRetry.addEventListener('click', () => {
  repositoryRetry.hidden = true;
  if (repositoryName.value) loadRepositoryBranches();
  else loadRepositories();
});
repositoryName.addEventListener('change', loadRepositoryBranches);

function updateBranchForm() {
  const {writable, refreshing, saving, branches} = githubWorkspace;
  $('#branch-fields').disabled = writable !== true || refreshing || saving || branches.length === 0;
  $('#refresh-repositories').disabled = refreshing || saving;
  workspaceRepository.disabled = refreshing || saving || githubWorkspace.repositories.length === 0;
  const indicator = $('#github-access');
  indicator.textContent = writable === null ? 'Проверяем доступ' :
    writable === 'error' ? 'Доступ неизвестен' : writable ? 'Запись настроена' : 'Только чтение';
  indicator.classList.toggle('writable', writable === true);
  $('#branch-access-note').hidden = writable !== false;
  const sha = sourceBranch.selectedOptions[0]?.dataset.sha;
  const commit = $('#source-commit');
  commit.textContent = sha ? 'Исходный коммит ' + sha.slice(0,12) : '';
  commit.title = sha || '';
  commit.hidden = !sha;
}
function renderRepositoryBranches(repo, branches, selected = sourceBranch.value) {
  setOptions(sourceBranch, branches, 'Выберите исходную ветку', selected);
  const count = $('#branch-count');
  count.hidden = branches.length === 0;
  count.textContent = `${branches.length} всего`;
  const listing = $('#branch-list');
  const ordered = [...branches].sort((a,b) =>
    Number(b.name === repo?.default_branch) - Number(a.name === repo?.default_branch) || a.name.localeCompare(b.name));
  listing.innerHTML = branches.length ? `
    <div class="branch-table-head" aria-hidden="true"><span>Ветка</span><span>Коммит</span><span></span></div>
    <ul class="branch-table">${ordered.map(branch => `
      <li>
        <span class="branch-name"><strong>${esc(branch.name)}</strong>${branch.name === repo.default_branch ? '<span class="branch-default">Основная</span>' : ''}</span>
        <code title="${esc(branch.sha)}">${esc(branch.sha.slice(0,8))}</code>
        <button class="text-button" type="button" data-use-branch="${esc(branch.name)}" aria-label="Использовать ветку ${esc(branch.name)} в задаче">В задачу</button>
      </li>`).join('')}</ul>` : `<p class="empty">${repo ? 'Нет доступных веток.' : 'Выберите репозиторий.'}</p>`;
  updateBranchForm();
}
function showRepositoryError(message) {
  const error = $('#repository-workspace-error');
  error.textContent = message;
  error.hidden = !message;
}
async function loadWorkspaceBranches(keepSource = false) {
  const revision = ++githubWorkspace.revision;
  const sourceName = sourceBranch.value;
  const sourceSha = sourceBranch.selectedOptions[0]?.dataset.sha;
  const repo = githubWorkspace.repositories.find(item => item.name === workspaceRepository.value);
  const link = $('#repository-github-link');
  const url = safeURL(repo ? repo.html_url + '/branches' : null);
  link.hidden = !url;
  if (url) link.href = url;
  githubWorkspace.branches = [];
  $('#branch-count').hidden = true;
  updateBranchForm();
  if (!repo) {
    renderRepositoryBranches(null, []);
    return;
  }
  $('#branch-list').innerHTML = '<p class="empty">Загружаем ветки…</p>';
  try {
    const {branches} = await api(branchPath(repo.name));
    if (revision !== githubWorkspace.revision) return;
    githubWorkspace.branches = branches;
    const sameSource = branches.some(branch => branch.name === sourceName && branch.sha === sourceSha);
    renderRepositoryBranches(repo, branches, keepSource ? (sameSource ? sourceName : '') : repo.default_branch);
  } catch (error) {
    if (revision !== githubWorkspace.revision) return;
    renderRepositoryBranches(repo, []);
    showRepositoryError('Не удалось загрузить ветки. ' + error.message);
  }
}
async function refreshRepositoryWorkspace() {
  if (githubWorkspace.refreshing || githubWorkspace.saving) return;
  githubWorkspace.refreshing = true;
  githubWorkspace.writable = null;
  updateBranchForm();
  showRepositoryError('');
  try {
    const [listing, access] = await Promise.allSettled([
      api('/api/repositories'), api('/api/repositories/capabilities')
    ]);
    const canWrite = access.status === 'fulfilled' ? access.value?.branch_creation : null;
    githubWorkspace.writable = typeof canWrite === 'boolean' ? canWrite : 'error';
    if (githubWorkspace.writable === 'error') {
      showRepositoryError('Не удалось проверить доступ на запись. Обновите репозитории.');
    }
    if (listing.status === 'rejected') throw listing.reason;
    const repos = githubWorkspace.repositories = listing.value.repositories;
    const previous = workspaceRepository.value;
    setOptions(workspaceRepository, repos, repos.length ? 'Выберите репозиторий' : 'Репозиториев нет',
      repos.some(repo => repo.name === previous) ? previous : repos[0]?.name);
    await loadWorkspaceBranches(!!previous && previous === workspaceRepository.value);
  } catch (error) {
    showRepositoryError('Не удалось обновить репозитории. ' + error.message);
  } finally {
    githubWorkspace.refreshing = false;
    updateBranchForm();
  }
}
workspaceRepository.addEventListener('change', () => {
  $('#branch-error').hidden = true;
  $('#branch-success').hidden = true;
  branchInput.value = '';
  showRepositoryError('');
  loadWorkspaceBranches();
});
sourceBranch.addEventListener('change', updateBranchForm);
$('#refresh-repositories').addEventListener('click', refreshRepositoryWorkspace);
$('#create-branch-form').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('#branch-fields').disabled) return;
  const repo = githubWorkspace.repositories.find(item => item.name === workspaceRepository.value);
  const sha = sourceBranch.selectedOptions[0]?.dataset.sha;
  const name = branchInput.value.trim();
  const error = $('#branch-error');
  if (!repo || !sha || !name) {
    error.textContent = 'Выберите исходную ветку и введите имя новой ветки.';
    error.hidden = false;
    return;
  }
  const submit = event.currentTarget.querySelector('button[type=submit]');
  githubWorkspace.saving = true;
  submit.textContent = 'Создаём ветку…';
  updateBranchForm();
  error.hidden = true;
  $('#branch-success').hidden = true;
  try {
    const created = await api(branchPath(repo.name), {source_branch:sourceBranch.value, source_sha:sha, name});
    githubWorkspace.branches = githubWorkspace.branches.filter(branch => branch.name !== created.name).concat(created);
    renderRepositoryBranches(repo, githubWorkspace.branches);
    branchInput.value = '';
    const link = $('#branch-success-link');
    const url = safeURL(created.html_url);
    link.hidden = !url;
    if (url) link.href = url;
    $('#branch-success-text').textContent = `Ветка ${created.name} создана в GitHub.`;
    $('#branch-success').hidden = false;
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
    if (failure.status === 409) await loadWorkspaceBranches(true);
  } finally {
    githubWorkspace.saving = false;
    submit.textContent = 'Создать ветку';
    updateBranchForm();
    if (!error.hidden) branchInput.focus();
  }
});
function useRepositoryBranch(name) {
  const repo = githubWorkspace.repositories.find(item => item.name === workspaceRepository.value);
  const branches = githubWorkspace.branches;
  if (!repo || !branches.some(branch => branch.name === name)) return;
  setTaskRepositories(githubWorkspace.repositories, repo.name);
  $('#repository-options').open = true;
  taskBranchRequest++;
  setTaskBranches(branches, name);
  state.selected = state.task = null;
  updateAddress({view:'tasks'});
  setView('tasks');
  showCreateForm();
}

$('#create-form').addEventListener('reset', () => { $('#accounting-check-option').hidden = true; });
$('#create-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (state.busy) return;
  const title = $('#title').value.trim();
  const prompt = $('#prompt').value.trim();
  const slug = $('#slug').value.trim() || `app-${Date.now().toString(36)}-${Math.random().toString(36).slice(2,7)}`;
  const error = $('#form-error');
  const button = $('#create-button');
  const source = repositoryName.value;
  const sha = repositoryBranch.selectedOptions[0]?.dataset.sha;
  if (source && !sha) {
    error.textContent = 'Выберите исходную ветку репозитория.';
    error.hidden = false;
    return;
  }
  if (!title || prompt.length < 10 || !/^[a-z][a-z0-9-]{1,35}$/.test(slug)) {
    error.textContent = 'Укажите название и описание от 10 символов. Если задаёте адрес, используйте строчные латинские буквы, цифры и дефисы.';
    error.hidden = false;
    return;
  }
  state.busy = true;
  button.disabled = true;
  button.textContent = 'Создаём задачу…';
  error.hidden = true;
  try {
    const repository = source ? {name:repositoryName.value, branch:repositoryBranch.value, sha} : undefined;
    const scenario = $('#accounting-check').checked ? 'missing-documents-v1' : undefined;
    const task = await api('/api/tasks', {title,prompt,slug,model_provider:'qwen4',execution_mode:'swarm',start:false,repository,business_scenario:scenario});
    if (new URLSearchParams(location.search).get('from') === 'control-center') {
      location.assign('/control-center?task=' + encodeURIComponent(task.id));
      return;
    }
    $('#create-form').reset();
    $('#repository-options').open = false;
    showCreateForm(false);
    loadRepositoryBranches();
    notify('Задача сохранена');
    await refresh();
    await openTask(task.id);
  } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
  } finally {
    state.busy = false;
    button.disabled = false;
    button.textContent = 'Создать задачу';
    if (state.task) renderDetail();
    if (state.view === 'tasks' && document.activeElement === document.body) focusHeading('#task-detail h2');
  }
});
$('#refresh').addEventListener('click', refresh);
$('#search').addEventListener('input', () => updateTaskList(true));
$('#filter').addEventListener('change', () => updateTaskList());
$('#environment-filter').addEventListener('change', () => updateTaskList());

function updateTaskList(replace = false) {
  const filter = $('#filter').value;
  const environment = $('#environment-filter').value;
  const query = $('#search').value;
  updateAddress({view:'tasks', ...(query ? {q:query} : {}), ...(filter !== 'all' ? {filter} : {}),
    ...(environment !== 'all' ? {environment} : {})}, replace);
  renderTasks();
}
function closeTask(filter = 'all', environment = 'all', query = '') {
  state.taskVersion++;
  state.taskLoading = false;
  state.selected = null;
  state.task = null;
  state.actionError = null;
  $('#filter').value = filter;
  $('#environment-filter').value = environment;
  $('#search').value = query;
  setView('tasks');
  updateTaskList();
  focusHeading('#tasks-heading');
}

async function selectTab(tab, focus = false) {
  state.tab = tab;
  updateAddress({task:state.selected, ...(tab !== 'internals' ? {tab} : {})});
  if (tab === 'logs') state.stage = null;
  renderDetail(false);
  if (focus) {
    const target = $(`#tab-${tab}`);
    if (target) target.focus({preventScroll:true});
    else {
      focusHeading('#tab-content');
      $('#tab-content')?.scrollIntoView({block:'start'});
    }
  }
  if (tab === 'code') await loadFiles();
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button,[data-task]');
  if (!button || button.disabled) return;
  if (button.dataset.template) {
    const template = TASK_TEMPLATES[button.dataset.template];
    if (template) {
      $('#task-examples').open = false;
      const accounting = button.dataset.template === 'accounting';
      $('#accounting-check-option').hidden = !accounting;
      $('#accounting-check').checked = accounting;
      $('#title').value = template.title;
      $('#prompt').value = template.prompt;
      $('#prompt').dispatchEvent(new Event('input', {bubbles:true}));
      $('#title').focus();
    }
    return;
  }
  const {task, view, tab, taskSection, file, stage, deploy, checkIndex, action, taskFilter, taskEnvironment, useBranch} = button.dataset;
  if (view === 'tasks' || taskFilter) return closeTask(taskFilter);
  if (taskEnvironment) return closeTask('all',taskEnvironment);
  const destination = button.hasAttribute('data-open-systems') ? 'services' : view;
  if (destination) {
    updateAddress(destination === 'overview' ? {} : {view:destination});
    setView(destination);
    if (destination === 'repositories') refreshRepositoryWorkspace();
    const target = button.dataset.settingsTarget;
    const card = target && document.getElementById(target);
    const headings = {overview:'#workspace-title',services:'#settings-heading',repositories:'#repositories-heading',guide:'#guide-heading'};
    const targetHeading = card?.matches('h2,h3') ? `#${target}` : card ? `#${target} h3` : headings[destination];
    focusHeading(targetHeading);
    if (card) card.scrollIntoView({block:'nearest'});
    return;
  }
  if (useBranch) return useRepositoryBranch(useBranch);
  if (task) return openTask(task, button.dataset.taskTab);
  if (tab || taskSection) return selectTab(tab || taskSection, true);
  if (file) {
    state.file = file;
    renderPanel();
    $(`[data-file="${CSS.escape(file)}"]`)?.focus({preventScroll:true});
    return;
  }
  if (stage) {
    state.stage = stage;
    state.tab = 'logs';
    updateAddress({task:state.selected,tab:'logs'});
    return renderDetail();
  }
  if (checkIndex) {
    state.checkIndex = Number(checkIndex);
    renderPanel();
    $(`[data-check-index="${CSS.escape(checkIndex)}"]`)?.focus({preventScroll:true});
    return;
  }
  if (deploy && !deploymentBlocker(state.task, deploy)) return mutate('deploy', {environment:deploy});
  switch (action) {
    case 'start': {
      const provider = $('#model-provider').value;
      if (startBlocker(provider)) return;
      const database = $('#use-postgres').checked ? 'postgres' : 'ephemeral';
      const autopilot = $('#use-autopilot')?.checked === true;
      return mutate('start', {model_provider:provider,execution_mode:'swarm',database,autopilot});
    }
    case 'runtime-refresh': return loadRuntime();
    case 'approve':
    case 'autopilot':
    case 'retry': return mutate(action, {});
    case 'close': {
      const previous = new URLSearchParams(history.state?.taskList);
      const id = state.selected;
      closeTask(previous.get('filter') || 'all', previous.get('environment') || 'all', previous.get('q') || '');
      state.focusListTask = id;
      focusReturningTask();
      return;
    }
    case 'all-logs':
      state.stage = null;
      return renderPanel();
    case 'retry-files':
      state.filesKey = null;
      return loadFiles();
    case 'copy':
      try {
        await navigator.clipboard.writeText(state.files.find(f => f.path === state.file)?.content || '');
        notify('Код скопирован');
      } catch {
        notify('Не удалось скопировать. Выделите код вручную.');
      }
  }
});
document.addEventListener('change', event => {
  if (event.target.id === 'model-provider') {
    state.draftProvider = event.target.value;
    renderDetail();
  }
  if (event.target.id === 'use-postgres') state.draftDatabase = event.target.checked;
  if (event.target.id === 'use-autopilot') state.draftAutopilot = event.target.checked;
  if (event.target.id === 'runtime-environment') {
    state.runtimeEnv = event.target.value;
    loadRuntime();
  }
});
document.addEventListener('keydown', event => {
  if (!event.target.matches('[role=tab]') || !['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
  event.preventDefault();
  const tabs = [...document.querySelectorAll('[role=tab]')];
  const index = tabs.indexOf(event.target);
  const offset = event.key === 'ArrowRight' ? 1 : -1;
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + offset + tabs.length) % tabs.length;
  selectTab(tabs[next].dataset.tab, true);
});
async function poll() {
  try {
    await refresh();
  } finally {
    setTimeout(poll, 3500);
  }
}
function restoreLocation() {
  const params = new URLSearchParams(location.search);
  const task = params.get('task');
  if (task && /^[a-z0-9-]{1,48}$/.test(task)) {
    const tab = params.get('tab');
    const destination = taskTabs.concat(extraTabs).some(([id]) => id === tab) ? tab : 'internals';
    if (state.view === 'tasks' && state.selected === task && state.task) {
      state.tab = destination;
      state.stage = null;
      renderDetail(false);
      if (destination === 'code') loadFiles();
      return;
    }
    setView('tasks');
    selectTask(task, destination);
    return;
  }
  state.taskVersion++;
  Object.assign(state, {selected:null,task:null,taskLoading:false,actionError:null});
  const view = params.get('view');
  if (params.get('system') === 'substrate') {
    setView('services');
    $('#substrate-checks').scrollIntoView({block:'start'});
  } else if (['guide','services','repositories','tasks'].includes(view)) {
    if (view === 'tasks') {
      $('#search').value = params.get('q') || '';
      const filter = $('#filter');
      const environment = $('#environment-filter');
      filter.value = [...filter.options].some(option => option.value === params.get('filter')) ? params.get('filter') : 'all';
      environment.value = Object.hasOwn(envNames,params.get('environment')) ? params.get('environment') : 'all';
      renderTasks();
    }
    setView(view);
    if (view === 'tasks' && params.get('create') === '1') showCreateForm();
    if (view === 'repositories') refreshRepositoryWorkspace();
  } else {
    setView('overview');
  }
}
window.addEventListener('popstate', restoreLocation);
restoreLocation();
poll();
