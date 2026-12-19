'use strict';

const isFirefox = typeof browser !== 'undefined' && !!browser.runtime;
const ext = isFirefox ? browser : chrome;
const API = 'http://127.0.0.1:8765';

const state = {
  tab: null,
  record: { pageUrl: '', pageTitle: '', items: [] },
  settings: { autoSend: true, quality: 'best', apiToken: '' },
  online: false,
  busy: false,
};

const el = (id) => document.getElementById(id);

function call(fn, ...args) {
  if (isFirefox) {
    try {
      return Promise.resolve(fn(...args));
    } catch (error) {
      return Promise.reject(error);
    }
  }
  return new Promise((resolve, reject) => {
    try {
      fn(...args, (result) => {
        const error = chrome.runtime.lastError;
        if (error) reject(new Error(error.message));
        else resolve(result);
      });
    } catch (error) {
      reject(error);
    }
  });
}

async function fetchJson(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 5000);
  try {
    const token = state.settings.apiToken;
    const headers = { ...options.headers };
    if (token) headers['X-Abrek-Token'] = token;
    const response = await fetch(url, {
      ...options,
      headers,
      signal: controller.signal,
      cache: 'no-store',
      credentials: 'omit',
    });
    if (!response.ok) {
      let detail = '';
      try {
        const data = await response.json();
        detail = data && data.error ? String(data.error) : '';
      } catch {
        // Gövde JSON değilse durum koduyla yetin.
      }
      const error = new Error(detail || `HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

function postJson(path, body) {
  return fetchJson(API + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

function isPrivateIPv4(host) {
  const parts = String(host || '').split('.');
  if (parts.length !== 4 || !parts.every((part) => /^\d{1,3}$/.test(part))) return true;
  const octets = parts.map(Number);
  if (octets.some((octet) => octet < 0 || octet > 255)) return true;
  const [a, b, c] = octets;
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 198 && b === 51 && c === 100) return true;
  if (a === 203 && b === 0 && c === 113) return true;
  if (a === 233 && b === 252 && c === 0) return true;
  if (a >= 224) return true;
  return false;
}

function isPrivateHostname(hostname) {
  let host = String(hostname || '').trim().toLowerCase();
  if (host.startsWith('[') && host.endsWith(']')) host = host.slice(1, -1);
  while (host.endsWith('.')) host = host.slice(0, -1);
  if (!host) return true;
  if (
    host === 'localhost' ||
    host === 'metadata' ||
    host === 'ip6-localhost' ||
    host === 'ip6-loopback' ||
    host.endsWith('.localhost') ||
    host.endsWith('.local') ||
    host.endsWith('.localdomain') ||
    host.endsWith('.internal')
  ) return true;
  if (host.includes(':')) {
    if (host === '::' || host === '::1') return true;
    const tail = host.slice(host.lastIndexOf(':') + 1);
    if (tail.includes('.')) return isPrivateIPv4(tail);
    const first = parseInt(host.split(':')[0] || '0', 16);
    if (Number.isNaN(first) || first === 0) return true;
    if ((first & 0xfe00) === 0xfc00) return true;
    if ((first & 0xffc0) === 0xfe80) return true;
    if ((first & 0xffc0) === 0xfec0) return true;
    if ((first & 0xff00) === 0xff00) return true;
    if (first === 0x2001 && host.startsWith('2001:db8:')) return true;
    return false;
  }
  const parts = host.split('.');
  if (parts.length === 4 && parts.every((part) => /^\d{1,3}$/.test(part))) {
    return isPrivateIPv4(host);
  }
  if (/^[0-9]+$/.test(host)) return true;
  return false;
}

function isSafeHttpUrl(url) {
  if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return false;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    return !isPrivateHostname(parsed.hostname);
  } catch {
    return false;
  }
}

function isHttp(url) {
  return isSafeHttpUrl(url);
}

function hostname(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return '';
  }
}

function fileName(url) {
  try {
    const parsed = new URL(url);
    return decodeURIComponent(parsed.pathname.split('/').filter(Boolean).pop() || '');
  } catch {
    return '';
  }
}

function formatSize(bytes) {
  const value = Number(bytes) || 0;
  if (value <= 0) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let index = 0;
  let amount = value;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount >= 10 ? amount.toFixed(0) : amount.toFixed(1)} ${units[index]}`;
}

function kindLabel(kind) {
  return { hls: 'HLS', dash: 'DASH', page: 'SAYFA', direct: 'MEDYA' }[kind] || 'MEDYA';
}

function pathnameOf(url) {
  try {
    return new URL(url).pathname.toLowerCase();
  } catch {
    return '';
  }
}

function isMasterPlaylist(url) {
  return /(?:^|[\/_.-])master(?:[\/_.-]|$)/.test(pathnameOf(url));
}

function isJunkCapturedUrl(url) {
  if (!isHttp(url)) return true;
  const pathname = pathnameOf(url);
  if (/(?:^|[\/_.-])(?:sublist|subtitles?|captions?|vtt|srt|ass|ssa)(?:[\/_.-]|$)/i.test(pathname)) return true;
  if (/\/embed(?:\/|$)/i.test(pathname) &&
      !/\.(mp4|webm|mkv|mov|m4v|avi|flv|ogv|mp3|m4a|aac|ogg|opus|wav|flac|m3u8|mpd)$/i.test(pathname)) return true;
  return false;
}

function itemRank(item) {
  const kind = String((item && item.kind) || 'direct');
  const url = String((item && item.url) || '');
  if (kind === 'page') return 90;
  if (kind === 'hls') {
    if (isMasterPlaylist(url)) return 0;
    if (/\.m3u8(?:$|[?#])/i.test(url)) return 2;
    return 3;
  }
  if (kind === 'direct') {
    if (/\.(mp4|webm|mkv|mov|m4v)(?:$|[?#])/i.test(url)) return 1;
    if (/\.(mp3|m4a|aac|ogg|opus|wav|flac)(?:$|[?#])/i.test(url)) return 6;
    return 4;
  }
  if (kind === 'dash') return 5;
  return 7;
}

function rankedItems(items) {
  const all = (Array.isArray(items) ? items.filter(Boolean) : [])
    .filter((item) => !isJunkCapturedUrl(item.url));
  const media = all.filter((item) => item.kind !== 'page');
  const list = media.length ? media : all;
  return list.slice().sort((a, b) => itemRank(a) - itemRank(b));
}

function primaryItem() {
  return rankedItems(state.record.items)[0] || null;
}

function itemLabel(item) {
  if (!item) return 'MEDYA';
  if (isMasterPlaylist(item.url)) return 'ANA VİDEO';
  if (item.kind === 'page') return 'SAYFA';
  return item.label || kindLabel(item.kind);
}

function setStatus(mode, text) {
  const status = el('status');
  status.className = `status ${mode}`;
  el('statusText').textContent = text;
}

function setPairingAttention(active) {
  const card = el('securityCard');
  if (card) card.classList.toggle('needs-pairing', !!active);
}

function reportApiError(error, fallbackMessage) {
  if (error && error.status === 403) {
    setStatus('warn', 'Eşleştirme gerekli');
    setPairingAttention(true);
    if (el('apiToken')) el('apiToken').focus();
    const card = el('securityCard');
    if (card && card.scrollIntoView) {
      try {
        card.scrollIntoView({ block: 'nearest' });
      } catch {}
    }
    toast('Eşleştirme gerekli: Ayarlar’daki erişim anahtarını eklentiye yapıştırıp Kaydet’e basın.', true);
    return;
  }
  if (error && Number.isInteger(error.status)) {
    toast(error.message || fallbackMessage, true);
    return;
  }
  state.online = false;
  setStatus('offline', 'Uygulama kapalı');
  toast(fallbackMessage, true);
}

function toast(message, error = false) {
  const node = el('toast');
  node.textContent = message;
  node.className = `toast show${error ? ' error' : ''}`;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => {
    node.className = 'toast';
  }, 3800);
}

function updateButtons() {
  const restricted = !state.tab || !isHttp(state.tab.url);
  el('downloadPage').disabled = !state.online || restricted || state.busy;
  el('clear').disabled = state.busy || state.record.items.length === 0;
  document.querySelectorAll('.item-actions button[data-action="download"], .item-actions button[data-action="send"]').forEach((button) => {
    button.disabled = !state.online || state.busy;
  });
}

async function saveRecord() {
  if (!state.tab) return;
  await call(ext.storage.local.set.bind(ext.storage.local), { [`tab:${state.tab.id}`]: state.record });
}

async function saveSettings() {
  await call(ext.storage.local.set.bind(ext.storage.local), { settings: state.settings });
}

async function markSent(url) {
  for (const item of state.record.items) {
    if (item.url === url) item.sent = true;
  }
  await saveRecord();
  render();
}

function notifyBackground(message) {
  try {
    const result = ext.runtime.sendMessage(message);
    if (result && typeof result.catch === 'function') result.catch(() => {});
  } catch {
    // Arka plan yoksa sessizce geç.
  }
}

let pairingHintShown = false;

async function checkHealth() {
  try {
    const health = await fetchJson(`${API}/api/health`);
    state.online = true;
    const needsPairing = !!(health.token_required && health.token_ok === false);
    setPairingAttention(needsPairing);
    if (needsPairing) {
      setStatus('warn', state.settings.apiToken ? 'Anahtar geçersiz' : 'Eşleştirme gerekli');
      if (!pairingHintShown) {
        pairingHintShown = true;
        const card = el('securityCard');
        if (card && card.scrollIntoView) {
          try {
            card.scrollIntoView({ block: 'nearest' });
          } catch {}
        }
      }
      updateButtons();
      return false;
    }
    pairingHintShown = false;
    setStatus('online', `Bağlı · v${health.version || ''}`.trim());
  } catch {
    state.online = false;
    setPairingAttention(false);
    setStatus('offline', 'Uygulama kapalı');
  }
  updateButtons();
  return state.online;
}

function createButton(label, className, action, handler) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = label;
  if (action) button.dataset.action = action;
  button.addEventListener('click', handler);
  return button;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast('Bağlantı kopyalandı.');
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand('copy');
      toast('Bağlantı kopyalandı.');
    } catch {
      toast('Bağlantı kopyalanamadı.', true);
    }
    area.remove();
  }
}

function renderItem(item, recommended = false) {
  const article = document.createElement('article');
  article.className = `item${recommended ? ' recommended' : ''}`;

  const top = document.createElement('div');
  top.className = 'item-top';
  const kind = document.createElement('span');
  kind.className = `kind ${item.kind || 'direct'}`;
  kind.textContent = itemLabel(item);
  const size = document.createElement('span');
  size.className = 'size';
  size.textContent = formatSize(item.size);
  top.append(kind, size);

  const title = document.createElement('div');
  title.className = 'item-title';
  title.textContent = item.title || item.pageTitle || fileName(item.url) || 'Video';
  title.title = item.url;

  const meta = document.createElement('div');
  meta.className = 'item-meta';
  const name = fileName(item.url);
  const pieces = [hostname(item.pageUrl || item.url)];
  if (name && name.length < 55) pieces.push(name);
  if (item.sent) pieces.push('✓ gönderildi');
  meta.textContent = pieces.filter(Boolean).join(' · ');

  const actions = document.createElement('div');
  actions.className = 'item-actions';
  const download = createButton(recommended ? 'Videoyu indir' : 'İndir', 'download', 'download', () => downloadItem(item));
  const copy = createButton('Bağlantıyı kopyala', 'link copy', '', () => copyText(item.url));
  actions.append(download, copy);

  article.append(top, title, meta, actions);
  return article;
}

function render() {
  const tab = state.tab;
  const pageTitle = state.record.pageTitle || (tab && tab.title) || 'Başlıksız sayfa';
  el('pageTitle').textContent = pageTitle;
  el('pageUrl').textContent = (tab && tab.url) || state.record.pageUrl || '';
  const items = rankedItems(state.record.items);
  el('count').textContent = String(items.length);

  const list = el('list');
  list.textContent = '';
  items.forEach((item, index) => {
    list.appendChild(renderItem(item, index === 0));
  });

  const best = items[0] || null;
  const source = el('primarySource');
  if (source) {
    if (best && best.kind !== 'page') {
      source.textContent = `Video kaynağı: ${itemLabel(best)} · ${fileName(best.url) || hostname(best.url) || 'medya'}`;
    } else {
      source.textContent = 'Video kaynağı: sayfa taranacak';
    }
  }

  const empty = el('empty');
  empty.classList.toggle('hidden', items.length > 0);
  if (items.length === 0) {
    const text = empty.querySelector('p');
    const sub = empty.querySelector('span');
    if (tab && !isHttp(tab.url)) {
      text.textContent = 'Bu sayfada video yakalanamaz.';
      sub.textContent = 'Normal bir web sayfası açıp videoyu oynatın.';
    } else {
      text.textContent = 'Bu sekmede henüz video yakalanmadı.';
      sub.textContent = 'Videoyu oynatın; ağdan gelen medya burada görünecek.';
    }
  }

  el('quality').value = state.settings.quality || 'best';
  el('autoSend').checked = state.settings.autoSend !== false;
  const tokenField = el('apiToken');
  if (tokenField && document.activeElement !== tokenField) {
    tokenField.value = state.settings.apiToken || '';
  }
  updateButtons();
}

async function downloadPage() {
  if (!state.tab || !isHttp(state.tab.url)) {
    toast('Bu sayfa indirilemez.', true);
    return;
  }
  if (!state.online) {
    toast('Önce Abrek Download uygulamasını açın.', true);
    return;
  }
  state.busy = true;
  updateButtons();
  try {
    const best = primaryItem();
    let result;
    if (best && best.kind !== 'page') {
      result = await postJson('/api/download', {
        url: best.url,
        page_url: best.pageUrl || state.tab.url,
        title: best.title || best.pageTitle || state.tab.title || '',
        kind: best.kind || 'direct',
        referer: best.referer || best.pageUrl || state.tab.url,
        quality: state.settings.quality || 'best',
      });
      if (!result.duplicate) await markSent(best.url);
    } else {
      result = await postJson('/api/download', {
        url: state.tab.url,
        page_url: state.tab.url,
        title: state.tab.title || '',
        kind: 'page',
        quality: state.settings.quality || 'best',
      });
    }
    toast(result.duplicate ? 'Bu video zaten kuyrukta.' : 'İndirme kuyruğuna eklendi.');
  } catch (error) {
    reportApiError(error, 'Abrek Download’ya ulaşılamadı. Uygulama açık mı?');
  } finally {
    state.busy = false;
    updateButtons();
  }
}

async function downloadItem(item) {
  if (!item || !isHttp(item.url)) {
    toast('Bu bağlantı yerel veya özel bir ağ adresine gidiyor; indirilemez.', true);
    return;
  }
  if (!state.online) {
    toast('Önce Abrek Download uygulamasını açın.', true);
    return;
  }
  state.busy = true;
  updateButtons();
  try {
    const result = await postJson('/api/download', {
      url: item.url,
      page_url: item.pageUrl || '',
      title: item.title || item.pageTitle || '',
      kind: item.kind || 'direct',
      referer: item.referer || item.pageUrl || '',
      quality: state.settings.quality || 'best',
    });
    await markSent(item.url);
    toast(result.duplicate ? 'Bu video zaten kuyrukta.' : 'İndirme kuyruğuna eklendi.');
  } catch (error) {
    reportApiError(error, 'Abrek Download’ya ulaşılamadı. Uygulama açık mı?');
  } finally {
    state.busy = false;
    updateButtons();
  }
}

async function sendAll() {
  if (!state.online) {
    toast('Önce Abrek Download uygulamasını açın.', true);
    return;
  }
  if (!state.record.items.length) {
    toast('Gönderilecek video yok.');
    return;
  }
  state.busy = true;
  updateButtons();
  let sent = 0;
  let lastError = null;
  for (const item of state.record.items) {
    if (!item || !isHttp(item.url)) continue;
    try {
      await postJson('/api/captures', {
        url: item.url,
        page_url: item.pageUrl || '',
        page_title: item.pageTitle || '',
        title: item.title || item.pageTitle || '',
        content_type: item.contentType || '',
        size: Number(item.size) || 0,
        kind: item.kind || 'direct',
        referer: item.referer || item.pageUrl || '',
        tab_id: state.tab ? state.tab.id : -1,
      });
      item.sent = true;
      sent += 1;
    } catch (error) {
      lastError = error;
      if (!(error && error.status === 403)) state.online = false;
      break;
    }
  }
  await saveRecord();
  state.busy = false;
  render();
  if (sent) {
    toast(`${sent} video uygulamaya gönderildi.`);
  } else if (lastError && lastError.status === 403) {
    reportApiError(lastError, 'Abrek Download’ya ulaşılamadı. Uygulama açık mı?');
  } else {
    setStatus('offline', 'Uygulama kapalı');
    toast('Abrek Download’ya ulaşılamadı. Uygulama açık mı?', true);
  }
}

async function clearList() {
  state.record.items = [];
  await saveRecord();
  if (state.tab) {
    try {
      await call(ext.action.setBadgeText.bind(ext.action), { tabId: state.tab.id, text: '' });
    } catch {
      // Sekme kapanmış olabilir.
    }
  }
  render();
  toast('Liste temizlendi.');
}

async function init() {
  const tabs = await call(ext.tabs.query.bind(ext.tabs), { active: true, currentWindow: true });
  state.tab = (tabs && tabs[0]) || null;
  if (!state.tab) {
    setStatus('offline', 'Sekme bulunamadı');
    render();
    return;
  }

  const key = `tab:${state.tab.id}`;
  const data = await call(ext.storage.local.get.bind(ext.storage.local), ['settings', key]);
  state.settings = Object.assign({ autoSend: true, quality: 'best', apiToken: '' }, data.settings || {});
  const stored = data[key];
  state.record = stored && typeof stored === 'object'
    ? {
        pageUrl: stored.pageUrl || state.tab.url || '',
        pageTitle: stored.pageTitle || state.tab.title || '',
        items: Array.isArray(stored.items) ? stored.items : [],
      }
    : { pageUrl: state.tab.url || '', pageTitle: state.tab.title || '', items: [] };

  if (state.record.pageUrl && state.tab.url && state.record.pageUrl !== state.tab.url) {
    state.record = { pageUrl: state.tab.url, pageTitle: state.tab.title || '', items: [] };
    await saveRecord();
  }

  render();
  checkHealth();
  notifyBackground({ type: 'retry-pending' });
  setInterval(checkHealth, 5000);
}

el('downloadPage').addEventListener('click', downloadPage);
el('clear').addEventListener('click', clearList);

el('quality').addEventListener('change', async (event) => {
  state.settings.quality = event.target.value;
  await saveSettings();
  const labels = { best: 'En iyi kalite (video + ses)', '2160': '2160p', '1440': '1440p', '1080': '1080p', '720': '720p', '480': '480p', audio: 'Sadece ses (MP3)' };
  toast(`Kalite: ${labels[state.settings.quality] || state.settings.quality}`);
});

el('autoSend').addEventListener('change', async (event) => {
  state.settings.autoSend = event.target.checked;
  await saveSettings();
  if (state.settings.autoSend) {
    toast('Otomatik gönderim açıldı.');
    if (state.record.items.length && state.online) await sendAll();
  } else {
    toast('Otomatik gönderim kapatıldı.');
  }
});

const tokenInput = el('apiToken');
let tokenHealthTimer = null;

async function applyTokenInput(showFeedback = false) {
  if (!tokenInput) return;
  clearTimeout(tokenHealthTimer);
  const value = tokenInput.value.trim();
  state.settings.apiToken = value;
  await saveSettings();
  const ok = await checkHealth();
  if (!showFeedback) return;
  if (!value) {
    toast('Erişim anahtarı temizlendi.', true);
  } else if (ok) {
    toast('Eşleştirme tamamlandı. Artık indirebilirsiniz.');
  } else if (!state.online) {
    toast('Abrek Download uygulamasına ulaşılamadı. Uygulama açık mı?', true);
  } else {
    toast('Anahtar geçersiz. Ayarlar → Erişim anahtarı’nı kopyalayıp yapıştırdığınızdan emin olun.', true);
  }
}

if (tokenInput) {
  tokenInput.addEventListener('input', () => {
    state.settings.apiToken = tokenInput.value.trim();
    clearTimeout(tokenHealthTimer);
    tokenHealthTimer = setTimeout(() => {
      saveSettings().then(() => checkHealth()).catch(() => {});
    }, 350);
  });
  tokenInput.addEventListener('change', () => {
    applyTokenInput(false).catch(() => {});
  });
  tokenInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      applyTokenInput(true).catch(() => {});
    }
  });
}

const saveTokenButton = el('saveToken');
if (saveTokenButton) {
  saveTokenButton.addEventListener('click', () => {
    applyTokenInput(true).catch(() => {});
  });
}

const tokenToggle = el('toggleToken');
if (tokenToggle) {
  tokenToggle.addEventListener('click', () => {
    const input = el('apiToken');
    if (!input) return;
    const reveal = input.type === 'password';
    input.type = reveal ? 'text' : 'password';
    tokenToggle.textContent = reveal ? 'Gizle' : 'Göster';
    tokenToggle.setAttribute(
      'aria-label',
      reveal ? 'Erişim anahtarını gizle' : 'Erişim anahtarını göster',
    );
    tokenToggle.setAttribute('aria-pressed', reveal ? 'true' : 'false');
    input.focus();
  });
}

ext.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local' || !state.tab) return;
  const key = `tab:${state.tab.id}`;
  if (changes[key]) {
    const record = changes[key].newValue;
    state.record = record && typeof record === 'object'
      ? {
          pageUrl: record.pageUrl || state.record.pageUrl,
          pageTitle: record.pageTitle || state.record.pageTitle,
          items: Array.isArray(record.items) ? record.items : [],
        }
      : { pageUrl: state.record.pageUrl, pageTitle: state.record.pageTitle, items: [] };
    render();
  }
  if (changes.settings) {
    const next = Object.assign({ autoSend: true, quality: 'best', apiToken: '' }, changes.settings.newValue || {});
    if (tokenInput && document.activeElement === tokenInput) {
      next.apiToken = state.settings.apiToken;
    }
    state.settings = next;
    render();
  }
});

init().catch(() => {
  setStatus('offline', 'Başlatılamadı');
  toast('Eklenti başlatılamadı. Sayfayı yenileyip tekrar deneyin.', true);
});
