"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    authenticated: false,
    authMode: null,
    user: null,
    loginUrl: null,
    page: "overview",
    runs: [],
    models: [],
    templates: [],
    guides: [],
    selected: new Set(),
    job: null,
    timer: null,
    requests: new Set(),
    template: null,
    guideSlug: null,
    epoch: 0,
  };
  const pages = {
    overview: "Overview",
    ai: "AI Lab",
    ml: "ML Lab",
    developer: "Developer Hub",
    operations: "Operations",
  };
  const names = {
    database: ["PostgreSQL + pgvector", "Документы и векторный индекс"],
    ollama: ["Ollama", "Локальные chat и embedding модели"],
    mlflow: ["MLflow", "Эксперименты и Model Registry"],
  };
  const statuses = {
    ready: "Доступен",
    unavailable: "Недоступен",
    queued: "В очереди",
    running: "Выполняется",
    succeeded: "Завершено",
    failed: "Ошибка",
    FINISHED: "Завершён",
    FAILED: "Ошибка",
    RUNNING: "Выполняется",
  };
  const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 5 });
  const format = (value) =>
    typeof value === "number" ? number.format(value) : String(value ?? "—");
  const date = (value) => {
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime())
      ? String(value ?? "—")
      : parsed.toLocaleString("ru-RU");
  };
  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (className) element.className = className;
    return element;
  }
  function clear(element, ...children) {
    element.replaceChildren(...children);
    return element;
  }
  function button(text, action, className = "button secondary small") {
    const element = node("button", text, className);
    element.type = "button";
    element.addEventListener("click", action);
    return element;
  }
  function status(element, message = "", error = false) {
    element.textContent = message;
    element.classList.toggle("error", error);
  }
  function notice(message, error = false) {
    status($("notice"), message, error);
    $("notice").hidden = !message;
  }
  function empty(message) {
    return node("p", message, "muted empty-state");
  }
  function badge(value) {
    const element = node(
      "span",
      statuses[value] || value || "Неизвестно",
      "status-badge",
    );
    if (
      /^(ready|unavailable|queued|running|succeeded|failed|finished)$/i.test(
        value || "",
      )
    )
      element.classList.add(value.toLowerCase());
    return element;
  }
  function table(headers, rows) {
    const element = node("table");
    const head = node("thead");
    const heading = node("tr");
    headers.forEach((text) => heading.append(node("th", text)));
    head.append(heading);
    const body = node("tbody");
    rows.forEach((cells) => {
      const row = node("tr");
      cells.forEach((value) => {
        const cell = node("td");
        cell.append(
          value instanceof Node
            ? value
            : document.createTextNode(format(value)),
        );
        row.append(cell);
      });
      body.append(row);
    });
    element.append(head, body);
    return element;
  }
  function lock(message = "Войдите, чтобы работать с документами и моделями.") {
    state.authenticated = false;
    state.user = null;
    clear($("account-identity"));
    $("account-identity").removeAttribute("title");
    $("account-identity").hidden = true;
    permissions();
    state.epoch += 1;
    clearTimeout(state.timer);
    state.requests.forEach((controller) => controller.abort());
    state.requests.clear();
    state.runs = [];
    state.models = [];
    state.templates = [];
    state.guides = [];
    state.selected.clear();
    state.job = null;
    state.template = null;
    state.guideSlug = null;
    [
      "overview-metrics",
      "overview-services",
      "operations-services",
      "documents",
      "answer",
      "sources",
      "runs",
      "registry",
      "comparison",
      "prediction",
      "templates",
      "guide-list",
      "guide-content",
      "file-content",
    ].forEach((id) => clear($(id)));
    $("template-viewer").hidden = true;
    $("resume-job").hidden = true;
    $("model-version").replaceChildren(new Option("Войдите в платформу", ""));
    $("question").value = "";
    $("document-file").value = "";
    $("token").value = "";
    [
      "upload-status",
      "query-status",
      "training-status",
      "template-status",
    ].forEach((id) => status($(id)));
    $("train-form").querySelector("button").disabled = !can("train");
    $("compare-runs").disabled = true;
    $("application").hidden = true;
    $("login-view").hidden = false;
    $("logout").hidden = true;
    status($("login-status"), message);
    notice("");
  }
  async function api(path, options = {}) {
    const controller = new AbortController();
    state.requests.add(controller);
    const timeout = setTimeout(() => controller.abort(), 180000);
    try {
      const headers = new Headers(options.headers || {});
      if (options.body && !(options.body instanceof FormData))
        headers.set("Content-Type", "application/json");
      const response = await fetch(new URL(path, document.baseURI), {
        ...options,
        headers,
        credentials: "same-origin",
        signal: controller.signal,
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (response.status === 401 && state.authenticated)
          lock(state.authMode === "oidc"
            ? "Сессия истекла. Войдите с учётной записью повторно."
            : "Сессия истекла. Введите токен повторно.");
        let detail = body.detail;
        if (Array.isArray(detail))
          detail = detail
            .map(
              (item) => `${(item.loc || []).slice(1).join(".")}: ${item.msg}`,
            )
            .join("; ");
        const friendly = {
          401: state.authMode === "oidc" ? "Войдите с учётной записью команды." : "Нужен действующий токен платформы.",
          403: "Недостаточно прав или запрос отклонён проверкой origin. Проверьте роль и откройте платформу по её основному адресу.",
          409: "Операция пока недоступна.",
          413: "Файл превышает лимит 2 МиБ.",
          503: "Зависимость недоступна. Проверьте Operations.",
        };
        const error = new Error(
          `${friendly[response.status] || "Не удалось выполнить запрос."}${typeof detail === "string" ? ` ${detail}` : ""}`,
        );
        error.status = response.status;
        throw error;
      }
      return body;
    } catch (error) {
      if (error.name === "AbortError")
        throw new Error(
          "Запрос прерван или превысил 180 секунд. Проверьте состояние перед повтором.",
        );
      if (error instanceof TypeError)
        throw new Error(
          "Нет связи с платформой. Проверьте локальный gateway и повторите запрос.",
        );
      throw error;
    } finally {
      clearTimeout(timeout);
      state.requests.delete(controller);
    }
  }
  async function busy(form, task) {
    const controls = [...form.querySelectorAll("button")];
    const disabled = controls.map((control) => control.disabled);
    controls.forEach((control) => {
      control.disabled = true;
    });
    form.setAttribute("aria-busy", "true");
    try {
      await task();
    } finally {
      controls.forEach((control, index) => {
        control.disabled = disabled[index];
      });
      form.removeAttribute("aria-busy");
      if (form.dataset.permission) permissions();
    }
  }
  function renderServices(target, services) {
    clear(target);
    Object.entries(names).forEach(([key, [name, description]]) => {
      const row = node("div", undefined, "service-row");
      const label = node("div", name);
      label.append(node("small", description));
      row.append(label, badge(services[key]));
      target.append(row);
    });
  }
  async function overview() {
    $("refresh-overview").disabled = true;
    $("refresh-operations").disabled = true;
    try {
      const data = await api("api/overview");
      if (!state.authenticated) return;
      clear($("overview-metrics"));
      [
        [data.documents, "Документы", "В вашей библиотеке", "▤"],
        [data.chunks, "Фрагменты", "В векторном индексе", "⋮"],
        [data.runs, "Эксперименты", "Запуски в MLflow", "⌁"],
        [data.models.length, "Модели", "Имена в Model Registry", "◈"],
      ].forEach(([value, label, detail, icon]) => {
        const card = node("div", undefined, "metric");
        card.append(
          node("span", label, "metric-label"),
          node("strong", format(value), "metric-value"),
          node("span", icon, "metric-icon"),
          node("span", detail, "metric-detail"),
        );
        $("overview-metrics").append(card);
      });
      renderServices($("overview-services"), data.services);
      renderServices($("operations-services"), data.services);
      $("updated-at").textContent =
        `Проверено: ${new Date().toLocaleTimeString("ru-RU")}. Обновление по запросу.`;
      if (data.services.mlflow !== "ready") {
        $("overview-metrics").lastChild.querySelector(
          ".metric-detail",
        ).textContent = "MLflow недоступен — число не подтверждено";
        $("overview-metrics").lastChild.querySelector(
          ".metric-value",
        ).textContent = "—";
        $("overview-metrics").children[2].querySelector(
          ".metric-value",
        ).textContent = "—";
        $("overview-metrics").children[2].querySelector(
          ".metric-detail",
        ).textContent = "MLflow недоступен — число не подтверждено";
      }
    } catch (error) {
      if (state.authenticated) {
        [
          "overview-metrics",
          "overview-services",
          "operations-services",
        ].forEach((id) =>
          clear($(id), empty("Нет свежих данных. Повторите проверку.")),
        );
        notice(error.message, true);
      }
    } finally {
      $("refresh-overview").disabled = false;
      $("refresh-operations").disabled = false;
    }
  }
  async function documents() {
    clear($("documents"), empty("Загружаем библиотеку…"));
    try {
      const data = await api("api/documents");
      if (!state.authenticated) return;
      clear($("documents"));
      if (!data.documents.length)
        $("documents").append(
          empty("Пока нет документов. Загрузите первый файл выше."),
        );
      data.documents.forEach((document) => {
        const row = node("div", undefined, "document-row");
        const text = node("div");
        text.append(
          node("h3", document.title),
          node(
            "p",
            `${document.filename} · ${format(document.chunk_count)} фрагм. · ${date(document.created_at)}`,
          ),
        );
        const remove = button(
          "Удалить",
          async () => {
            if (
              !window.confirm(
                `Удалить документ «${document.title}» и его векторы?`,
              )
            )
              return;
            remove.disabled = true;
            try {
              await api(`api/documents/${encodeURIComponent(document.id)}`, {
                method: "DELETE",
              });
              await documents();
              notice("Документ и его векторы удалены.");
            } catch (error) {
              notice(error.message, true);
              remove.disabled = false;
            }
          },
          "button danger small",
        );
        remove.setAttribute("aria-label", `Удалить документ ${document.title}`);
        row.append(text);
        if (can("delete")) row.append(remove);
        $("documents").append(row);
      });
    } catch (error) {
      if (state.authenticated) clear($("documents"), empty(error.message));
    }
  }
  function renderSources(sources) {
    clear($("sources"));
    if (!sources.length) {
      $("sources").append(
        empty("Подходящие фрагменты не найдены. Попробуйте уточнить вопрос."),
      );
      return;
    }
    $("sources").append(node("h3", "Найденные источники", "sources-title"));
    sources.forEach((source, index) => {
      const item = node("article", undefined, "source");
      item.append(
        node("h3", `[${index + 1}] ${source.title}`),
        node("p", source.excerpt),
        node(
          "p",
          `Сходство: ${format(source.score)} · Документ ${source.document_id}`,
          "fine",
        ),
      );
      $("sources").append(item);
    });
  }
  async function loadRuns() {
    try {
      const data = await api("api/experiments");
      if (!state.authenticated) return;
      state.runs = data.runs;
      state.selected = new Set(
        [...state.selected].filter((id) =>
          state.runs.some((run) => run.run_id === id),
        ),
      );
      clear($("runs"));
      clear($("comparison"));
      $("compare-runs").disabled = state.selected.size < 2;
      if (!data.runs.length) {
        $("runs").append(
          empty("Запусков ещё нет. Запустите первый эксперимент."),
        );
        return;
      }
      $("runs").append(
        table(
          [
            "Выбор",
            "Эксперимент / Run ID",
            "Статус",
            "Accuracy",
            "F1",
            "Seed / деревья",
            "Версия",
            "Создан",
          ],
          data.runs.map((run) => {
            const check = node("input");
            check.type = "checkbox";
            check.checked = state.selected.has(run.run_id);
            check.setAttribute(
              "aria-label",
              `Сравнить запуск ${run.name || run.run_id}`,
            );
            check.addEventListener("change", () => {
              if (check.checked && state.selected.size >= 4) {
                check.checked = false;
                notice("Можно сравнить до четырёх запусков.", true);
                return;
              }
              if (check.checked) state.selected.add(run.run_id);
              else state.selected.delete(run.run_id);
              $("compare-runs").disabled = state.selected.size < 2;
              clear($("comparison"));
            });
            const label = node("div", run.name || "Без имени");
            label.append(node("p", run.run_id, "fine"));
            return [
              check,
              label,
              badge(run.status),
              run.metrics.accuracy,
              run.metrics.f1,
              `${format(run.params.seed)} / ${format(run.params.n_estimators)}`,
              run.model_version,
              date(run.created_at),
            ];
          }),
        ),
      );
    } catch (error) {
      if (state.authenticated) {
        state.runs = [];
        state.selected.clear();
        $("compare-runs").disabled = true;
        clear($("runs"), empty(error.message));
        clear($("comparison"));
      }
    }
  }
  async function loadModels() {
    try {
      const data = await api("api/models");
      if (!state.authenticated) return;
      state.models = data.models;
      const previous = $("model-version").value;
      clear($("registry"));
      clear($("model-version"));
      if (!data.models.length) {
        $("model-version").append(
          new Option("Сначала обучите и зарегистрируйте модель", ""),
        );
        $("registry").append(
          empty(
            "Зарегистрированных версий пока нет. Успешное обучение добавит модель Iris.",
          ),
        );
      } else {
        data.models.forEach((model) =>
          $("model-version").append(
            new Option(
              `${model.name} · v${model.version}${model.aliases.length ? ` · ${model.aliases.join(", ")}` : ""}`,
              String(model.version),
            ),
          ),
        );
        if (data.models.some((model) => String(model.version) === previous))
          $("model-version").value = previous;
        $("registry").append(
          table(
            ["Модель", "Версия", "Run ID", "Aliases"],
            data.models.map((model) => [
              model.name,
              model.version,
              model.run_id,
              model.aliases.join(", ") || "—",
            ]),
          ),
        );
      }
      $("predict-form").querySelector("button").disabled = !data.models.length;
    } catch (error) {
      if (state.authenticated) {
        state.models = [];
        clear($("registry"), empty(error.message));
        $("model-version").replaceChildren(
          new Option("Registry недоступен", ""),
        );
        $("predict-form").querySelector("button").disabled = true;
      }
    }
  }
  async function ml() {
    await Promise.all([loadRuns(), loadModels()]);
  }
  async function pollJob() {
    clearTimeout(state.timer);
    if (!state.authenticated || !state.job) return;
    const epoch = state.epoch;
    try {
      const job = await api(`api/jobs/${encodeURIComponent(state.job)}`);
      if (!state.authenticated || epoch !== state.epoch) return;
      status(
        $("training-status"),
        `Задача ${job.job_id}: ${statuses[job.status] || job.status}${job.run_id ? `. Run ID: ${job.run_id}` : ""}${job.error ? `. ${job.error}` : ""}`,
        job.status === "failed",
      );
      $("resume-job").hidden = true;
      if (["succeeded", "failed"].includes(job.status)) {
        state.job = null;
        $("train-form").querySelectorAll("input, select, button").forEach((control) => {
          control.disabled = !can("train");
        });
        await ml();
      } else state.timer = setTimeout(pollJob, 2500);
    } catch (error) {
      if (state.authenticated && epoch === state.epoch) {
        status(
          $("training-status"),
          `${error.message} Задача ${state.job}; выполнение на сервере могло продолжиться.`,
          true,
        );
        $("resume-job").hidden = false;
      }
    }
  }
  function markdown(body) {
    // Render a deliberately small Markdown subset with text nodes only. HTML,
    // images and Markdown links remain inert text, including in model output.
    const fragment = document.createDocumentFragment();
    const lines = String(body).split(/\r?\n/);
    let paragraph = [];
    let code = null;
    let list = null;
    const flush = () => {
      if (paragraph.length) {
        fragment.append(node("p", paragraph.join("\n")));
        paragraph = [];
      }
      list = null;
    };
    lines.forEach((line) => {
      if (/^```/.test(line)) {
        flush();
        if (code !== null) {
          fragment.append(node("pre", code.join("\n")));
          code = null;
        } else code = [];
        return;
      }
      if (code !== null) {
        code.push(line);
        return;
      }
      const heading = /^(#{1,3})\s+(.+)$/.exec(line);
      const bullet = /^\s*(?:[-*]|\d+\.)\s+(.+)$/.exec(line);
      if (heading) {
        flush();
        fragment.append(node(`h${heading[1].length}`, heading[2]));
      } else if (bullet) {
        if (paragraph.length) flush();
        if (!list) {
          list = node("ul");
          fragment.append(list);
        }
        list.append(node("li", bullet[1]));
      } else if (!line.trim()) flush();
      else {
        list = null;
        paragraph.push(line);
      }
    });
    flush();
    if (code !== null) fragment.append(node("pre", code.join("\n")));
    return fragment;
  }
  function showGuide(guide) {
    state.guideSlug = guide.slug;
    clear($("guide-content"), markdown(guide.body));
    document
      .querySelectorAll("#guide-list button")
      .forEach((item) =>
        item.setAttribute(
          "aria-current",
          String(item.dataset.slug === guide.slug),
        ),
      );
  }
  async function loadGuides() {
    try {
      const data = await api("api/guide");
      if (!state.authenticated) return;
      state.guides = data.pages;
      clear($("guide-list"));
      if (!data.pages.length) {
        clear(
          $("guide-content"),
          empty("Руководства не установлены. Проверьте GUIDE_DIR."),
        );
        return;
      }
      data.pages.forEach((guide) => {
        const item = button(guide.title, () => showGuide(guide), "");
        item.dataset.slug = guide.slug;
        $("guide-list").append(item);
      });
      showGuide(
        data.pages.find((guide) => guide.slug === state.guideSlug) ||
          data.pages[0],
      );
    } catch (error) {
      if (state.authenticated) clear($("guide-content"), empty(error.message));
    }
  }
  function showFile() {
    if (!state.template) return;
    const file = state.template.files[Number($("template-file").value)];
    $("file-content").textContent = file ? file.content : "";
    status($("template-status"));
  }
  function showTemplate(template) {
    state.template = template;
    $("template-viewer").hidden = false;
    $("template-title").textContent = template.name;
    clear($("template-file"));
    template.files.forEach((file, index) =>
      $("template-file").append(new Option(file.path, index)),
    );
    showFile();
    $("template-viewer").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  async function loadTemplates() {
    try {
      const data = await api("api/templates");
      if (!state.authenticated) return;
      state.templates = data.templates;
      clear($("templates"));
      if (!data.templates.length) {
        $("templates").append(
          empty("Шаблоны не установлены. Проверьте TEMPLATE_DIR."),
        );
        return;
      }
      data.templates.forEach((template, index) => {
        const card = node("section", undefined, "card template-card");
        const icon = node(
          "span",
          ["⌘", "⧉", "↻"][index % 3],
          `tile-icon ${["teal", "purple", "amber"][index % 3]}`,
        );
        icon.setAttribute("aria-hidden", "true");
        card.append(
          icon,
          node("h2", template.name),
          node("p", template.description),
          button(
            "Посмотреть исходники →",
            () => showTemplate(template),
            "button secondary",
          ),
        );
        $("templates").append(card);
      });
    } catch (error) {
      if (state.authenticated) clear($("templates"), empty(error.message));
    }
  }
  function hub(tab) {
    document.querySelectorAll("[data-hub]").forEach((button) => {
      const active = button.dataset.hub === tab;
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    });
    ["templates", "guides", "api"].forEach((key) => {
      $(`hub-${key}`).hidden = key !== tab;
    });
  }
  function navigate() {
    const requested = location.hash.slice(1);
    const page = Object.hasOwn(pages, requested) ? requested : "overview";
    state.page = page;
    document.querySelectorAll("[data-page]").forEach((link) => {
      if (link.dataset.page === page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    Object.keys(pages).forEach((key) => {
      $(`page-${key}`).hidden = key !== page;
    });
    $("breadcrumb").textContent = pages[page];
    if (!state.authenticated) return;
    notice("");
    if (page === "overview" || page === "operations") void overview();
    if (page === "ai") void documents();
    if (page === "ml") void ml();
    if (page === "developer") {
      if (!state.templates.length) void loadTemplates();
      if (!state.guides.length) void loadGuides();
    }
  }
  function download(content, filename, type = "text/plain;charset=utf-8") {
    const url = URL.createObjectURL(new Blob([content], { type }));
    const anchor = node("a");
    anchor.href = url;
    anchor.download = filename.replace(/[\\/:*?"<>|]/g, "_");
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }
  function tar(files) {
    const encoder = new TextEncoder();
    const chunks = [];
    files.forEach((file) => {
      const path = String(file.path);
      if (
        !/^[A-Za-z0-9_./-]+$/.test(path) ||
        path.startsWith("/") ||
        path.split("/").includes("..") ||
        encoder.encode(path).length > 99
      )
        throw new Error(
          "Неподдерживаемое имя файла в архиве. Скачайте файл отдельно.",
        );
      const data = encoder.encode(file.content);
      const header = new Uint8Array(512);
      const write = (offset, text) => header.set(encoder.encode(text), offset);
      write(0, path);
      write(100, "0000644\0");
      write(108, "0000000\0");
      write(116, "0000000\0");
      write(124, data.length.toString(8).padStart(11, "0") + "\0");
      write(136, "00000000000\0");
      write(148, "        ");
      write(156, "0");
      write(257, "ustar\0");
      write(263, "00");
      const checksum = header.reduce((sum, byte) => sum + byte, 0);
      write(148, checksum.toString(8).padStart(6, "0") + "\0 ");
      chunks.push(header, data);
      if (data.length % 512)
        chunks.push(new Uint8Array(512 - (data.length % 512)));
    });
    chunks.push(new Uint8Array(1024));
    return new Blob(chunks, { type: "application/x-tar" });
  }
  async function platformLinks() {
    let config = {};
    try {
      const response = await fetch(
        new URL("static/platform.json", document.baseURI),
        { credentials: "same-origin" },
      );
      if (response.ok) config = await response.json();
    } catch (_) {
      /* Optional public metadata. */
    }
    if (!config || typeof config !== "object") config = {};
    [
      "console_url",
      "mlflow_url",
      "prediction_url",
      "developer_api_url",
    ].forEach((key) => {
      let valid = null;
      try {
        const url = new URL(config[key], document.baseURI);
        if (
          typeof config[key] === "string" &&
          config[key].trim() &&
          ["http:", "https:"].includes(url.protocol) &&
          !url.username &&
          !url.password
        )
          valid = url.href;
      } catch (_) {
        /* Hide unpublished links. */
      }
      document.querySelectorAll(`[data-link="${key}"]`).forEach((link) => {
        link.hidden = !valid;
        if (valid) link.href = valid;
        else link.removeAttribute("href");
      });
      document
        .querySelectorAll(`[data-unavailable="${key}"]`)
        .forEach((note) => {
          note.hidden = Boolean(valid);
        });
    });
    if (typeof config.source_path === "string")
      $("source-path").textContent = config.source_path;
  }
  function can(permission) {
    return state.authenticated && state.user?.permissions?.includes(permission);
  }
  function permissions() {
    document.querySelectorAll("[data-permission]").forEach((element) => {
      const allowed = can(element.dataset.permission);
      element.hidden = !allowed;
      element.querySelectorAll("input, select, button").forEach((control) => {
        control.disabled = !allowed || (element.id === "train-form" && Boolean(state.job));
      });
    });
    document.querySelectorAll("[data-denied]").forEach((element) => {
      element.hidden = !state.authenticated || can(element.dataset.denied);
    });
  }
  function loginLink() {
    if (!state.loginUrl) return;
    const url = new URL(state.loginUrl);
    // Keep only our base path and known page; never forward callback/query data.
    const hash = Object.hasOwn(pages, location.hash.slice(1)) ? location.hash : "";
    url.searchParams.set("return_to", new URL(document.baseURI).pathname + hash);
    $("sign-in").href = url.href;
  }
  function configureAuth(config) {
    if (!["oidc", "token"].includes(config.mode))
      throw new Error("Неизвестный режим входа. Обратитесь к администратору.");
    state.authMode = config.mode;
    if (config.mode === "oidc") {
      const url = new URL(config.login_url, document.baseURI);
      if (typeof config.login_url !== "string" || url.origin !== location.origin ||
          url.pathname !== new URL("auth/login", document.baseURI).pathname ||
          url.username || url.password || url.search || url.hash)
        throw new Error("Некорректный адрес входа. Обратитесь к администратору.");
      state.loginUrl = url.href;
      loginLink();
    }
    $("account-login").hidden = config.mode !== "oidc";
    $("legacy-login").hidden = config.mode !== "token";
    $("token").disabled = config.mode !== "token";
    $("login-form").querySelector("button").disabled = config.mode !== "token";
    document.querySelectorAll("[data-sso]").forEach((element) => {
      element.hidden = config.mode !== "oidc";
    });
  }
  function openApplication(session) {
    if (!session.authenticated || !session.user || !Array.isArray(session.user.permissions))
      throw new Error("Не удалось проверить учётную запись. Повторите вход.");
    state.user = session.user;
    state.authenticated = true;
    const user = state.user;
    const identity = [user.name, user.email, user.role].filter(Boolean).join(" · ");
    clear($("account-identity"),
      node("span", [user.name, user.email].filter(Boolean).join(" · "), "account-name"),
      node("span", user.role, "account-role"));
    $("account-identity").title = identity;
    $("account-identity").hidden = false;
    permissions();
    $("login-view").hidden = true;
    $("application").hidden = false;
    $("logout").hidden = false;
    navigate();
  }
  function logoutNavigation(value) {
    if (typeof value !== "string" || !value) return null;
    const url = new URL(value, document.baseURI);
    if (url.username || url.password ||
        !(url.protocol === "https:" || (url.protocol === "http:" &&
          ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname))))
      throw new Error("Некорректный адрес выхода. Обратитесь к администратору.");
    return url.href;
  }
  $("login-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (state.authMode !== "token") return;
    void busy(event.currentTarget, async () => {
      status($("login-status"), "Проверяем токен…");
      try {
        const request = api("api/session", {
          method: "POST",
          body: JSON.stringify({ token: $("token").value }),
        });
        $("token").value = "";
        await request;
        openApplication(await api("api/session"));
        $("main").focus();
      } catch (error) {
        status($("login-status"), error.message, true);
      } finally {
        $("token").value = "";
      }
    });
  });
  $("logout").addEventListener("click", async () => {
    $("logout").disabled = true;
    try {
      const result = await api("api/session", { method: "DELETE" });
      lock("Вы вышли из платформы.");
      if (state.authMode === "oidc") {
        const url = logoutNavigation(result.logout_url);
        if (url) window.location.assign(url);
        else status($("login-status"), "Сессия портала завершена. Выход из службы идентификации не подтверждён.", true);
      }
    } catch (error) {
      if (error.status === 401) lock("Сессия завершена.");
      else if (state.authenticated) notice(`Не удалось завершить сессию: ${error.message}`, true);
      else status($("login-status"), `Сессия портала завершена. ${error.message}`, true);
    } finally {
      $("logout").disabled = false;
    }
  });
  ["refresh-overview", "refresh-operations"].forEach((id) =>
    $(id).addEventListener("click", () => {
      notice("");
      void overview();
    }),
  );
  $("refresh-documents").addEventListener("click", () => void documents());
  $("upload-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!can("upload")) return;
    void busy(event.currentTarget, async () => {
      const file = $("document-file").files[0];
      if (!file) return;
      if (file.size > 2 * 1024 * 1024) {
        status($("upload-status"), "Файл превышает лимит 2 МиБ.", true);
        return;
      }
      status(
        $("upload-status"),
        "Извлекаем текст и вычисляем локальные embeddings…",
      );
      const form = new FormData();
      form.append("file", file);
      try {
        const result = await api("api/documents", {
          method: "POST",
          body: form,
        });
        if (!state.authenticated) return;
        status(
          $("upload-status"),
          `Готово: ${result.title}, ${result.chunk_count} фрагм. Повторная загрузка того же текста не создаёт копию.`,
        );
        $("document-file").value = "";
        await documents();
      } catch (error) {
        status($("upload-status"), error.message, true);
      }
    });
  });
  $("query-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const mode = event.submitter?.value === "search" ? "search" : "chat";
    void busy(event.currentTarget, async () => {
      clear($("answer"));
      clear($("sources"));
      status(
        $("query-status"),
        mode === "chat"
          ? "Ищем контекст и генерируем ответ. На CPU это может занять время…"
          : "Выполняем векторный поиск…",
      );
      try {
        const result = await api(`api/${mode}`, {
          method: "POST",
          body: JSON.stringify({
            question: $("question").value,
            top_k: Number($("top-k").value),
          }),
        });
        if (!state.authenticated) return;
        if (mode === "chat")
          $("answer").append(
            node("div", result.answer, "answer-text"),
            node(
              "p",
              `${result.model} · ${format(result.latency_ms / 1000)} с · Сверьте вывод с источниками ниже.`,
              "answer-meta",
            ),
          );
        else
          $("answer").append(
            node(
              "p",
              "Результат семантического поиска. Генерация ответа не запускалась.",
              "answer-meta",
            ),
          );
        renderSources(result.sources);
        status($("query-status"), "Готово.");
      } catch (error) {
        status($("query-status"), error.message, true);
      }
    });
  });
  $("refresh-ml").addEventListener("click", () => void ml());
  $("train-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!can("train")) return;
    void busy(event.currentTarget, async () => {
      status($("training-status"), "Отправляем задачу…");
      try {
        const job = await api("api/train", {
          method: "POST",
          body: JSON.stringify({
            seed: Number($("seed").value),
            n_estimators: Number($("estimators").value),
          }),
        });
        if (!state.authenticated) return;
        state.job = job.job_id;
        status(
          $("training-status"),
          `Задача ${job.job_id}: ${statuses[job.status] || job.status}`,
        );
        void pollJob();
      } catch (error) {
        status($("training-status"), error.message, true);
      }
    }).then(() => {
      $("train-form").querySelector("button").disabled = !can("train") || Boolean(state.job);
    });
  });
  $("resume-job").addEventListener("click", () => void pollJob());
  $("compare-runs").addEventListener("click", () => {
    const selected = state.runs.filter((run) => state.selected.has(run.run_id));
    const metrics = [
      ...new Set(selected.flatMap((run) => Object.keys(run.metrics))),
    ].sort();
    const params = [
      ...new Set(selected.flatMap((run) => Object.keys(run.params))),
    ].sort();
    clear(
      $("comparison"),
      node("h3", "Сравнение выбранных запусков", "comparison-title"),
      table(
        [
          "Параметр / метрика",
          ...selected.map((run) => run.name || run.run_id),
        ],
        [
          ...metrics.map((key) => [
            key,
            ...selected.map((run) => run.metrics[key]),
          ]),
          ...params.map((key) => [
            key,
            ...selected.map((run) => run.params[key]),
          ]),
          ["Версия", ...selected.map((run) => run.model_version)],
          ["Run ID", ...selected.map((run) => run.run_id)],
        ],
      ),
    );
  });
  $("predict-form").addEventListener("submit", (event) => {
    event.preventDefault();
    void busy(event.currentTarget, async () => {
      const version = $("model-version").value;
      if (!version) {
        clear(
          $("prediction"),
          empty("Сначала выберите зарегистрированную версию."),
        );
        return;
      }
      clear($("prediction"), empty("Выполняем прогноз…"));
      try {
        const result = await api("api/predict", {
          method: "POST",
          body: JSON.stringify({
            features: [0, 1, 2, 3].map((index) =>
              Number($(`feature-${index}`).value),
            ),
            version,
          }),
        });
        if (!state.authenticated) return;
        const box = node("div", undefined, "prediction-result");
        box.append(
          node("strong", result.label),
          node(
            "p",
            `Класс: ${result.prediction} · Версия: ${result.model_version}`,
          ),
          node(
            "p",
            `Вероятности (setosa / versicolor / virginica): ${result.probabilities.map((value) => `${format(value * 100)}%`).join(" / ")}`,
          ),
        );
        clear($("prediction"), box);
      } catch (error) {
        clear($("prediction"), empty(error.message));
      }
    });
  });
  document.querySelectorAll("[data-hub]").forEach((tab) => {
    tab.addEventListener("click", () => hub(tab.dataset.hub));
    tab.addEventListener("keydown", (event) => {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const tabs = [...document.querySelectorAll("[data-hub]")];
        const current = tabs.indexOf(tab);
        const index =
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? tabs.length - 1
              : (current +
                  (event.key === "ArrowRight" ? 1 : -1) +
                  tabs.length) %
                tabs.length;
        hub(tabs[index].dataset.hub);
        tabs[index].focus();
      }
    });
  });
  $("template-file").addEventListener("change", showFile);
  $("copy-file").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("file-content").textContent);
      status($("template-status"), "Файл скопирован.");
    } catch (_) {
      status(
        $("template-status"),
        "Буфер обмена недоступен. Скачайте файл или выделите текст вручную.",
        true,
      );
    }
  });
  $("download-file").addEventListener("click", () => {
    const file = state.template?.files[Number($("template-file").value)];
    if (file) download(file.content, file.path.split("/").pop());
  });
  $("download-template").addEventListener("click", () => {
    if (!state.template) return;
    try {
      download(
        tar(state.template.files),
        `${state.template.name}.tar`,
        "application/x-tar",
      );
      status(
        $("template-status"),
        "Архив скачан. Распакуйте: tar -xf имя-архива.tar",
      );
    } catch (error) {
      status($("template-status"), error.message, true);
    }
  });
  $("open-operations-guide").addEventListener("click", () => {
    state.guideSlug = "08-restart-recovery";
    hub("guides");
    const guide = state.guides.find((guide) => guide.slug === state.guideSlug);
    if (guide) showGuide(guide);
  });
  clear(
    $("api-routes"),
    table(
      ["Метод", "Путь", "Назначение"],
      [
        ["GET", "/api/auth/config", "Режим входа (публичный)"],
        ["GET", "/auth/login", "Вход с учётной записью"],
        ["GET / DELETE", "/api/session", "Учётная запись / выйти"],
        ["POST", "/api/session", "Вход только в режиме совместимости"],
        ["GET", "/api/overview", "Счётчики и зависимости"],
        ["GET / POST", "/api/documents", "Библиотека / загрузить файл"],
        ["DELETE", "/api/documents/{id}", "Удалить документ и векторы"],
        ["POST", "/api/search · /api/chat", "Поиск / ответ с источниками"],
        ["GET", "/api/experiments · /api/models", "Запуски / registry"],
        ["POST", "/api/train", "Запустить ограниченную задачу"],
        ["GET", "/api/jobs/{id}", "Состояние задачи"],
        ["POST", "/api/predict", "Прогноз выбранной версии Iris"],
        ["GET", "/api/guide · /api/templates", "Руководства / исходники"],
        ["GET", "/health · /ready · /metrics", "Процесс / БД / метрики HTTP"],
      ],
    ),
  );
  window.addEventListener("hashchange", () => {
    loginLink();
    navigate();
  });
  void platformLinks();
  navigate();
  void (async () => {
    try {
      configureAuth(await api("api/auth/config"));
      openApplication(await api("api/session"));
    } catch (error) {
      status(
        $("login-status"),
        error.status === 401
          ? (state.authMode === "oidc" ? "Войдите с учётной записью команды, чтобы начать работу." : "Введите токен, чтобы начать работу.")
          : `${error.message} Обновите страницу для повторной проверки.`,
        error.status !== 401,
      );
    }
  })();
})();
