const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require(process.env.FACTORY_PLAYWRIGHT ||
  '/home/stanislavgrid/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');

const liveStatus = {
  components:[{name:'E2B',status:'ready'},{name:'OpenChoreo',status:'ready'},{name:'Agent Substrate',status:'ready'}],
  e2b:{configured:true,available:true,detail:'SDK и ключ найдены',dashboard_url:'http://127.0.0.1:13001'},
  model:{name:'qwen3:4b',available:true},
  openai_model:{name:'gpt-6-sol',connected:true},
  deployment:{available:true}
};

async function serveAssets() {
  const assets = new Map([
    ['/',['index.html','text/html; charset=utf-8']],
    ['/static/app.js',['app.js','text/javascript']],
    ['/static/styles.css',['styles.css','text/css']],
    ['/static/cloud-ru-logo.svg',['cloud-ru-logo.svg','image/svg+xml']],
    ['/static/vinzavod-logo.svg',['vinzavod-logo.svg','image/svg+xml']]
  ]);
  const server = http.createServer(async (request, response) => {
    const file = assets.get(new URL(request.url, 'http://localhost').pathname);
    if (!file) return response.writeHead(404).end();
    response.setHeader('Content-Type', file[1]);
    response.end(await fs.readFile(path.join(__dirname,file[0])));
  });
  await new Promise((resolve,reject) => server.once('error',reject).listen(0,'127.0.0.1',resolve));
  return server;
}

async function mockStatus(page, status) {
  // Reject unhandled API requests even when testing a separately built portal.
  await page.route('**/api/**', route => route.fulfill({status:404,json:{detail:'Unexpected test API request'}}));
  await page.route('**/api/status', route => route.fulfill({json:status}));
  await page.route('**/api/infrastructure', route => route.fulfill({json:{environments:[
    {name:'development',workloads:[{name:'api',ready:true}]},
    {name:'staging',workloads:[]}, {name:'production',workloads:[]}
  ]}}));
  await page.route('**/api/tasks', route => route.fulfill({json:[]}));
}

async function verifyRepositoryWorkspace(browser, base) {
  const page = await browser.newPage({viewport:{width:390,height:850}});
  page.setDefaultTimeout(8000);
  try {
    await mockStatus(page, liveStatus);
    const sha = 'a'.repeat(40);
    const repo = {name:'example',full_name:'stasgrid/example',default_branch:'main',html_url:'https://github.com/stasgrid/example'};
    let writable = false;
    let accessError = false;
    let removedSource = false;
    let created = false;
    let attempts = 0;
    await page.route('**/api/repositories**', async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/capabilities')) return accessError ?
        route.fulfill({status:503,json:{detail:'Доступ временно недоступен'}}) :
        route.fulfill({json:{branch_creation:writable}});
      if (path === '/api/repositories') return route.fulfill({json:{owner:'stasgrid',repositories:[repo]}});
      const branch = {name:'feature/ui',sha,html_url:repo.html_url+'/tree/feature/ui'};
      if (request.method() === 'POST') {
        attempts++;
        if (request.postDataJSON().source_branch === 'release/old') {
          removedSource = true;
          return route.fulfill({status:409,json:{detail:'Исходная ветка не найдена'}});
        }
        assert.deepEqual(request.postDataJSON(),{source_branch:'main',source_sha:sha,name:'feature/ui'});
        if (attempts === 1) return route.fulfill({status:409,json:{detail:'Ветка с таким именем уже существует'}});
        created = true;
        return route.fulfill({status:201,json:branch});
      }
      const branches = [{name:'main',sha}, ...(!removedSource ? [{name:'release/old',sha:'b'.repeat(40)}] : []),
        ...(created ? [branch] : [])];
      return route.fulfill({json:{branches}});
    });
    await page.goto(base+'/?view=repositories');
    await page.getByRole('heading',{name:'Репозитории',exact:true}).waitFor({timeout:4000});
    await page.getByRole('button',{name:'Использовать ветку main в задаче'}).waitFor();
    const createBranch = page.getByRole('button',{name:'Создать ветку',exact:true});
    assert.equal(await createBranch.isDisabled(),true);
    accessError = true;
    await page.getByRole('button',{name:'Обновить репозитории'}).click();
    await page.getByRole('alert').filter({hasText:'Не удалось проверить доступ на запись'}).waitFor({timeout:4000});
    assert.notEqual(await page.locator('#github-access').textContent(),'Только чтение');
    accessError = false;
    writable = true;
    await page.getByRole('button',{name:'Обновить репозитории'}).click();
    const name = page.getByLabel('Имя новой ветки');
    await name.fill('feature/ui');
    await createBranch.click();
    await page.getByRole('alert').filter({hasText:'Ветка с таким именем уже существует'}).waitFor();
    await createBranch.click();
    await page.getByRole('link',{name:'Открыть созданную ветку в GitHub'}).waitFor();
    await page.locator('#source-branch').selectOption('release/old');
    await name.fill('feature/after-deletion');
    await createBranch.click();
    await page.getByRole('alert').filter({hasText:'Исходная ветка не найдена'}).waitFor();
    await page.getByRole('button',{name:'Использовать ветку release/old в задаче'}).waitFor({state:'hidden'});
    await page.waitForFunction(()=>!document.querySelector('#branch-fields').disabled);
    assert.equal(await page.locator('#source-branch').inputValue(),'');
    assert.equal(await page.locator('#source-branch').evaluate(node=>node.checkValidity()),false);
    const useBranch = page.getByRole('button',{name:'Использовать ветку feature/ui в задаче'});
    await useBranch.waitFor();
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
    await useBranch.click();
    assert.equal(await page.locator('#repository-branch').inputValue(),'feature/ui');
    assert.equal(await page.locator('#repository-name').inputValue(),'example');
    assert.equal(await page.locator('#repository-branch option:checked').getAttribute('data-sha'),sha);
  } finally {
    await page.close();
  }
}

async function verifyE2BFlow(browser, base) {
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const status = structuredClone(liveStatus);
  status.e2b = {configured:false,available:false,detail:'Ключ E2B отсутствует'};
  status.openai_model.connected = false;
  const task = {
    id:'ui-validation',title:'Проверка интерфейса',slug:'ui-validation',prompt:'Сервис проверки интерфейса',
    status:'draft',agent_runtime:'e2b',agent:{name:'E2B',model:'qwen3:4b'},
    execution_mode:'swarm',model_provider:'ollama',updated_at:'2026-11-18T10:00:00Z',
    files:[],deployments:[],logs:[],stages:[]
  };
  let created = false;
  let firstStart = true;
  const starts = [];
  const deployments = [];
  try {
    await mockStatus(page, status);
    await page.route('**/api/tasks**', async route => {
      const request = route.request();
      const url = new URL(request.url());
      const body = request.postDataJSON();
      switch (url.pathname) {
        case '/api/tasks':
          if (request.method() === 'GET') return route.fulfill({json:created ? [task] : []});
          assert.equal(body.start,false);
          assert.equal(body.slug,'ui-validation');
          assert.equal(body.execution_mode,'swarm');
          assert.equal(body.model_provider,'codex');
          assert.equal(body.repository,undefined);
          created = true;
          break;
        case '/api/tasks/ui-validation/start':
          if (firstStart) {
            firstStart = false;
            return route.fulfill({status:503,json:{detail:'Проверьте подключение в разделе «Системы».'}});
          }
          starts.push(body);
          Object.assign(task,{
            ...body,status:'review',agent:{name:'E2B',model:'openai/gpt-6-sol'},
            validation:{runtime:'e2b',ok:true,sandbox_id:'sbx-health',health_status:200},
            swarm:[{id:'server',status:'done',sandbox_id:'sbx-server'}],
            files:[{path:'index.html',content:'<h1>Привет</h1>'}],
            stages:[{name:'Разработка',status:'complete'}],
            logs:[{time:task.updated_at,stage:'agent',message:'Изолированный запуск <script>unsafe()</script>'}]
          });
          break;
        case '/api/tasks/ui-validation/approve':
          assert.deepEqual(body,{});
          Object.assign(task,{status:'building',approved_at:'2026-11-18T10:01:00Z'});
          break;
        case '/api/tasks/ui-validation/deploy':
          deployments.push(body.environment);
          task.status = 'deploying';
          break;
        case '/api/tasks/ui-validation/files':
          return route.fulfill({json:{files:task.files}});
        case '/api/tasks/ui-validation/diff':
          return route.fulfill({json:{diff:'+++ index.html\n+<h1>Привет</h1>',repository:{branch:'agent/ui-validation',commit:'abcdef123456789',type:'local'}}});
        case '/api/tasks/ui-validation/runtime-logs':
          return route.fulfill({json:{logs:'Application started <script>unsafe()</script>'}});
        case '/api/tasks/ui-validation':
          break;
        default:
          throw new Error(`Unexpected task request ${url.pathname}`);
      }
      await route.fulfill({json:task});
    });
    const refresh = async () => {
      const changed = page.waitForResponse('**/api/status');
      await page.getByRole('button',{name:'Обновить данные'}).click();
      await changed;
    };
    await page.goto(base+'/');
    await page.getByText('Подключено к фабрике',{exact:true}).waitFor();
    await page.getByRole('list',{name:'От задачи до приложения'}).waitFor();
    const readiness = page.getByRole('region',{name:'Готовность фабрики'});
    assert.equal(await readiness.isVisible(),false);
    await page.locator('#operations-panel > summary').click();
    await readiness.getByText('Подключите E2B',{exact:true}).waitFor();
    await readiness.getByRole('button',{name:/E2B.*Подключите E2B/}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Новая задача',exact:true}).count(),1);
    await page.getByRole('button',{name:/На проверке/}).click();
    assert.equal(await page.getByLabel('Фильтр статуса').inputValue(),'review');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'tasks-heading');
    await page.getByRole('button',{name:'Новая задача',exact:true}).click();
    assert.equal(await page.getByLabel('Название',{exact:true}).evaluate(node=>node === document.activeElement),true);
    await page.getByLabel('Название',{exact:true}).fill(task.title);
    await page.getByLabel('Что приложение должно делать?').fill(task.prompt);
    assert.equal(await page.locator('#slug').isVisible(),false);
    await page.getByText('Дополнительные настройки',{exact:true}).click();
    await page.locator('#slug').fill(task.slug);
    await page.getByRole('button',{name:'Создать задачу',exact:true}).click();
    const start = page.getByRole('button',{name:'Запустить разработку'});
    await start.waitFor();
    assert.equal(created,true);
    assert.equal(await start.isDisabled(),true);
    const provider = page.getByLabel('Модель',{exact:true});
    assert.equal(await provider.inputValue(),'ollama');
    assert.equal(await provider.locator('option[value=openai]').isDisabled(),true);
    await page.getByRole('button',{name:'Подключите E2B'}).click();
    await page.getByRole('link',{name:'Инструкция по установке E2B Embed'}).waitFor();
    await page.getByText('~/.config/software-factory/e2b-embed-key',{exact:true}).waitFor();
    await page.getByText('0600',{exact:true}).waitFor();
    assert.equal(await page.locator('input[type=password]').count(),0);
    await page.getByRole('button',{name:'Задачи',exact:true}).click();
    await page.getByRole('button',{name:`Открыть задачу ${task.title}`}).click();
    await start.waitFor();
    assert.equal(starts.length,0);
    await page.getByRole('button',{name:'Контрольный центр',exact:true}).click();
    await page.getByRole('region',{name:'Требует внимания'}).getByText(task.title,{exact:true}).waitFor();
    await page.getByRole('region',{name:'Требует внимания'}).getByRole('button',{name:`Настроить запуск · ${task.title}`}).click();
    await start.waitFor();

    status.e2b = structuredClone(liveStatus.e2b);
    status.openai_model.connected = true;
    status.model.available = false;
    await refresh();
    await page.locator('#start-blocker').filter({hasText:'Запустите Ollama и проверьте модель'}).waitFor();
    assert.equal(await provider.inputValue(),'ollama');
    assert.equal(await start.isDisabled(),true);
    status.model.available = true;
    await refresh();
    await page.waitForFunction(()=>!document.querySelector('[data-action=start]').disabled);
    assert.equal(await provider.inputValue(),'ollama');
    await page.getByText('Сервер и интерфейс готовятся отдельно. Локальная модель обрабатывает запросы по очереди.',{exact:true}).waitFor();
    await provider.selectOption('openai');
    await page.getByText('Сервер и интерфейс готовятся параллельно.',{exact:true}).waitFor();
    await page.getByLabel('PostgreSQL',{exact:false}).check();
    await start.click();
    await page.getByRole('alert').filter({hasText:'в разделе «Настройки»'}).waitFor();
    await start.click();
    const nextStep = page.getByRole('region',{name:'Следующий шаг'});
    const approve = nextStep.getByRole('button',{name:'Одобрить и выпустить',exact:true});
    await approve.waitFor();
    await nextStep.getByText('Проверьте результат',{exact:true}).waitFor();
    assert.deepEqual(starts,[{model_provider:'openai',execution_mode:'swarm',database:'postgres',autopilot:true}]);
    const team = page.getByRole('region',{name:'Команда E2B'});
    for (const role of ['Архитектор','Сервер','Интерфейс','Проверяющий']) await team.getByText(role,{exact:true}).waitFor();
    await team.getByText('sbx-server',{exact:true}).waitFor();
    await team.getByText('openai/gpt-6-sol',{exact:false}).waitFor();
    assert.equal(await team.getByText('Песочница',{exact:false}).count(),1);
    await team.getByText('Сервер и интерфейс готовятся параллельно.',{exact:true}).waitFor();
    task.model_provider = 'ollama';
    task.agent.model = 'qwen3:4b';
    await refresh();
    await team.getByText('Сервер и интерфейс готовятся отдельно. Локальная модель обрабатывает запросы по очереди.',{exact:true}).waitFor();
    assert.equal(await page.getByText('OpenHands',{exact:false}).filter({visible:true}).count(),0);
    await nextStep.getByRole('button',{name:'Посмотреть проверки',exact:true}).click();
    await page.getByRole('tab',{name:'Проверки',exact:true,selected:true}).waitFor();
    await page.getByText('sbx-health',{exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:/20 проверок/}).count(),0);
    await page.getByRole('tab',{name:'Команда'}).click();
    await page.locator('.more-tabs summary').click();
    await page.getByRole('button',{name:'Журнал',exact:true}).click();
    assert.match(await page.locator('.log-message').first().textContent(),/<script>/);
    await page.locator('.more-tabs summary').click();
    await page.getByRole('button',{name:'Изменения',exact:true}).click();
    await page.getByText('Локальный Git-репозиторий',{exact:true}).waitFor();
    await page.getByRole('tab',{name:'Код'}).click();
    assert.match(await page.locator('.code').textContent(),/<h1>Привет/);
    assert.equal(await page.getByRole('link',{name:/Скачать код/}).getAttribute('href'),'/api/tasks/ui-validation/source.zip');

    await page.getByRole('tab',{name:'Выпуск'}).click();
    const dev = page.locator('[data-deploy=development]');
    const test = page.locator('[data-deploy=staging]');
    const prod = page.locator('[data-deploy=production]');
    assert.equal(await dev.isDisabled(),true);
    await page.getByText('Сначала одобрите код и дождитесь сборки.',{exact:true}).first().waitFor();
    await approve.click();
    await page.waitForFunction(()=>document.querySelector('.detail-actions').textContent.includes('Сборка'));
    const running = environment => ({environment,status:'running',release:'app-v1',url:`/apps/ui-validation/${environment}/`});
    Object.assign(task,{status:'failed',image:'registry/app:1'});
    await refresh();
    await page.waitForFunction(()=>!document.querySelector('[data-deploy=development]').disabled);
    assert.equal(await test.isDisabled(),true);
    await dev.click();
    await page.waitForFunction(()=>document.querySelector('.detail-actions').textContent.includes('Развёртывание'));
    Object.assign(task,{status:'running',deployments:[running('development')],deployment_errors:{staging:'Стенд не прошёл проверку'}});
    await refresh();
    const preview = page.getByRole('link',{name:/Открыть приложение/}).first();
    await preview.waitFor();
    assert.equal(new URL(await preview.getAttribute('href')).pathname,'/apps/ui-validation/development/');
    await page.getByRole('button',{name:'Контрольный центр',exact:true}).click();
    await page.getByRole('region',{name:'Требует внимания'}).getByText(task.title,{exact:true}).waitFor();
    const latest = page.getByRole('article',{name:'Выпуск приложения'});
    await latest.getByText('Ошибка выпуска',{exact:true}).waitFor();
    await latest.getByRole('button',{name:'Открыть выпуск'}).click();
    await test.waitFor();
    await page.getByRole('list',{name:'Порядок выпуска'}).getByText('Стенд не прошёл проверку',{exact:true}).waitFor();
    assert.equal(await test.isDisabled(),true,'A running dev preview is insufficient for promotion');
    await page.getByRole('list',{name:'Порядок выпуска'}).getByText('Дождитесь успешных проверок в среде «Разработка».',{exact:true}).waitFor();
    task.deployments[0].tests_passed = true;
    task.deployments[0].checks = [{name:'health',status:200}];
    task.deployment_errors.development = 'Повторный выпуск в dev завершился ошибкой';
    await refresh();
    await page.locator('#blocker-staging').filter({hasText:'Повторите выпуск в среде «Разработка»'}).waitFor();
    assert.equal(await test.isDisabled(),true);
    delete task.deployment_errors.development;
    await refresh();
    await page.waitForFunction(()=>!document.querySelector('[data-deploy=staging]').disabled);
    assert.equal(await prod.isDisabled(),true);
    status.deployment.available = false;
    await refresh();
    await page.locator('#blocker-staging').filter({hasText:'OpenChoreo'}).waitFor();
    assert.equal(await test.isDisabled(),true);
    status.deployment.available = true;
    await refresh();
    await test.click();
    await page.waitForFunction(()=>document.querySelector('.detail-actions').textContent.includes('Развёртывание'));
    task.status = 'running';
    task.deployment_errors = {};
    task.deployments.push({...running('staging'),tests_passed:true,checks:[]});
    task.deployment_errors.staging = 'Повторный выпуск на стенд завершился ошибкой';
    await refresh();
    await page.locator('#blocker-production').filter({hasText:'Повторите выпуск в среде «Стенд»'}).waitFor();
    assert.equal(await prod.isDisabled(),true);
    delete task.deployment_errors.staging;
    await refresh();
    await page.waitForFunction(()=>!document.querySelector('[data-deploy=production]').disabled);
    await prod.click();
    assert.deepEqual(deployments,['development','staging','production']);
    await page.locator('.more-tabs summary').click();
    await page.getByRole('button',{name:'Логи приложения',exact:true}).click();
    await page.getByText('Application started',{exact:false}).waitFor();
    assert.equal(await page.locator('#runtime-output script').count(),0);
    await page.route('**/runtime-logs?*', route => route.fulfill({status:404,json:{detail:'Среда не развёрнута'}}));
    await page.getByRole('button',{name:'Обновить логи'}).click();
    await page.locator('#runtime-output').filter({hasText:'Среда не развёрнута'}).waitFor();
    await page.setViewportSize({width:360,height:800});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await page.route('**/api/status', route => route.fulfill({status:503,json:{detail:'Сервис временно недоступен'}}));
    await refresh();
    await page.getByRole('alert').filter({hasText:'Сервис временно недоступен'}).waitFor();
    assert.deepEqual(errors,[]);
  } finally {
    await page.close();
  }
}

async function verifyHistoricTask(browser, base) {
  const page = await browser.newPage({viewport:{width:390,height:844}});
  page.setDefaultTimeout(8000);
  try {
    await mockStatus(page, liveStatus);
    const task = {
      id:'62bafb7b06e3',title:'График дежурств',status:'review',agent:{name:'OpenHands',model:'openai/example'},
      execution_mode:'swarm',files:[{path:'app.py',content:''}],
      validation:{runtime:'agent-substrate-gvisor',ok:true,actor:'legacy-actor'},
      deployments:[]
    };
    await page.route('**/api/tasks/62bafb7b06e3', route => route.fulfill({json:task}));
    let runs = 0;
    await page.route('**/api/tasks/62bafb7b06e3/parallel-checks', route => {
      runs++;
      task.parallel_checks = {status:'complete',checks:[{index:1,status:'passed',actor:'legacy-check'}]};
      return route.fulfill({json:task});
    });
    await page.goto(base+'/?view=guide');
    const guide = page.getByRole('region',{name:'Как работает фабрика'});
    await guide.getByText(/команда из пяти ролей/).waitFor();
    await guide.getByText(/песочницах E2B/).first().waitFor();
    await page.goto(base+'/?task=62bafb7b06e3&tab=checks');
    await page.getByRole('heading',{name:'Проверки Agent Substrate'}).waitFor();
    await page.getByRole('button',{name:'Запустить 20 проверок'}).click();
    await page.getByText('legacy-check',{exact:true}).waitFor();
    assert.equal(runs,1);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  } finally {
    await page.close();
  }
}

async function verifySingleTaskPromotion(browser, base) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8000);
  try {
    await mockStatus(page, liveStatus);
    const task = {
      id:'single',title:'Задача одного агента',status:'running',execution_mode:'single',
      image:'registry/app:1',approved_at:'2026-11-18T10:01:00Z',
      deployments:[{environment:'development',status:'running'}]
    };
    await page.route('**/api/tasks/single', route => route.fulfill({json:task}));
    const staging = page.locator('[data-deploy=staging]');
    await page.goto(base+'/?task=single&tab=deploy');
    await page.waitForFunction(()=>!document.querySelector('[data-deploy=staging]')?.disabled &&
      !!document.querySelector('[data-deploy=staging]'));
    task.agent_runtime = 'e2b';
    task.agent = {name:'E2B',model:'qwen3:4b'};
    await page.reload();
    await staging.waitFor();
    await page.getByText('Подключено к фабрике',{exact:true}).waitFor();
    assert.equal(await staging.isDisabled(),true,'E2B requires the prior environment checks in single mode');
    Object.assign(task.deployments[0],{status:'failed',tests_passed:true});
    await page.reload();
    await page.getByText('Подключено к фабрике',{exact:true}).waitFor();
    assert.equal(await staging.isDisabled(),true,'Prior checks must belong to a running release');
    await page.getByRole('tab',{name:'Обзор',exact:true}).click();
    assert.equal(await page.getByRole('region',{name:'Команда E2B'}).count(),0);
  } finally {
    await page.close();
  }
}

async function verifyControlRoom(browser, base) {
  const page = await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(4300);
  try {
    await mockStatus(page, liveStatus);
    const records = [
      {id:'review1',title:'Код ждёт решения',status:'review',updated_at:'2026-11-19T12:05:00Z',
        logs:[{time:'2026-11-19T12:05:00Z',stage:'review',message:'Артефакты готовы'}]},
      {id:'failed1',title:'Сервис с ошибкой',status:'failed',updated_at:'2026-11-19T12:04:00Z',error:'Сборка прервана'},
      {id:'working1',title:'Приложение в работе',status:'generating',updated_at:'2026-11-19T12:03:00Z',
        agent_runtime:'e2b', execution_mode:'swarm',
        swarm:[{id:'analyst',status:'done',sandbox_id:'sbx-analyst'}, {id:'server',status:'running',sandbox_id:'sbx-server'},
          {id:'ui',status:'running'}, {id:'reviewer',status:'queued'}]},
      {id:'prod1',title:'Запуск на стенде не удался',status:'running',image:'factory/test',approved_at:'now',
        updated_at:'2026-11-19T12:00:00Z',deployment_errors:{staging:'Не прошла проверка'},
        deployments:[{environment:'development',status:'running'}]},
      {id:'build1',title:'Образ не собрался',status:'failed',approved_at:'now',
        updated_at:'2026-11-19T12:03:30Z',deployment_errors:{development:'Сборка прервана'}},
      ...Array.from({length:3}, (_, index) => ({id:`older-${index}`,title:`Предыдущий сбой ${index}`,
        status:'failed',updated_at:'2026-11-19T11:00:00Z',error:'Сервис остановился'})),
    ];
    let unavailable = false;
    await page.route('**/api/tasks', route => unavailable ?
      route.fulfill({status:503,json:{detail:'Хранилище задач недоступно'}}) : route.fulfill({json:records}));
    await page.route('**/api/tasks/working1', route => route.fulfill({json:records[2]}));
    await page.goto(base+'/');
    await page.getByRole('heading',{name:'Контрольный центр',exact:true}).waitFor();
    const workflow = page.getByRole('list',{name:'От задачи до приложения'});
    assert.deepEqual(await workflow.locator('strong').allTextContents(),['Задача','AI-команда','Песочницы E2B','DevOps-агент']);
    await page.locator('#operations-panel > summary').click();
    await page.getByRole('button',{name:'Разработка 1',exact:true}).waitFor();
    const active = page.getByRole('region',{name:'Сейчас в работе'});
    await active.getByText('Приложение в работе',{exact:true}).waitFor();
    const roles = active.getByRole('list',{name:'Роли команды'});
    assert.match(await roles.locator('li').nth(1).innerText(),/Сервер\s+В работе/);
    assert.match(await roles.locator('li').nth(2).innerText(),/Интерфейс\s+Ожидает/);
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
    assert.equal(await page.evaluate(()=>document.querySelector('#latest-release').getBoundingClientRect().top <
      document.querySelector('#overview-next').getBoundingClientRect().top),true,'The app link should come before the attention queue on mobile');
    await active.getByRole('button',{name:'Открыть команду · Приложение в работе'}).click();
    await page.getByRole('tab',{name:'Команда',selected:true}).waitFor();
    const terminal = page.getByRole('link',{name:'Терминал роли «Сервер»',exact:true});
    assert.equal(await terminal.getAttribute('href'),'http://127.0.0.1:13001/sandboxes/sbx-server/terminal');
    await page.goBack();
    const queue = page.getByRole('region',{name:'Требует внимания'});
    await queue.getByText('Сервис с ошибкой',{exact:true}).waitFor();
    await queue.getByText('Запуск на стенде не удался',{exact:true}).waitFor();
    assert.match(await queue.locator('li').first().innerText(),/Сервис с ошибкой/);
    const buildFailure = queue.locator('li').filter({hasText:'Образ не собрался'});
    await buildFailure.getByText('Сбой сборки',{exact:true}).waitFor();
    await buildFailure.locator('time').filter({hasText:'Обновлено'}).waitFor();
    const featured = page.getByRole('article',{name:'Выпуск приложения'});
    await featured.getByText('Запуск на стенде не удался',{exact:true}).waitFor();
    await page.getByRole('region',{name:'Журнал событий'}).getByText('Код ждёт решения',{exact:true}).waitFor();
    const environments = page.getByRole('region',{name:'Среды выпуска'});
    await environments.getByRole('button',{name:/Разработка/}).click();
    assert.equal(await page.getByLabel('Среда выпуска').inputValue(),'development');
    await page.locator('#task-list').getByText('Запуск на стенде не удался',{exact:true}).waitFor();
    assert.equal(await page.locator('#task-list').getByText('Код ждёт решения',{exact:true}).count(),0);
    await page.goBack();
    await page.getByRole('heading',{name:'Контрольный центр',exact:true}).waitFor();
    const reviewAction = queue.getByRole('button',{name:'Проверить результат · Код ждёт решения'});
    await reviewAction.focus();
    await page.waitForFunction(()=>document.querySelector('.operator-queue').scrollTop > 0);
    records[1].error = 'Обновлённая причина сбоя';
    await page.evaluate(()=>document.querySelector('#refresh').click());
    await queue.getByText('Обновлённая причина сбоя',{exact:true}).waitFor();
    assert.equal(await reviewAction.evaluate(button=>{
      const target=button.getBoundingClientRect(), list=button.closest('.operator-queue').getBoundingClientRect();
      return document.activeElement === button && target.top >= list.top && target.bottom <= list.bottom;
    }),true);
    unavailable = true;
    await page.evaluate(()=>document.querySelector('#refresh').click());
    await page.getByText('Список задач устарел',{exact:true}).waitFor();
    assert.equal(await queue.getByRole('button').count(),0);
    assert.equal(await active.getByRole('button',{name:/Открыть команду/}).count(),0);
    assert.equal(await queue.getByRole('heading',{name:'Требует внимания'}).evaluate(heading=>heading === document.activeElement),true);
  } finally {
    await page.close();
  }
}

async function verifyOperatorResilience(browser, base) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8500);
  let holdDetail = false, releaseDetail, detailStarted;
  const heldDetail = new Promise(resolve => { releaseDetail = resolve; });
  const waitingForDetail = new Promise(resolve => { detailStarted = resolve; });
  try {
    const status = structuredClone(liveStatus);
    await mockStatus(page,status);
    const task = {id:'legacychecks',title:'Проект на ревью',status:'review',execution_mode:'swarm',stages:[{name:'Ревью',status:'running'}],
      updated_at:'2026-11-19T12:00:00Z',files:[{path:'app.py',content:'pass'},{path:'index.html',content:'<p>Test</p>'}]};
    let reads = 0;
    await page.route('**/api/tasks/legacychecks', async route => {
      if (holdDetail) {
        detailStarted();
        await heldDetail;
      }
      if (++reads === 1) {
        await new Promise(resolve => setTimeout(resolve,220));
        return route.fulfill({status:503,json:{detail:'Задача временно недоступна'}});
      }
      return route.fulfill({json:task});
    });
    await page.route('**/api/tasks/legacychecks/files', route => route.fulfill({json:{files:task.files}}));
    await page.route('**/api/tasks/legacychecks/approve', route =>
      route.fulfill({status:409,json:{detail:'Одобрение отклонено сервером'}}));
    await page.goto(base+'/?task=legacychecks');
    await page.getByText('Задача временно недоступна',{exact:true}).first().waitFor();
    await page.getByRole('heading',{name:task.title,exact:true}).waitFor();
    await page.getByRole('button',{name:'Одобрение: Ждёт решения',exact:true}).waitFor();
    await page.getByRole('button',{name:/Одобрить и выпустить/}).click();
    const operatorError = page.getByRole('alert').filter({hasText:'Одобрение отклонено сервером'});
    await operatorError.waitFor();
    await page.getByRole('button',{name:'Обновить данные'}).click();
    assert.equal(await operatorError.isVisible(),true);
    await page.getByRole('tab',{name:'Код',exact:true}).click();
    const file = page.getByRole('button',{name:/index\.html/});
    await file.focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(()=>document.querySelector('.code')?.textContent.includes('<p>Test</p>'));
    assert.equal(await file.evaluate(node=>node === document.activeElement),true);
    const summary = page.locator('.more-tabs summary');
    await summary.press('Enter');
    task.title = 'Проект обновился';
    await page.getByRole('heading',{name:task.title,exact:true}).waitFor();
    assert.equal(await summary.evaluate(node=>node === document.activeElement),true);
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.dataset.tab),'diff');
    task.title = 'Проект снова обновился';
    await page.getByRole('heading',{name:task.title,exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>document.activeElement.dataset.tab),'diff');
    task.parallel_checks = {status:'running',checks:[]};
    await page.getByRole('button',{name:'Обновить данные'}).click();
    await page.locator('[data-action=approve][disabled]').waitFor();
    holdDetail = true;
    await page.getByRole('button',{name:'Обновить данные'}).click();
    await waitingForDetail;
    status.deployment.available = false;
    await page.getByRole('button',{name:'Контрольный центр',exact:true}).click();
    await page.locator('#operations-panel > summary').click();
    await page.getByRole('region',{name:'Готовность фабрики'}).getByText('Выпуск недоступен',{exact:true}).waitFor();
  } finally {
    releaseDetail();
    await page.close();
  }
}

async function verifyApprovalWhileFilesLoad(browser, base) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8500);
  let finishFiles;
  const delayedFiles = new Promise(resolve => { finishFiles = resolve; });
  try {
    await mockStatus(page,liveStatus);
    const task = {id:'approvalrace',status:'review',title:'Выпуск во время загрузки',updated_at:'2026-11-19T12:40:00Z',
      files:[{path:'app.py',content:'pass'}]};
    await page.route('**/api/tasks/approvalrace', route => route.fulfill({json:task}));
    await page.route('**/api/tasks/approvalrace/files', async route => {
      await delayedFiles;
      await route.fulfill({json:{files:task.files}});
    });
    await page.route('**/api/tasks/approvalrace/approve', route => {
      task.status = 'building';
      return route.fulfill({json:task});
    });
    await page.goto(base+'/?task=approvalrace&tab=code');
    await page.getByRole('button',{name:/Одобрить и выпустить/}).click();
    await page.locator('.detail-actions .badge').getByText('Сборка',{exact:true}).waitFor();
    task.status = 'running';
    await page.locator('.detail-actions .badge').getByText('Запущено',{exact:true}).waitFor();
  } finally {
    finishFiles();
    await page.close();
  }
}

async function verifyApprovalErrorAcrossBack(browser, base) {
  const page = await browser.newPage();
  page.setDefaultTimeout(8500);
  let rejectApproval;
  const delayedApproval = new Promise(resolve => { rejectApproval = resolve; });
  try {
    await mockStatus(page,liveStatus);
    const task = {id:'historytask',status:'review',title:'Ошибка при смене вкладки',execution_mode:'swarm',files:[]};
    await page.route('**/api/tasks/historytask', route => route.fulfill({json:task}));
    await page.route('**/api/tasks/historytask/approve', async route => {
      await delayedApproval;
      await route.fulfill({status:409,json:{detail:'Выпуск уже занят'}});
    });
    await page.goto(base+'/?task=historytask');
    await page.getByRole('tab',{name:'Проверки',exact:true}).click();
    const request = page.waitForRequest('**/api/tasks/historytask/approve');
    await page.getByRole('button',{name:/Одобрить и выпустить/}).click();
    await request;
    await page.goBack();
    await page.getByRole('tab',{name:'Команда',exact:true,selected:true}).waitFor();
    rejectApproval();
    await page.locator('#task-action-error').getByText('Выпуск уже занят',{exact:true}).waitFor();
  } finally {
    rejectApproval();
    await page.close();
  }
}

async function main() {
  const suppliedBase = process.env.FACTORY_WEB_TEST_URL;
  const server = suppliedBase ? null : await serveAssets();
  const base = suppliedBase || `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({executablePath:process.env.FACTORY_CHROME || '/usr/bin/google-chrome',headless:true});
  try {
    const checks = [verifyControlRoom,verifyOperatorResilience,verifyApprovalWhileFilesLoad,verifyApprovalErrorAcrossBack,verifyE2BFlow,verifyHistoricTask,
      verifyRepositoryWorkspace,verifySingleTaskPromotion];
    const results = await Promise.allSettled(checks.map(check => check(browser,base)));
    for (const [index,result] of results.entries()) {
      if (result.status === 'rejected') {
        console.error(checks[index].name,result.reason);
        process.exitCode = 1;
      } else console.log(`PASS ${checks[index].name}`);
    }
  } finally {
    await browser.close();
    server?.close();
  }
}
main().catch(error => {
  console.error(error);
  process.exit(1);
});
