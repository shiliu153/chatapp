// 仅增强运营台工具页。搜索、JSON 草稿和远端配置原文都不写入浏览器存储。
(() => {
  const settings = document.querySelector('.settings');
  const find = settings.querySelector('.find');
  if (find) {
    const input = find.querySelector('input');
    const filters = find.querySelectorAll('[data-filter]');
    const list = settings.querySelector('.settings-list');
    const empty = settings.querySelector('.empty');
    let filter = '';

    function search() {
      const query = input.value.trim().toLowerCase();
      let count = 0;
      for (const row of list.children) {
        row.hidden = !(row.dataset.search.toLowerCase().includes(query) &&
          (!filter || row.dataset.tags.split(' ').includes(filter)));
        if (!row.hidden) count++;
      }
      find.querySelector('output').value = count + ' 项';
      list.hidden = !count;
      empty.hidden = !!count;
      filters.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.filter === filter)));
    }

    function reveal() {
      const target = document.getElementById(location.hash.slice(1));
      if (target instanceof HTMLDetailsElement) target.open = true;
    }
    reveal();
    window.addEventListener('hashchange', reveal);
    find.hidden = false;
    input.addEventListener('input', search);
    filters.forEach(button => button.addEventListener('click', () => {
      filter = button.dataset.filter;
      search();
    }));
    empty.querySelector('button').addEventListener('click', () => {
      input.value = filter = '';
      search();
      input.focus();
    });
    search();

    // 只替换返回的列表，避免切换一个工具后丢失筛选和已展开的服务。
    list.addEventListener('submit', async event => {
      const button = event.submitter;
      if (!button?.matches('.switch')) return;
      event.preventDefault();
      if (list.ariaBusy === 'true') return;
      const error = document.querySelector('#request-error');
      error.hidden = true;
      list.ariaBusy = 'true';
      button.disabled = true;
      try {
        const response = await fetch(event.target.action, {method: 'POST', body: new FormData(event.target)});
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        const updated = page.querySelector('.settings-list');
        if (!response.ok || !updated || new URL(response.url).pathname !== location.pathname) {
          throw new Error();
        }
        list.querySelectorAll('details[open][id]').forEach(details => {
          const next = page.getElementById(details.id);
          if (next) next.open = true;
        });
        const action = button.form.action;
        list.replaceChildren(...updated.children);
        search();
        const notice = page.querySelector('.ops-notice.error');
        if (notice) {
          error.textContent = notice.textContent;
          error.hidden = false;
        }
        const next = [...list.querySelectorAll('.switch')].find(item => item.form.action === action);
        if (next && !next.closest('.setting').hidden) next.focus({preventScroll: true});
        else input.focus();
      } catch {
        error.textContent = '无法确认切换结果，请刷新页面核对状态。';
        error.hidden = false;
      } finally {
        button.disabled = false;
        list.ariaBusy = 'false';
      }
    });
  }

  const form = document.querySelector('#mcp-editor');
  if (!form) return;
  const {key, endpoint, credential_ref: ref} = form.elements;
  const modes = form.querySelector('.segments');
  const fields = form.querySelector('[data-connection]');
  const panel = form.querySelector('[data-json]');
  const editor = panel.querySelector('textarea');
  const choice = panel.querySelector('select');
  const example = panel.querySelector('[data-example]');
  const status = panel.querySelector('[role=status]');
  const pretty = value => JSON.stringify(value, null, 2);

  // 文本框没有 name。仅把已校验的服务标识、地址和凭据变量名交给原有保存入口。
  function readServer() {
    let config;
    try {
      config = JSON.parse(editor.value);
    } catch {
      throw new Error('JSON 格式有误，请检查引号、括号和逗号。');
    }
    const servers = config?.mcpServers;
    if (!servers || typeof servers !== 'object' || Array.isArray(servers) || Object.keys(config).length !== 1) {
      throw new Error('请粘贴包含 mcpServers 的配置对象。');
    }
    const names = Object.keys(servers);
    const previous = key.readOnly ? key.value : choice.value;
    choice.replaceChildren(...names.map(name => new Option(name, name)));
    if (names.includes(previous)) choice.value = previous;
    choice.parentElement.hidden = names.length < 2 || key.readOnly;
    const name = choice.value;
    if (!/^[a-z0-9][a-z0-9_-]{0,49}$/.test(name)) throw new Error('服务标识需以小写字母或数字开头，最多 50 个字符。');
    if (key.readOnly && name !== key.value) throw new Error('编辑时不能修改服务标识。');
    const server = servers[name];
    if (!server || typeof server.url !== 'string' || !/^https:\/\/[a-z0-9.-]+(?::443)?\/[a-zA-Z0-9_/.-]*$/.test(server.url) || server.url.length > 200) {
      throw new Error('仅支持带路径的公网 HTTPS 地址，不支持命令、查询参数或明文凭据。');
    }
    if (Object.keys(server).some(field => !['url', 'headers'].includes(field))) {
      throw new Error('仅支持 url 和 headers，请移除其他设置。');
    }
    let credential = '';
    if ('headers' in server) {
      const headers = server.headers;
      if (!headers || typeof headers !== 'object' || Array.isArray(headers)) throw new Error('headers 必须是对象。');
      const entries = Object.entries(headers);
      if (entries.length) {
        const [header, value] = entries[0];
        const match = typeof value === 'string' && /^Bearer \$\{env:(BOT_MCP_TOKEN_[A-Z0-9_]{1,50})\}$/.exec(value);
        if (entries.length !== 1 || header.toLowerCase() !== 'authorization' || !match) {
          throw new Error('仅支持 Authorization 的 Bearer 环境变量引用，请勿粘贴明文密钥。');
        }
        credential = match[1];
      }
    }
    return {name, url: server.url, credential, config};
  }

  function validate() {
    if (example) example.hidden = !!editor.value.trim();
    choice.parentElement.hidden = true;
    status.classList.remove('ops-error');
    try {
      const result = readServer();
      status.textContent = '将保存 ' + result.name + ' · ' + result.url;
      return result;
    } catch (error) {
      status.textContent = error.message;
      status.classList.add('ops-error');
      return null;
    }
  }

  function applyJson() {
    const result = validate();
    if (!result) {
      editor.focus();
      return false;
    }
    key.value = result.name;
    endpoint.value = result.url;
    ref.value = result.credential;
    return true;
  }

  function setMode(json) {
    if (panel.hidden === !json) return;
    if (json) {
      if (!ref.reportValidity()) return;
      const server = {url: endpoint.value};
      if (ref.value) server.headers = {Authorization: 'Bearer ${env:' + ref.value + '}'};
      editor.value = key.value || endpoint.value || ref.value
        ? pretty({mcpServers: {[key.value || '']: server}}) : '';
      if (editor.value) validate();
      else {
        status.textContent = '';
        status.classList.remove('ops-error');
        choice.parentElement.hidden = true;
        if (example) example.hidden = false;
      }
    } else if (editor.value.trim() && !applyJson()) {
      if (!window.confirm('JSON 尚未通过校验。放弃这次 JSON 修改并返回表单？')) return;
    }
    fields.hidden = json;
    panel.hidden = !json;
    for (const field of fields.querySelectorAll('input')) field.disabled = json;
    modes.querySelectorAll('button').forEach(button =>
      button.setAttribute('aria-pressed', String((button.dataset.mode === 'json') === json)));
    if (json) editor.focus();
  }

  modes.hidden = false;
  modes.querySelectorAll('button').forEach(button =>
    button.addEventListener('click', () => setMode(button.dataset.mode === 'json')));
  editor.addEventListener('input', validate);
  choice.addEventListener('change', validate);
  example?.addEventListener('click', () => {
    editor.value = pretty(JSON.parse(editor.placeholder));
    validate();
    editor.focus();
  });
  panel.querySelector('[data-format]').addEventListener('click', () => {
    const result = validate();
    if (result) editor.value = pretty(result.config);
  });
  panel.querySelector('[data-copy]').addEventListener('click', async () => {
    const result = validate();
    if (!result) return;
    try {
      await navigator.clipboard.writeText(pretty({mcpServers: {[result.name]: result.config.mcpServers[result.name]}}));
      status.textContent = '已复制所选服务配置。';
    } catch {
      status.textContent = '浏览器未允许复制，请手动复制所选服务。';
    }
  });
  form.addEventListener('submit', event => {
    if (panel.hidden) return;
    if (!applyJson()) event.preventDefault();
    else for (const field of fields.querySelectorAll('input')) field.disabled = false;
  });
  if (location.hash === '#json') setMode(true);
})();
