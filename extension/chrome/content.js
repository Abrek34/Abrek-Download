'use strict';

/*
 * Sayfadaki <video>/<audio> etiketlerini ve performans kayıtlarını tarar.
 * Ağ isteklerini arka plan zaten izliyor; bu betik DOM'da kalan kaynakları yakalar.
 */

(() => {
  const isFirefox = typeof browser !== 'undefined' && !!browser.runtime;
  const ext = isFirefox ? browser : chrome;
  const MEDIA = /\.(mp4|webm|mkv|mov|m4v|m3u8|mpd|mp3|m4a|aac|ogg|opus)(?:$|[?#])/i;
  const seen = new Set();
  let lastPage = '';
  let lastHref = location.href;
  let pageInfoSent = false;
  let timer = null;
  const isInstagram = /(^|\.)instagram\.com$/i.test(location.hostname);

  function send(message) {
    try {
      const result = ext.runtime.sendMessage(message);
      if (result && typeof result.catch === 'function') result.catch(() => {});
    } catch {
      // Eklenti bağlamı kapanmış olabilir.
    }
  }

  function request(message) {
    // Firefox ve Chrome'da geri çağırma yerine Promise kullan. Firefox'ta
    // callback verilmezse Promise döner; callback'e bağlı kalmak menünün
    // "Yükleniyor…" durumunda kalmasına yol açıyordu.
    try {
      const result = ext.runtime.sendMessage(message);
      return result && typeof result.then === 'function'
        ? result
        : Promise.resolve(result);
    } catch (error) {
      return Promise.reject(error);
    }
  }

  function collect() {
    const urls = new Set();
    for (const element of document.querySelectorAll('video, audio, source')) {
      for (const value of [element.currentSrc, element.src, element.getAttribute('src')]) {
        if (!value || !/^https?:/i.test(value)) continue;
        if (MEDIA.test(value)) urls.add(value);
      }
    }
    // Instagram'da performance kayıtları onlarca varyant/prefetch medya URL'si
    // içerir ve "Yakalananlar" listesini doldurur. Burada yalnızca DOM'daki
    // <video> kaynaklarını kullanıyoruz; ağ istekleri arka plan tarafından
    // ayrıca filtrelenir.
    if (!isInstagram) {
      try {
        for (const entry of performance.getEntriesByType('resource')) {
          if (entry && entry.name && /^https?:/i.test(entry.name) && MEDIA.test(entry.name)) {
            urls.add(entry.name);
          }
        }
      } catch {
        // performance API kısıtlı olabilir.
      }
    }

    const fresh = [...urls].filter((url) => !seen.has(url));
    for (const url of fresh) seen.add(url);
    if (fresh.length) send({ type: 'dom-media', urls: fresh });

    const hasVideo = !!document.querySelector('video');
    const pageKey = location.href + '\n' + document.title;
    const pageChanged = pageKey !== lastPage;
    if (pageChanged) {
      lastPage = pageKey;
      pageInfoSent = false;
      send({
        type: 'page-info',
        pageUrl: location.href,
        pageTitle: document.title,
        hasVideo: hasVideo,
      });
    }
    if (hasVideo && !pageInfoSent) {
      pageInfoSent = true;
      send({
        type: 'page-info',
        pageUrl: location.href,
        pageTitle: document.title,
        hasVideo: true,
      });
    }
  }

  collect();

  const observer = new MutationObserver(() => {
    if (timer) return;
    timer = setTimeout(() => {
      timer = null;
      collect();
    }, 1500);
  });
  try {
    observer.observe(document.documentElement, { childList: true, subtree: true });
  } catch {
    // Belge henüz hazır değilse sessizce geç.
  }

  setInterval(() => {
    if (location.href !== lastHref) {
      seen.clear();
      pageInfoSent = false;
      lastPage = '';
      lastHref = location.href;
    }
    collect();
  }, 10000);

  // ------------------------------------------------------------------ video üstü indir düğmesi
  const MENU_ID = 'va-dl-menu';
  function ensureStyles() {
    if (document.getElementById('va-styles')) return;
    const style = document.createElement('style');
    style.id = 'va-styles';
    style.textContent = `
      .va-dl-btn { position:absolute; top:8px; right:8px; z-index:2147483647; background:rgba(0,0,0,.72); color:#fff; border:1px solid rgba(255,255,255,.15); border-radius:6px; padding:4px 8px; font-size:12px; cursor:pointer; opacity:0; transition:opacity .18s; }
      .va-dl-wrap { position:relative; display:inline-block; }
      .va-dl-wrap:hover .va-dl-btn, .va-dl-btn:hover { opacity:1; }
      .va-dl-menu { position:fixed; z-index:2147483647; background:#151a24; color:#edf1f8; border:1px solid #242c3b; border-radius:8px; padding:6px; min-width:220px; max-width:320px; box-shadow:0 6px 18px rgba(0,0,0,.45); font-family:sans-serif; font-size:12px; }
      .va-dl-menu button { display:block; width:100%; text-align:left; background:transparent; color:#edf1f8; border:none; padding:6px 8px; cursor:pointer; border-radius:4px; }
      .va-dl-menu button:hover { background:#1f2737; }
      .va-dl-menu .va-empty { padding:6px 8px; color:#77829a; }
      .va-dl-menu select { flex:1 1 auto; min-width:0; background:#20293a; color:#edf1f8; border:1px solid #2c3648; border-radius:4px; padding:5px 6px; font:inherit; font-size:11px; }
      .va-dl-menu button.va-primary { display:inline-block; width:auto; text-align:center; background:linear-gradient(135deg,#4f8cff,#8b5cf6); color:#fff; font-weight:700; padding:6px 10px; border-radius:5px; }
      .va-dl-menu button.va-primary:hover { background:linear-gradient(135deg,#5e97ff,#9a70f8); }
      .va-dl-menu button.va-mini { display:inline-block; width:auto; background:#20293a; border:1px solid #2c3648; padding:3px 8px; font-size:10px; }
      .va-dl-menu button.va-mini:hover { background:#2a3550; }
      .va-dl-toast { position:fixed; right:14px; bottom:14px; z-index:2147483647; max-width:340px; background:#151a24; color:#edf1f8; border:1px solid #2c3648; border-radius:8px; padding:9px 12px; font:12px/1.45 system-ui,sans-serif; box-shadow:0 6px 18px rgba(0,0,0,.45); opacity:0; transform:translateY(8px); transition:opacity .18s, transform .18s; pointer-events:none; }
      .va-dl-toast.show { opacity:1; transform:translateY(0); }
      .va-dl-toast.error { background:#351c22; border-color:#65303a; color:#ffc2c9; }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  let toastTimer = null;
  function showToast(message, error = false) {
    ensureStyles();
    let node = document.getElementById('va-dl-toast');
    if (!node) {
      node = document.createElement('div');
      node.id = 'va-dl-toast';
      document.body.appendChild(node);
    }
    node.className = `va-dl-toast show${error ? ' error' : ''}`;
    node.textContent = message;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      node.className = 'va-dl-toast';
    }, 5000);
  }

  function requestDownload(url, quality, kind) {
    request({ type: 'download-url', url, quality, kind: kind || 'direct' }).then((resp) => {
      if (resp && resp.ok) {
        const duplicate = !!(resp.result && resp.result.duplicate);
        showToast(duplicate
          ? 'Abrek Download: Bu video zaten kuyrukta.'
          : 'Abrek Download: İndirme kuyruğuna eklendi.');
        return;
      }
      if (resp && resp.needsPairing) {
        showToast('Abrek Download eşleştirmesi gerekli: araç çubuğundaki eklenti simgesine tıklayıp Ayarlar → Erişim anahtarı’nı Güvenlik alanına yapıştırın.', true);
        return;
      }
      const detail = resp && resp.error ? ` (${resp.error})` : '';
      showToast(`Abrek Download’a gönderilemedi${detail}.`, true);
    }).catch(() => {
      showToast('Abrek Download’a ulaşılamadı. Uygulama açık mı?', true);
    });
  }

  function removeMenu() {
    const m = document.getElementById(MENU_ID);
    if (m) m.remove();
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
    if (!/^https?:/i.test(String(url || ''))) return true;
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

  function fileNameFromUrl(url) {
    try {
      return decodeURIComponent(new URL(url).pathname.split('/').filter(Boolean).pop() || '');
    } catch {
      return '';
    }
  }

  function itemLabel(item) {
    if (!item) return 'MEDYA';
    if (isMasterPlaylist(item.url)) return 'ANA VİDEO';
    if (item.kind === 'page') return 'SAYFA';
    return item.label || 'MEDYA';
  }

  function showMenu(anchor) {
    removeMenu();
    const menu = document.createElement('div');
    menu.className = 'va-dl-menu';
    menu.id = MENU_ID;
    const rect = anchor.getBoundingClientRect();
    menu.style.left = Math.max(8, rect.right - 228) + 'px';
    menu.style.top = (rect.bottom + 6) + 'px';

    const loading = document.createElement('div');
    loading.className = 'va-empty';
    loading.textContent = 'Yükleniyor…';
    menu.appendChild(loading);
    document.body.appendChild(menu);

    const render = (resp) => {
      menu.innerHTML = '';
      let items = rankedItems(resp && resp.items);
      if (!items.length) {
        if (location.href.includes('youtube.com') || location.href.includes('youtu.be')) {
          const cleanTitle = document.title.replace(/\s*-\s*YouTube\s*$/i, '').trim();
          items = [{
            url: location.href,
            label: 'YOUTUBE',
            kind: 'page',
            title: cleanTitle || 'YouTube Video',
          }];
        }
      }
      // Henüz yakalama yoksa video kaynaklarını yeniden topla ve tekrar dene.
      if (!items.length) {
        const srcs = [];
        const seenSrc = new Set();
        for (const element of document.querySelectorAll('video, audio, source')) {
          for (const value of [element.currentSrc, element.src, element.getAttribute('src')]) {
            if (value && /^https?:/i.test(value) && !seenSrc.has(value)) {
              seenSrc.add(value);
              srcs.push(value);
            }
          }
        }
        if (srcs.length) {
          const loading = document.createElement('div');
          loading.className = 'va-empty';
          loading.textContent = 'Yükleniyor…';
          menu.appendChild(loading);
          request({ type: 'dom-media', urls: srcs }).catch(() => {});
          request({ type: 'page-info', pageUrl: location.href, pageTitle: document.title, hasVideo: true }).catch(() => {});

          let retries = 0;
          const retry = () => {
            retries += 1;
            request({ type: 'get-media' }).then((resp) => {
              const items = (resp && Array.isArray(resp.items)) ? resp.items : [];
              if (items.length || retries >= 4) {
                render(resp);
              } else {
                setTimeout(retry, 1500);
              }
            }).catch(() => {
              if (retries >= 4) render(null);
              else setTimeout(retry, 1500);
            });
          };
          setTimeout(retry, 1500);
          return;
        }
      }
      if (!items.length) {
        const empty = document.createElement('div');
        empty.className = 'va-empty';
        empty.textContent = 'Yakalanan medya yok — videoyu oynatıp tekrar deneyin';
        menu.appendChild(empty);
        return;
      }

      const first = items[0];
      const heading = document.createElement('div');
      heading.style.cssText = 'padding:2px 4px 6px;font-weight:700;font-size:11px;color:#c7d2fe;';
      heading.textContent = 'Video indir';
      menu.appendChild(heading);

      const controls = document.createElement('div');
      controls.style.cssText = 'display:flex;gap:6px;align-items:center;padding:0 4px 7px;';

      const select = document.createElement('select');
      const qualityOptions = [
        ['best', 'En iyi (video + ses)'],
        ['2160', '2160p'],
        ['1440', '1440p'],
        ['1080', '1080p'],
        ['720', '720p'],
        ['480', '480p'],
        ['audio', 'Sadece ses (MP3)'],
      ];
      for (const [value, label] of qualityOptions) {
        const option = document.createElement('option');
        option.value = value;
        option.textContent = label;
        select.appendChild(option);
      }
      select.value = 'best';

      const primaryButton = document.createElement('button');
      primaryButton.type = 'button';
      primaryButton.className = 'va-primary';
      primaryButton.textContent = 'Videoyu indir';
      primaryButton.addEventListener('click', () => {
        const quality = select.value;
        removeMenu();
        requestDownload(first.url, quality, first.kind || 'direct');
      });
      controls.append(select, primaryButton);
      menu.appendChild(controls);

      const primaryInfo = document.createElement('div');
      primaryInfo.className = 'va-empty';
      primaryInfo.style.padding = '0 4px 4px';
      primaryInfo.style.overflow = 'hidden';
      primaryInfo.style.textOverflow = 'ellipsis';
      primaryInfo.style.whiteSpace = 'nowrap';
      primaryInfo.textContent = `${itemLabel(first)} · ${(first.title || fileNameFromUrl(first.url) || 'Video').slice(0, 42)}`;
      menu.appendChild(primaryInfo);

      if (items.length > 1) {
        const more = document.createElement('div');
        more.style.cssText = 'border-top:1px solid #242c3b;padding-top:5px;margin-top:2px;';
        const moreLabel = document.createElement('div');
        moreLabel.className = 'va-empty';
        moreLabel.style.padding = '0 4px 3px';
        moreLabel.textContent = 'Diğer bağlantılar';
        more.appendChild(moreLabel);
        for (const item of items.slice(1)) {
          const row = document.createElement('div');
          row.style.cssText = 'display:flex;align-items:center;gap:6px;padding:2px 4px;';
          const name = document.createElement('div');
          name.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px;color:#aab4c8;';
          name.textContent = `${itemLabel(item)} · ${(item.title || fileNameFromUrl(item.url) || 'Video').slice(0, 36)}`;
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'va-mini';
          button.textContent = 'İndir';
          button.addEventListener('click', () => {
            const quality = select.value;
            removeMenu();
            requestDownload(item.url, quality, item.kind || 'direct');
          });
          row.append(name, button);
          more.appendChild(row);
        }
        menu.appendChild(more);
      }
    };
    request({ type: 'get-media' }).then(render).catch(() => render(null));
  }

  function wrapVideo(video) {
    // Geçici eklenti yeniden yüklendiğinde DOM'daki eski işaretleyici kalabilir;
    // buton kayıpsa yeniden sar.
    if (video.dataset.vaWrapped === '1') {
      const parent = video.closest('#movie_player') || video.parentElement;
      if (parent && parent.querySelector('.va-dl-btn')) return;
    }
    video.dataset.vaWrapped = '1';
    let parent = video.closest('#movie_player') || video.parentElement;
    if (!parent) return;
    try {
      const pos = getComputedStyle(parent).position;
      if (pos === 'static') parent.style.position = 'relative';
    } catch {
      parent.style.position = 'relative';
    }

    const btn = document.createElement('button');
    btn.className = 'va-dl-btn';
    btn.textContent = '⬇';
    btn.title = 'Abrek Download ile indir';
    btn.style.zIndex = '2147483647';
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      showMenu(btn);
    });
    parent.appendChild(btn);

    const show = () => { btn.style.opacity = '1'; };
    const hide = () => { btn.style.opacity = '0'; };
    video.addEventListener('mouseenter', show);
    video.addEventListener('mouseleave', hide);
    parent.addEventListener('mouseenter', show);
    parent.addEventListener('mouseleave', hide);
    btn.addEventListener('mouseenter', show);
    btn.addEventListener('mouseleave', hide);
  }

  function scanVideos() {
    ensureStyles();
    for (const v of document.querySelectorAll('video')) wrapVideo(v);
  }

  scanVideos();
  const vObserver = new MutationObserver(() => scanVideos());
  try {
    vObserver.observe(document.documentElement, { childList: true, subtree: true });
  } catch {
    // sessizce geç
  }
  setInterval(scanVideos, 4000);

  // YouTube ve SPA sayfa geçişleri dinleyicisi
  window.addEventListener('yt-navigate-finish', () => {
    seen.clear();
    pageInfoSent = false;
    lastPage = '';
    setTimeout(() => {
      collect();
      scanVideos();
    }, 700);
  });
  window.addEventListener('popstate', () => {
    seen.clear();
    pageInfoSent = false;
    lastPage = '';
    setTimeout(() => {
      collect();
      scanVideos();
    }, 700);
  });

  document.addEventListener('click', (e) => {
    const m = document.getElementById(MENU_ID);
    if (m && (!e.target || !m.contains(e.target))) removeMenu();
  }, true);
})();
