const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require(process.env.FACTORY_PLAYWRIGHT ||
  '/home/stanislavgrid/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');

const liveStatus = {
  kata:{configured:true,available:true,detail:'Пул готов'},
  components:[{name:'Kata Agent Sandbox',status:'ready'},{name:'OpenChoreo',status:'ready'},{name:'Agent Substrate',status:'ready'}],
  model:{name:'qwen3:4b',available:true},
  openai_model:{name:'gpt-6-sol',connected:true},
  deployment:{available:true}
};

async function serveAssets() {
  const assets = new Map([
    ['/control-center',['enterprise-control-center.html','text/html; charset=utf-8']],
    ['/',['index.html','text/html; charset=utf-8']],
    ['/static/app.js',['app.js','text/javascript']],
    ['/static/styles.css',['styles.css','text/css']],
    ['/static/manrope.ttf',['manrope.ttf','font/ttf']],
    ['/static/cloud-ru-logo.svg',['cloud-ru-logo.svg','image/svg+xml']],
    ['/static/vinzavod-logo.svg',['vinzavod-logo.svg','image/svg+xml']]
  ]);
  const server = http.createServer(async (request, response) => {
    const url = new URL(request.url, 'http://localhost');
    const workspaceLink = url.searchParams.has('task') || url.searchParams.get('system') === 'substrate' ||
      ['overview','tasks','services','repositories','guide'].includes(url.searchParams.get('view'));
    const file = assets.get(url.pathname === '/' && !workspaceLink ? '/control-center' : url.pathname);
    if (!file) return response.writeHead(404).end();
    try {
      const body = await fs.readFile(path.join(__dirname,file[0]));
      response.writeHead(200,{'Content-Type':file[1]}).end(body);
    } catch (error) {
      response.writeHead(error.code === 'ENOENT' ? 404 : 500).end();
    }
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

async function verifyKataFlow(browser, base) {
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const status = structuredClone(liveStatus);
  status.kata = {configured:false,available:false,detail:'Ключ Kata отсутствует'};
  status.openai_model.connected = false;
  const task = {
    id:'ui-validation',title:'Проверка интерфейса',slug:'ui-validation',prompt:'Сервис проверки интерфейса',
    status:'draft',agent_runtime:'kata-clh',agent:{name:'Kata',model:'qwen3:4b'},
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
          assert.equal(body.model_provider,'qwen4');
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
            ...body,status:'review',agent:{name:'Kata',model:'openai/gpt-6-sol'},
            validation:{runtime:'kata-clh',ok:true,sandbox_id:'sbx-health',health_status:200},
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
    await page.goto(base+'/?view=overview');
    await page.getByText('Подключено к фабрике',{exact:true}).waitFor();
    await page.getByRole('list',{name:'От задачи до приложения'}).waitFor();
    const readiness = page.getByRole('region',{name:'Готовность фабрики'});
    assert.equal(await readiness.isVisible(),false);
    await page.locator('#operations-panel > summary').click();
    await readiness.getByText('Проверить Kata',{exact:true}).waitFor();
    await readiness.getByRole('button',{name:/Kata.*Проверить Kata/}).waitFor();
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
    await page.getByRole('button',{name:'Проверить Kata'}).click();
    await page.getByRole('heading',{name:'Kata Agent Sandbox'}).waitFor();
    await page.getByText('application-check',{exact:true}).waitFor();
    assert.equal(await page.locator('input[type=password]').count(),0);
    await page.getByRole('button',{name:'Задачи',exact:true}).click();
    await page.getByRole('button',{name:`Открыть задачу ${task.title}`}).click();
    await start.waitFor();
    assert.equal(starts.length,0);
    await page.goto(base+'/?view=overview');
    await page.getByRole('region',{name:'Требует внимания'}).getByText(task.title,{exact:true}).waitFor();
    await page.getByRole('region',{name:'Требует внимания'}).getByRole('button',{name:`Настроить запуск · ${task.title}`}).click();
    await start.waitFor();

    status.kata = structuredClone(liveStatus.kata);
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
    await page.getByRole('alert').filter({hasText:'в разделе «Сервисы»'}).waitFor();
    await start.click();
    const nextStep = page.getByRole('region',{name:'Следующий шаг'});
    const approve = nextStep.getByRole('button',{name:'Одобрить и выпустить',exact:true});
    await approve.waitFor();
    await nextStep.getByText('Проверьте результат',{exact:true}).waitFor();
    assert.deepEqual(starts,[{model_provider:'openai',execution_mode:'swarm',database:'postgres',autopilot:true}]);
    const team = page.getByRole('region',{name:'Команда Kata'});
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
    await page.goto(base+'/?view=overview');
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
    task.parallel_checks = {status:'complete',checks:[{index:1,status:'passed',actor:'legacy-check'}]};
    await page.goto(base+'/?view=guide');
    const guide = page.getByRole('region',{name:'Как работает фабрика'});
    await guide.getByText(/Один агент или команда/).waitFor();
    await guide.getByRole('heading',{name:'Станция контроля качества'}).waitFor();
    await page.goto(base+'/?task=62bafb7b06e3&tab=checks');
    await page.getByRole('heading',{name:'Проверки Agent Substrate'}).waitFor();
    assert.equal(await page.getByRole('button',{name:/Запустить 20 проверок|Повторить проверку/}).count(),0);
    await page.getByText('legacy-check',{exact:true}).waitFor();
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
        swarm:[{id:'analyst',status:'done',sandbox_id:'sbx-analyst'}, {id:'server',status:'running',sandbox_id:'sbx-server',conversation_id:'107086b9-c8fc-44a7-943b-f37c2e9cc129'},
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
    await page.goto(base+'/?view=overview');
    await page.getByRole('heading',{name:'Контрольный центр',exact:true}).waitFor();
    const workflow = page.getByRole('list',{name:'От задачи до приложения'});
    assert.deepEqual(await workflow.locator('strong').allTextContents(),['Задача','AI-команда','Песочницы Kata','DevOps-агент']);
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
    assert.equal(await terminal.count(),0);
    await page.getByText('sbx-server',{exact:true}).first().waitFor();
    assert.equal(await page.getByRole('link',{name:'Разговор в OpenHands · Сервер'}).getAttribute('href'),
      'http://127.0.0.1:8791/conversations/107086b9-c8fc-44a7-943b-f37c2e9cc129');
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
    await page.goto(base+'/?view=overview');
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

async function verifyHarnessControls(browser, base) {
  const page = await browser.newPage();
  try {
    await mockStatus(page, liveStatus);
    const task = {id:'123456789abc',title:'Проверка цикла',status:'draft',execution_mode:'swarm',model_provider:'codex'};
    await page.route('**/api/tasks', route => route.fulfill({json:[task]}));
    await page.route('**/api/tasks/*/harness', async route => {
      assert.deepEqual(route.request().postDataJSON(), {execution_mode:'single'});
      task.status = 'queued';
      task.harness = {status:'running',step:'generate'};
      await route.fulfill({status:202,json:task});
    });
    await page.goto(base + '/control-center');
    await page.getByLabel('Исполнители').selectOption({value:'single'}, {timeout:3000});
    await page.getByRole('button',{name:'Запустить цикл'}).click();
    await page.getByText('Генерация кода', {exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Запустить цикл'}).count(),0);
  } finally { await page.close(); }
}

async function verifyLiveStage(browser, base) {
  const page = await browser.newPage();
  try {
    await page.clock.install();
    await mockStatus(page, liveStatus);
    const task = {id:'shift-plan', title:'План смены', status:'generating', harness:{status:'running',step:'generate'},
      stages:[{name:'Разработка',status:'running'},{name:'Ревью',status:'pending'},{name:'Сборка',status:'pending'}],
      swarm:[{id:'server',status:'running',conversation_id:'8771d088-74e3-48de-b73e-8ad00771c74d'},
             {id:'ui',status:'running',conversation_url:'https://example.invalid/'}]};
    await page.route('**/api/tasks', route => route.fulfill({json:[task]}));
    await page.goto(base + '/control-center');
    await page.locator('#current-roles').filter({hasText:'Сервер, Интерфейс'}).waitFor();
    const nav = page.getByRole('navigation',{name:'Разделы фабрики'});
    assert.equal(await nav.getByRole('link',{name:/OpenHands/}).getAttribute('href'),'http://127.0.0.1:8791/');
    assert.equal(await nav.getByRole('link',{name:/OpenChoreo/}).getAttribute('href'),'https://console.platform.localhost:18443/');
    await page.locator('#stages [aria-current=step]').filter({hasText:'Разработка'}).waitFor();
    await page.locator('#stage-evidence').getByText('Сервер',{exact:true}).waitFor();
    assert.equal(await page.locator('#stage-systems a').count(),1);
    assert.equal(await page.locator('#stage-systems a').getAttribute('href'),
      'http://127.0.0.1:8791/conversations/8771d088-74e3-48de-b73e-8ad00771c74d');
    task.status = 'review';
    task.harness.step = 'kata';
    task.swarm.forEach(r => { r.status = 'done'; });
    task.stages[0].status = 'complete';
    task.stages[1].status = 'running';
    await page.clock.fastForward(11000);
    await page.locator('#stages [aria-current=step]').filter({hasText:'Проверка в Kata'}).waitFor();
    assert.equal(await page.locator('#stages [aria-current=step]').count(),1);
    assert.equal(await page.locator('#run-state').innerText(),'Станция контроля качества');
    assert.match(await page.locator('#task-list').innerText(),/Этап · Станция контроля качества/);
    assert.equal(await page.locator('#current-roles').isVisible(),false);
    await page.locator('#stages').getByRole('button',{name:/Сборка/}).click();
    await page.locator('#stage-evidence').getByText('Этап ожидает запуска.').waitFor();
    await page.locator('#stages').getByRole('button',{name:/Разработка/}).click();
    await page.locator('#stage-evidence').getByText('Сервер',{exact:true}).waitFor();
    assert.match(await page.locator('#stage-more').getAttribute('href'),/tab=code/);
    assert.equal(new URL(page.url()).searchParams.get('stage'),'Разработка');
    await page.reload();
    await page.locator('#inspected-stage').getByText('Конструкторское бюро',{exact:true}).waitFor();
  } finally { await page.close(); }
}

async function verifyStationRoute(browser, base) {
  const page = await browser.newPage({viewport:{width:1280,height:840}});
  page.setDefaultTimeout(4500);
  try {
    await mockStatus(page, liveStatus);
    const task = {id:'payroll',title:'Расчёт смены',status:'running',agent_runtime:'kata-clh',
      stages:['Задача','Разработка','Ревью','Сборка','Деплой'].map(name => ({name,status:'complete'})),
      validation:{runtime:'kata-clh',health_status:200,root_status:200,ok:true},
      deployments:[{environment:'staging',status:'running'},{environment:'production',status:'failed'}]};
    await page.route('**/api/tasks', route => route.fulfill({json:[task]}));
    const show = async () => {
      await page.goto(base + '/control-center?task=payroll&stage=' + encodeURIComponent('Проверка в Kata'));
      await page.getByRole('heading',{name:task.title}).waitFor();
    };
    await show();
    assert.deepEqual(await page.locator('#stages .stage-label').allTextContents(),[
      'Бюро заказов','Конструкторское бюро','Станция контроля качества',
      'Пост приёмки','Сборочный цех','Диспетчерская выпуска']);
    assert.equal(await page.locator('#run-state').innerText(),'Работает на стенде');
    assert.equal(await page.locator('#open-release').getAttribute('href'),'/apps/payroll/staging/');
    const startup = page.getByRole('group',{name:'Запуск в Kata'});
    const business = page.getByRole('group',{name:'Бизнес-проверка'});
    await startup.getByText('GET /health').waitFor();
    await startup.getByText('GET /',{exact:true}).waitFor();
    assert.equal(await startup.getByText('HTTP 200',{exact:true}).count(),2);
    await business.getByText('Нет результата',{exact:true}).waitFor();
    for (const width of [320,390,540,768,1024]) {
      await page.setViewportSize({width,height:800});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
      if (width <= 540) {
        const panel = await page.locator('#stage-detail').boundingBox();
        const next = await page.locator('[data-stage="Ревью"]').boundingBox();
        assert(panel.y + panel.height <= next.y, 'Expanded evidence must fit before the next station');
      }
    }
    const result = {name:'Оплата смены',expected_kopecks:123456,actual_kopecks:123456,passed:true};
    task.business_check = result;
    task.deployments.push({environment:'production',status:'running'});
    await show();
    await business.getByText('Пройдена',{exact:true}).waitFor();
    await business.getByText('Оплата смены').waitFor();
    assert.equal(await business.getByText(/1\s234,56\s₽/).count(),2);
    assert.equal(await page.locator('#run-state').innerText(),'Работает в рабочей среде');
    assert.equal(await page.locator('#open-release').getAttribute('href'),'/apps/payroll/production/');
    task.harness = {status:'failed',business_check:{...result,actual_kopecks:0,passed:false}};
    task.deployments = [{environment:'development',status:'running'}];
    await show();
    await business.getByText('Ошибка',{exact:true}).waitFor();
    await business.getByText(/0,00\s₽/).waitFor();
    assert.equal(await page.locator('#run-state').innerText(),'Работает в разработке');
    assert.equal(await page.locator('[data-stage="Проверка в Kata"] .stage-status').innerText(),'Ошибка');
    task.harness.business_check = {name:result.name,passed:true};
    await show();
    await business.getByText('Нет результата',{exact:true}).waitFor();
    delete task.harness;
    task.deployments = [];
    await show();
    assert.equal(await page.locator('#run-state').innerText(),'Среда не подтверждена');
    assert.equal(await page.locator('#open-release').isVisible(),false);
  } finally { await page.close(); }
}

async function verifyKataAttempt(browser, base) {
  const page = await browser.newPage();
  page.setDefaultTimeout(4500);
  try {
    await page.clock.install();
    await mockStatus(page, liveStatus);
    const time = '2026-12-05T12:05:00Z';
    const task = {id:'kata-repeat',title:'Повторная проверка',status:'building',agent_runtime:'kata-clh',
      stages:[{name:'Разработка',status:'complete'},{name:'Сборка',status:'running'}],
      validation:{ok:true,runtime:'kata-clh',pod:'old-pod',kernel:'old-kernel',root_status:200},
      harness:{status:'failed',finished_at:'2026-12-05T12:04:59Z'},
      kata_check:{id:'retry',started_at:time,claim:'new-claim',status:'running',events:[{phase:'waiting',time}]}};
    await page.route('**/api/tasks', route => route.fulfill({json:[task]}));
    await page.route('**/api/tasks/kata-repeat', route => route.fulfill({json:task}));
    await page.goto(base + '/control-center');
    const evidence = page.locator('#stage-evidence');
    await evidence.getByText('Запрос принят, ожидаем VM').waitFor();
    assert.equal(await page.locator('#stages [aria-current=step]').count(),1);
    assert.equal(await page.locator('#run-state').innerText(),'Станция контроля качества');
    assert.doesNotMatch(await evidence.innerText(),/old-pod|old-kernel|GET \/|200/);
    Object.assign(task.kata_check,{pod:'new-pod',node:'kata-node'});
    task.kata_check.events.push({phase:'assigned',time},{phase:'checking',time});
    await page.clock.fastForward(1500);
    await evidence.getByText('Началась проверка /health и /').waitFor();
    await evidence.getByText('new-pod').waitFor();
    const reason = 'GET / вернул HTTP 503.';
    Object.assign(task,{status:'failed',error:reason});
    Object.assign(task.kata_check,{status:'failed',error:reason,root_status:503,health_status:200});
    task.kata_check.events.push({phase:'failed',time});
    await page.clock.fastForward(1500);
    await evidence.getByText(reason).waitFor();
    assert.equal(await page.locator('#failure-stage').innerText(),'Проверка в Kata');
    assert.equal(await page.locator('#stages [aria-current=step]').count(),0);
    assert.match(await evidence.innerText(),/new-pod/);
    assert.doesNotMatch(await evidence.innerText(),/old-pod|old-kernel/);
  } finally { await page.close(); }
}

async function verifyFailureMonitoring(browser, base) {
  const page = await browser.newPage({viewport:{width:1280,height:840}});
  page.setDefaultTimeout(4500);
  let replyToHealth;
  const healthRequest = new Promise(resolve => { replyToHealth = resolve; });
  try {
    await mockStatus(page, {...liveStatus,qwen4_model:{available:true}});
    await page.route('**/api/harness/status', async route => {
      await healthRequest;
      await route.fulfill({status:503,json:{detail:'Мониторинг временно недоступен'}});
    });
    const kata = {id:'kata-stop',title:'Проверка изоляции',status:'failed',
      error:'Работа harness прервана', stages:[{name:'Ревью',status:'failed'}],
      harness:{status:'failed',step:'kata',error:'Работа harness прервана',execution:{
        steps:[{node:'generate',ok:true},{node:'kata',ok:false,error:'Тайм-аут запуска песочницы'}]}}};
    const partial = {id:'partial',title:'Выпуск на стенд',status:'running',
      component:'test-partial',stages:[{name:'Деплой',status:'complete'}],
      deployment_errors:{staging:'ReleaseBinding не готов'},
      deployments:[{environment:'development',status:'running',url:'/apps/partial/development/'}]};
    const roleFailure = {id:'reviewer',title:'Проверка роли ревьюера',status:'failed',error:'Invalid reviewer issue',
      stages:[{name:'Разработка',status:'failed'}],swarm:[{id:'reviewer',status:'failed'}]};
    const draft = {id:'draft',title:'Следующая задача',status:'draft'};
    await page.route('**/api/tasks', route => route.fulfill({json:[kata,partial,roleFailure,draft]}));
    await page.goto(base + '/');
    const detail = page.locator('#task-detail');
    await detail.getByRole('heading',{name:kata.title,exact:true}).waitFor();
    await detail.locator('#failure-stage').filter({hasText:/Kata/}).waitFor();
    assert.equal(await detail.locator('#failure-reason').innerText(),'Тайм-аут запуска песочницы');
    await page.keyboard.press('Tab');
    assert.equal(await page.locator('.skip-link').evaluate(link => link === document.activeElement),true);
    await page.keyboard.press('Enter');
    assert.equal(await detail.evaluate(section => section === document.activeElement),true);
    const journal = new URL(await detail.getByRole('link',{name:'Журнал задачи'}).getAttribute('href'),base);
    assert.equal(journal.pathname,'/');
    assert.equal(journal.searchParams.get('task'),kata.id);
    assert.equal(journal.searchParams.get('tab'),'logs');
    replyToHealth();

    const monitor = page.locator('#monitor');
    await monitor.locator('summary').filter({hasText:'Мониторинг сервисов'}).waitFor();
    if (!(await monitor.evaluate(node => node.open))) await monitor.locator('summary').click();
    const health = monitor.locator('#health');
    await health.getByText('OpenChoreo',{exact:true}).waitFor();
    await health.getByText(/Kata Agent Sandbox/).waitFor();
    await health.getByText('Нет данных',{exact:true}).first().waitFor();
    await monitor.locator('#health-summary').filter({hasText:/Нет данных.*3/}).waitFor();
    assert.equal(await page.locator('#overview-content').count(),0);
    assert.equal(await page.getByRole('link',{name:'Мониторинг задач',exact:true}).count(),0);

    const search = page.getByRole('searchbox',{name:'Поиск задачи'});
    await search.fill('неизвестное имя');
    await page.getByText('Задач не найдено',{exact:true}).waitFor();
    assert.equal(await detail.getByRole('heading',{name:kata.title}).count(),1);
    await search.fill('PARTIAL');
    assert.equal(await page.locator('#task-list button').count(),1);
    await page.locator('#task-list').getByRole('button',{name:new RegExp(partial.title)}).click();
    await detail.locator('#failure-reason').filter({hasText:'ReleaseBinding не готов'}).waitFor();
    assert.match(await detail.locator('#failure-stage').innerText(),/стенд|staging/i);
    assert.equal(await detail.locator('#open-release').getAttribute('href'),partial.deployments[0].url);
    assert.equal(new URL(page.url()).pathname,'/control-center');
    await page.locator('#stages').getByRole('button',{name:/Выпуск в OpenChoreo/}).click();
    assert.equal(await page.locator('#stage-systems').getByRole('link',{name:/Логи · development/}).getAttribute('href'),
      'https://console.platform.localhost:18443/catalog/default/component/test-partial/runtime-logs?env=development');
    assert.match(await page.locator('#stage-systems').getByRole('link',{name:/Релиз · staging/}).getAttribute('href'),/environments\/release\/staging$/);
    await page.reload();
    await detail.getByRole('heading',{name:partial.title,exact:true}).waitFor();
    await page.setViewportSize({width:390,height:844});
    const picker = page.locator('#task-picker');
    await picker.selectOption(roleFailure.id);
    await detail.locator('#failure-stage').filter({hasText:/ревью/i}).waitFor();
    assert.equal(await detail.locator('#failure-reason').innerText(),roleFailure.error);
    assert.equal(await detail.locator('#stages [aria-pressed=true]').getAttribute('data-stage'),'Разработка');
    for (const width of [320,390]) {
      await page.setViewportSize({width,height:700});
      await page.evaluate(() => window.scrollTo(0,0));
      assert.equal(await detail.locator('.step-button[aria-pressed=true] + #stage-detail').count(),1);
      const failureBox = await detail.locator('#failure-log').boundingBox();
      const stageBox = await detail.locator('.step-button').first().boundingBox();
      assert(failureBox.y + failureBox.height <= 700 && failureBox.y < stageBox.y);
      assert(stageBox.height >= 44 && failureBox.height >= 44);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
    }
    const filter = page.getByLabel('Статус задач',{exact:true});
    await filter.selectOption('draft');
    await detail.getByRole('heading',{name:draft.title,exact:true}).waitFor();
    assert.equal(await picker.locator('option').count(),1);
    assert.equal(new URL(page.url()).searchParams.get('task'),draft.id);
    await filter.selectOption('failed');
    assert.equal(await picker.locator('option').count(),3);
    await detail.locator('#failure:not([hidden])').waitFor();
    await filter.selectOption('');
    await picker.selectOption(draft.id);
    await detail.getByRole('heading',{name:draft.title,exact:true}).waitFor();
    assert.equal(await detail.locator('#failure').isVisible(),false);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
  } finally {
    replyToHealth();
    await page.close();
  }
}

async function verifyControlCenterTaskEntry(browser, base) {
  const page = await browser.newPage({viewport:{width:390,height:850}});
  try {
    await mockStatus(page, liveStatus);
    await page.goto(base + '/control-center');
    const more = page.getByRole('button',{name:'Ещё ▾'});
    await more.click();
    await page.getByRole('link',{name:'Репозитории',exact:true}).waitFor();
    await more.press('Escape');
    assert.equal(await more.getAttribute('aria-expanded'),'false');
    const create = page.getByRole('link',{name:'Поставить задачу'});
    await create.waitFor({timeout:4000});
    const bounds = await create.boundingBox();
    assert(bounds && bounds.x >= 0 && bounds.x + bounds.width <= 390 && bounds.y < 100);
    await create.click();
    await page.locator('#create-panel:visible').waitFor();
    const nav = page.getByRole('navigation',{name:'Разделы кабинета'});
    assert.equal(await nav.getByRole('link',{name:'Контрольный центр',exact:true}).getAttribute('href'),'/control-center');
    assert.equal(await nav.getByText('Мониторинг задач',{exact:true}).count(),0);
    assert(await page.locator('#title').evaluate(input => input === document.activeElement));
    // The Rust portal adds the identity badge to the shared header after sign-in.
    await page.setViewportSize({width:320,height:640});
    await page.locator('.top-status').evaluate(header => {
      const badge = document.createElement('span');
      badge.className = 'factory-user';
      badge.style.cssText = 'display:inline-flex;align-items:center;gap:6px;max-width:40vw';
      const name = document.createElement('span');
      name.style.cssText = 'overflow:hidden;text-overflow:ellipsis';
      name.textContent = 'Оператор производственной смены';
      const logout = document.createElement('a');
      logout.href = '/auth/logout';
      logout.textContent = 'Выйти';
      badge.append(name,logout);
      header.prepend(badge);
    });
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),320);
    const submit = await page.locator('#create-button').boundingBox();
    assert(submit && submit.y + submit.height <= 640);
    await page.reload();
    await page.locator('#create-panel:visible').waitFor();
  } finally {
    await page.close();
  }
}

async function main() {
  const suppliedBase = process.env.FACTORY_WEB_TEST_URL;
  const server = suppliedBase ? null : await serveAssets();
  const base = suppliedBase || `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({executablePath:process.env.FACTORY_CHROME || '/usr/bin/google-chrome',headless:true});
  try {
    const checks = [verifyStationRoute,verifyKataAttempt,verifyLiveStage,verifyFailureMonitoring,verifyHarnessControls,verifyControlCenterTaskEntry,verifyControlRoom,verifyOperatorResilience,verifyApprovalWhileFilesLoad,verifyApprovalErrorAcrossBack,verifyKataFlow,verifyHistoricTask,
      verifyRepositoryWorkspace,verifySingleTaskPromotion];
    const results = [];
    for (let index = 0; index < checks.length; index += 3) {
      results.push(...await Promise.allSettled(checks.slice(index,index + 3).map(check => check(browser,base))));
    }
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
