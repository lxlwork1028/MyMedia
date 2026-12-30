(function () {
  'use strict';

  const st = {
    view: 'all',
    filterActor: '',
    filterMaker: '',
    filterSeries: '',
    filterGenre: '',
    q: '',
    sort: 'added_desc',
    isLocal: false,
    authEnabled: false,
    role: 'admin',
    username: '',
    expiresAt: '',
    facets: null,
    mediaDirs: [],
    actorsList: [],
    currentActorObj: null,
    mergeMode: false,
    selectedActorIds: new Set(),
    currentMovie: null,
    playingMovieId: null,
    playingUrl: '',
    playingSubUrl: '',
    playingQuality: 'direct',
    hlsInstance: null,
    hlsSessionId: '',
    hlsOffsetSec: 0,
    transcodeStatus: null,
    isRotated: false,
    progressTimer: null,
    searchTimer: null,
    wasBusy: false,
  };

  function isMobile() {
    return window.matchMedia('(max-width: 860px)').matches;
  }

  function closeMobileMenu() {
    $('sidebar').classList.remove('open');
    $('sidebarBackdrop').classList.remove('open');
  }

  function toggleMenu() {
    if (isMobile()) {
      const opening = !$('sidebar').classList.contains('open');
      $('sidebar').classList.toggle('open', opening);
      $('sidebarBackdrop').classList.toggle('open', opening);
    } else {
      $('appRoot').classList.toggle('sidebar-collapsed');
    }
  }

  const $ = id => document.getElementById(id);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function fmtBytes(n) {
    if (!n || n <= 0) return '-';
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = Number(n), i = 0;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i === 0 ? v : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + u[i];
  }

  function fmtSec(sec) {
    sec = Math.floor(sec || 0);
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
  }

  function toast(msg, kind) {
    const el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.textContent = msg;
    $('toastContainer').appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  async function api(url, opts) {
    const cfg = Object.assign({ headers: {} }, opts || {});
    if (cfg.body && typeof cfg.body !== 'string') {
      cfg.headers['Content-Type'] = 'application/json';
      cfg.body = JSON.stringify(cfg.body);
    }
    const res = await fetch(url, cfg);
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (res.status === 403 && data.code === 'not_initialized') {
      location.href = '/setup';
      throw new Error('not_initialized');
    }
    if (res.status === 401 && data.code === 'unauthorized') {
      location.href = '/login';
      throw new Error('unauthorized');
    }
    if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
    return data;
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制到剪贴板', 'ok')).catch(() => fallbackCopy(text));
    } else {
      fallbackCopy(text);
    }
  }
  function fallbackCopy(text) {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('已复制到剪贴板', 'ok'); } catch (_) { toast('复制失败，请手动复制', 'err'); }
    ta.remove();
  }

  // ---------- Status & Facets ----------
  async function loadStatus() {
    try {
      const d = await api('/api/status');
      st.isLocal = !!d.is_local;
      st.role = d.role || 'admin';
      st.username = d.username || '';
      st.expiresAt = d.expires_at || '';
      applyRoleUi();
      $('sideVersion').textContent = 'MyMedia v' + (d.version || '1.0');
      const s = d.stats || {};
      $('cntAll').textContent = s.total || 0;
      $('cntFavorites').textContent = s.favorites || 0;
      $('cntActors').textContent = s.actors || 0;
      $('cntSub').textContent = s.sub || 0;
      $('cntUnscraped').textContent = s.unscraped || 0;

      const sc = d.scraper || {};
      $('dotScraper').className = 'dot ' + (sc.online ? 'ok' : 'err');
      $('txtScraper').textContent = sc.mode === 'local_only' ? '本地模式' : (sc.online ? '刮削就绪' : '刮削离线');

      const dlna = d.dlna || {};
      $('dotDlna').className = 'dot ' + (dlna.active ? 'ok' : (dlna.enabled ? 'warn' : ''));
      $('txtDlna').textContent = dlna.active ? 'DLNA 运行中' : (dlna.enabled ? 'DLNA 冲突' : 'DLNA 关闭');

      const sr = d.scanner || {};
      if (st.role === 'temp') {
        const expText = st.expiresAt ? `到期：${st.expiresAt}` : '永久有效';
        $('sideProgress').textContent = `临时账号 ${st.username} · ${expText}`;
      } else if (sr.scanning) $('sideProgress').textContent = '正在扫描目录...';
      else if (sr.scraping) $('sideProgress').textContent = `正在刮削：${sr.current_item}（队列 ${sr.queue_size}）`;
      else if (sr.queue_size > 0) $('sideProgress').textContent = `刮削队列剩余 ${sr.queue_size} 部`;
      else $('sideProgress').textContent = sr.last_scan_summary || `已索引 ${s.total || 0} 部 · ${fmtBytes(s.total_bytes)}`;

      const isBusy = !!(sr.scanning || sr.scraping || sr.queue_size > 0);
      if (st.wasBusy && !isBusy && !$('playerOverlay').classList.contains('open')) {
        loadFacets();
        render();
      }
      st.wasBusy = isBusy;

      if ($('settingsModal').classList.contains('open')) {
        $('scanLogsBox').textContent = (sr.logs || []).join('\n') || '暂无日志';
        if (d.transcode) {
          st.transcodeStatus = d.transcode;
          updateTranscodeStatusUi(d.transcode);
        }
      } else if (d.transcode) {
        st.transcodeStatus = d.transcode;
      }
    } catch (_) {}
  }

  async function loadFacets() {
    try {
      const f = await api('/api/facets');
      st.facets = f;
      $('cntMakers').textContent = (f.makers || []).length;
      $('cntSeries').textContent = (f.series || []).length;
      $('cntGenres').textContent = (f.genres || []).length;
    } catch (_) {}
  }

  // ---------- Views ----------
  function setActiveNav(view) {
    st.view = view;
    document.querySelectorAll('#navMenu .nav-btn').forEach(b => {
      b.classList.toggle('active', b.getAttribute('data-view') === view);
    });
  }

  function clearSubFilters() {
    st.filterActor = '';
    st.filterMaker = '';
    st.filterSeries = '';
    st.filterGenre = '';
    $('actorBannerMount').innerHTML = '';
  }

  async function render() {
    $('viewExtraActions').innerHTML = '';
    const isFacetGrid = ['makers', 'series', 'genres'].includes(st.view) && !st.filterMaker && !st.filterSeries && !st.filterGenre && !st.q;
    if (st.view === 'actors' && !st.filterActor) {
      await renderActors();
    } else if (isFacetGrid) {
      await renderFacets(st.view);
    } else {
      await renderMovies();
    }
  }

  async function renderActors() {
    $('actorBannerMount').innerHTML = '';
    $('viewTitle').textContent = '按演员分类';
    const data = await api('/api/actors?q=' + encodeURIComponent(st.q) + '&sort=' + (st.sort === 'title_asc' ? 'name_asc' : 'count_desc'));
    const actors = data.actors || [];
    st.actorsList = actors;
    // Remove stale selected IDs
    const validIds = new Set(actors.map(a => a.id));
    st.selectedActorIds.forEach(id => { if (!validIds.has(id)) st.selectedActorIds.delete(id); });

    $('viewSub').textContent = `共 ${actors.length} 位演员（${st.mergeMode ? '请勾选要合并的同一个人' : '点击查看TA的全部作品'}）`;
    if (actors.length >= 1 && st.role !== 'temp') {
      $('viewExtraActions').innerHTML = st.mergeMode
        ? `<button class="btn btn-secondary btn-sm" id="btnCancelMerge">退出合并模式</button>`
        : `<button class="btn btn-secondary btn-sm" id="btnToggleMerge">合并重复演员</button>`;
    }
    if (!actors.length) {
      $('contentMount').innerHTML = '<div class="empty-state"><strong>暂无演员分类</strong><p>刮削影片后会自动提取演员并在此生成头像卡片</p></div>';
      return;
    }

    const barHtml = st.mergeMode ? `
      <div class="merge-bar">
        <span>已选择 <strong>${st.selectedActorIds.size}</strong> 位演员（勾选 2 位及以上可合并为同一人）</span>
        <div class="merge-bar-actions">
          <button class="btn btn-primary btn-sm" id="btnOpenMergeModal" ${st.selectedActorIds.size < 2 ? 'disabled' : ''}>合并选中 (${st.selectedActorIds.size})</button>
          <button class="btn btn-secondary btn-sm" id="btnCancelMergeBar">取消</button>
        </div>
      </div>
    ` : '';

    const html = actors.map(a => {
      const av = a.has_avatar
        ? `<img src="/api/image/actor/${a.id}" loading="lazy" alt="${esc(a.name)}">`
        : esc(a.name.slice(0, 1));
      const sel = st.mergeMode && st.selectedActorIds.has(a.id);
      const aliases = a.aliases || [];
      const aliasTitle = aliases.length ? ` title="已合并别名：${esc(aliases.join('、'))}"` : '';
      const aliasHint = aliases.length ? `<div class="actor-alias-hint">别名：${esc(aliases.join(' / '))}</div>` : '';
      const checkHtml = st.mergeMode ? `<div class="actor-check">${sel ? '✓' : ''}</div>` : '';
      return `
        <div class="actor-card${st.mergeMode ? ' selectable' : ''}${sel ? ' selected' : ''}" data-actor="${esc(a.name)}" data-aid="${a.id}"${aliasTitle}>
          ${checkHtml}
          <div class="actor-avatar">${av}</div>
          <div class="actor-name">${esc(a.name)}</div>
          <div class="actor-count">${a.movie_count} 部作品</div>
          ${aliasHint}
        </div>
      `;
    }).join('');
    $('contentMount').innerHTML = `${barHtml}<div class="actor-grid">${html}</div>`;
  }

  async function renderFacets(kind) {
    $('actorBannerMount').innerHTML = '';
    if (!st.facets) await loadFacets();
    const titles = { makers: '按片商浏览', series: '按系列浏览', genres: '按标签浏览' };
    $('viewTitle').textContent = titles[kind];
    const items = (st.facets && st.facets[kind]) || [];
    $('viewSub').textContent = `共 ${items.length} 项`;
    if (!items.length) {
      $('contentMount').innerHTML = '<div class="empty-state"><strong>暂无分类数据</strong><p>刮削影片后会自动生成片商、系列和标签分类</p></div>';
      return;
    }
    const html = items.map(it => `<button class="facet-chip" data-fkind="${kind}" data-fval="${esc(it.name)}">${esc(it.name)}<span>${it.count}</span></button>`).join('');
    $('contentMount').innerHTML = `<div class="facet-grid">${html}</div>`;
  }

  async function renderMovies() {
    const params = new URLSearchParams({ sort: st.sort, limit: '240' });
    if (st.q) params.set('q', st.q);
    if (st.filterActor) params.set('actor', st.filterActor);
    if (st.filterMaker) params.set('maker', st.filterMaker);
    if (st.filterSeries) params.set('series', st.filterSeries);
    if (st.filterGenre) params.set('genre', st.filterGenre);
    if (st.view === 'sub') params.set('filter', 'sub');
    if (st.view === 'favorites') params.set('filter', 'favorite');
    if (st.view === 'unscraped') params.set('filter', 'unscraped');

    const data = await api('/api/movies?' + params.toString());
    const items = data.items || [];

    if (st.filterActor) {
      const aData = await api('/api/actors?q=' + encodeURIComponent(st.filterActor));
      const actorObj = (aData.actors || []).find(a => a.name === st.filterActor);
      st.currentActorObj = actorObj || null;
      const avHtml = actorObj && actorObj.has_avatar
        ? `<img class="actor-banner-avatar" src="/api/image/actor/${actorObj.id}" alt="${esc(st.filterActor)}">`
        : `<div class="actor-banner-avatar">${esc(st.filterActor.slice(0, 1))}</div>`;
      const aliases = (actorObj && actorObj.aliases) || [];
      const aliasLine = aliases.length
        ? `<div style="font-size:12px; color:#a5b4fc; margin-top:2px;">已合并别名：${esc(aliases.join(' / '))}</div>`
        : '';
      $('actorBannerMount').innerHTML = `
        <div class="actor-banner">
          ${avHtml}
          <div style="flex:1; min-width:160px;">
            <div style="font-size:20px; font-weight:700;">${esc(st.filterActor)}</div>
            <div style="font-size:13px; color:#cbd5e1;">共收录 ${data.total} 部作品</div>
            ${aliasLine}
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            ${actorObj && st.role !== 'temp' ? '<button class="btn btn-secondary btn-sm" id="btnRenameActor">重命名 / 别名</button>' : ''}
            <button class="btn btn-secondary btn-sm" id="btnBackActors">返回全部演员</button>
          </div>
        </div>
      `;
      $('viewTitle').textContent = `${st.filterActor} 的作品`;
    } else {
      st.currentActorObj = null;
      $('actorBannerMount').innerHTML = '';
      if (st.filterMaker) $('viewTitle').textContent = `片商：${st.filterMaker}`;
      else if (st.filterSeries) $('viewTitle').textContent = `系列：${st.filterSeries}`;
      else if (st.filterGenre) $('viewTitle').textContent = `标签：${st.filterGenre}`;
      else if (st.view === 'favorites') $('viewTitle').textContent = '收藏影片';
      else if (st.view === 'sub') $('viewTitle').textContent = '中文字幕';
      else if (st.view === 'unscraped') $('viewTitle').textContent = '未刮削影片';
      else $('viewTitle').textContent = '全部影片';
    }
    if (st.filterMaker || st.filterSeries || st.filterGenre) {
      $('viewExtraActions').innerHTML = '<button class="btn btn-secondary btn-sm" id="btnClearFacet">返回分类列表</button>';
    }
    $('viewSub').textContent = st.q ? `搜索「${st.q}」共 ${data.total} 部结果` : `共 ${data.total} 部影片`;

    if (!items.length) {
      $('contentMount').innerHTML = st.view === 'favorites'
        ? '<div class="empty-state"><strong>还没有收藏影片</strong><p>点击任意影片进入详情页，点击「收藏」按钮即可加入这里</p></div>'
        : '<div class="empty-state"><strong>没有找到影片</strong><p>可以在右上角「媒体库与设置」添加媒体目录并点击「扫描目录」</p></div>';
      return;
    }

    const html = items.map(m => {
      const poster = m.has_poster
        ? `<img src="/api/image/poster/${m.id}?v=${Math.floor(m.last_scrape_at || 0)}" loading="lazy" alt="${esc(m.code || m.title)}">`
        : `<div class="poster-placeholder"><strong>${esc(m.code || '无封面')}</strong><span>${esc(m.file_name)}</span></div>`;
      const leftBadges = [];
      if (m.has_sub || m.has_subtitle) leftBadges.push('<span class="badge badge-sub">中字</span>');
      if (m.quality) leftBadges.push(`<span class="badge badge-hd">${esc(m.quality)}</span>`);
      const rightBadges = [];
      if (m.is_favorite) rightBadges.push('<span class="badge badge-fav">♥</span>');
      if (!m.scraped) rightBadges.push('<span class="badge badge-warn">未刮削</span>');
      const rightBadge = rightBadges.join('');
      const pct = m.duration_sec > 0 ? Math.min(100, (m.last_position / m.duration_sec) * 100) : 0;
      const bar = pct > 2 ? `<div class="watch-bar"><div style="width:${pct.toFixed(1)}%"></div></div>` : '';
      const actorsTxt = (m.actors || []).map(a => a.name).join(' / ');
      const metaLine = actorsTxt || m.release_date || fmtBytes(m.file_size);

      return `
        <div class="movie-card" data-mid="${m.id}">
          <div class="poster-box">
            ${poster}
            <div class="card-badges">
              <div class="badge-group">${leftBadges.join('')}</div>
              <div>${rightBadge}</div>
            </div>
            <div class="poster-hover">
              <div class="play-circle">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
              </div>
            </div>
            ${bar}
          </div>
          <div class="card-info">
            <div class="card-code">${esc(m.code || '未识别番号')}</div>
            <div class="card-title">${esc(m.title || m.file_name)}</div>
            <div class="card-meta">${esc(metaLine)}</div>
          </div>
        </div>
      `;
    }).join('');
    $('contentMount').innerHTML = `<div class="movie-grid">${html}</div>`;
  }

  // ---------- Movie Detail ----------
  async function openDetail(mid) {
    try {
      const data = await api(`/api/movies/${mid}`);
      const m = data.movie;
      st.currentMovie = m;
      const bgStyle = m.has_fanart
        ? `background-image:url('/api/image/fanart/${m.id}?v=${Math.floor(m.last_scrape_at || 0)}')`
        : (m.has_poster ? `background-image:url('/api/image/poster/${m.id}?v=${Math.floor(m.last_scrape_at || 0)}')` : '');
      const posterHtml = m.has_poster
        ? `<img src="/api/image/poster/${m.id}?v=${Math.floor(m.last_scrape_at || 0)}" alt="">`
        : `<div class="poster-placeholder"><strong>${esc(m.code || '无封面')}</strong></div>`;

      const metaItems = [];
      if (m.release_date) metaItems.push(`<span>发行：${esc(m.release_date)}</span>`);
      if (m.runtime > 0) metaItems.push(`<span>时长：${m.runtime} 分钟</span>`);
      if (m.score > 0) metaItems.push(`<span>评分：★ ${m.score.toFixed(1)}</span>`);
      metaItems.push(`<span>大小：${fmtBytes(m.file_size)}</span>`);
      if (m.maker) metaItems.push(`<span>片商：<a href="#" data-jump-maker="${esc(m.maker)}">${esc(m.maker)}</a></span>`);
      if (m.series) metaItems.push(`<span>系列：<a href="#" data-jump-series="${esc(m.series)}">${esc(m.series)}</a></span>`);
      if (m.director) metaItems.push(`<span>导演：${esc(m.director)}</span>`);
      if (m.provider) metaItems.push(`<span>来源：${esc(m.provider)}</span>`);

      const actorsHtml = (m.actors || []).length
        ? m.actors.map(a => {
            const pic = a.has_avatar
              ? `<img class="actor-mini-pic" src="/api/image/actor/${a.id}" alt="">`
              : `<span class="actor-mini-pic">${esc(a.name.slice(0, 1))}</span>`;
            return `<button class="actor-mini" data-jump-actor="${esc(a.name)}">${pic}<span>${esc(a.name)}</span></button>`;
          }).join('')
        : '<span style="color:var(--text-soft); font-size:13px;">暂无演员信息</span>';

      const genresHtml = (m.genres || []).map(g => `<button class="tag-chip" data-jump-genre="${esc(g)}">${esc(g)}</button>`).join('');

      const previewsHtml = (m.preview_images || []).length
        ? `<div class="detail-section"><h4>剧照预览</h4><div class="preview-grid">${m.preview_images.slice(0, 10).map(u => `<img src="${esc(u)}" loading="lazy" data-open-url="${esc(u)}">`).join('')}</div></div>`
        : '';

      const errHtml = m.scrape_error
        ? `<div style="margin-bottom:12px; padding:8px 12px; border-radius:8px; background:rgba(244,63,94,0.14); border:1px solid rgba(244,63,94,0.35); color:#fecdd3; font-size:12.5px;">最近刮削提示：${esc(m.scrape_error)}</div>`
        : '';

      $('detailCard').innerHTML = `
        <button class="modal-close" id="btnCloseDetail" style="position:absolute; top:14px; right:14px; z-index:5;">&times;</button>
        <div class="detail-hero">
          <div class="detail-hero-bg" style="${bgStyle}"></div>
          <div class="detail-hero-inner">
            <div class="detail-poster">${posterHtml}</div>
            <div class="detail-main">
              <div class="detail-code">${esc(m.code || '未识别番号')}</div>
              <h2 class="detail-title">${esc(m.title || m.file_name)}</h2>
              ${m.original_title && m.original_title !== m.title ? `<div class="detail-orig-title">原名：${esc(m.original_title)}</div>` : ''}
              <div class="detail-meta-row">${metaItems.join('')}</div>
              <div class="detail-actions">
                <button class="btn btn-primary" id="btnPlayNow">${m.last_position > 10 ? `继续播放 (${fmtSec(m.last_position)})` : '立即播放'}</button>
                ${st.role !== 'temp' ? `
                <button class="btn btn-secondary btn-sm btn-fav${m.is_favorite ? ' active' : ''}" id="btnToggleFav">${m.is_favorite ? '♥ 已收藏' : '♡ 收藏'}</button>
                <button class="btn btn-secondary btn-sm" id="btnRescrape">重新刮削</button>
                <button class="btn btn-secondary btn-sm" id="btnTranslateOne">翻译为中文</button>
                <button class="btn btn-secondary btn-sm" id="btnScrapeSub">${m.has_subtitle ? '重刮字幕' : '刮削中文字幕'}</button>
                <button class="btn btn-secondary btn-sm" id="btnPickCand">手动换源</button>
                <button class="btn btn-secondary btn-sm" id="btnEditMeta">编辑信息</button>
                <button class="btn btn-secondary btn-sm" id="btnImportInfo">导入NFO/JSON</button>
                <button class="btn btn-secondary btn-sm" id="btnUploadSub">导入字幕</button>
                <button class="btn btn-secondary btn-sm" id="btnUploadPoster">更换封面</button>
                ` : ''}
                <button class="btn btn-secondary btn-sm" id="btnCopyStream">复制直链</button>
                ${m.is_faststart === false && st.role !== 'temp' ? '<button class="btn btn-secondary btn-sm" id="btnFaststartOne">优化秒开</button>' : ''}
                ${m.has_subtitle ? '<button class="btn btn-secondary btn-sm" id="btnCopySubUrl">复制字幕链接</button>' : ''}
                ${m.has_subtitle ? `<a class="btn btn-secondary btn-sm" href="${esc(m.playlist_url)}" style="text-decoration:none;">带字幕 M3U</a>` : ''}
                ${m.has_subtitle ? `<a class="btn btn-ghost btn-sm" href="${esc(m.subtitle_srt_url)}?download=1" style="text-decoration:none;">下载字幕</a>` : ''}
                ${st.isLocal && st.role !== 'temp' ? '<button class="btn btn-ghost btn-sm" id="btnOpenMovieDir">打开目录</button>' : ''}
              </div>
              ${m.has_subtitle ? `<div style="margin-bottom:6px; font-size:12px; color:#6ee7b7;">已挂载中文字幕${m.subtitle_source ? `（来源：${esc(m.subtitle_source)}）` : ''}</div>` : ''}
              ${m.is_faststart === true ? '<div style="margin-bottom:10px; font-size:12px; color:#93c5fd;">MP4 索引已优化（moov 在文件头，支持秒开）</div>' : (m.is_faststart === false ? '<div style="margin-bottom:10px; font-size:12px; color:#fcd34d;">MP4 moov 索引在文件末尾，点击「优化秒开」可无损移至文件头</div>' : '')}
              ${errHtml}
              <p class="detail-plot">${esc(m.summary || '暂无简介')}</p>
            </div>
          </div>
        </div>
        <div class="modal-body">
          <div class="detail-section"><h4>演员</h4><div class="actor-mini-list">${actorsHtml}</div></div>
          ${genresHtml ? `<div class="detail-section"><h4>标签</h4><div class="tag-list">${genresHtml}</div></div>` : ''}
          ${previewsHtml}
          <div class="detail-section" style="margin-bottom:0;">
            <h4>文件与 /info 位置</h4>
            <div class="info-file-box">视频：${esc(m.file_path)}\n刮削目录：${esc(m.info_dir)}</div>
          </div>
        </div>
      `;
      $('detailModal').classList.add('open');

      $('btnCloseDetail').onclick = () => $('detailModal').classList.remove('open');
      $('btnPlayNow').onclick = () => startPlayer(m);
      if ($('btnToggleFav')) {
        $('btnToggleFav').onclick = async () => {
          const b = $('btnToggleFav');
          b.disabled = true;
          try {
            const r = await api(`/api/movies/${m.id}/favorite`, { method: 'POST', body: {} });
            m.is_favorite = !!r.is_favorite;
            b.classList.toggle('active', m.is_favorite);
            b.textContent = m.is_favorite ? '♥ 已收藏' : '♡ 收藏';
            toast(m.is_favorite ? '已加入收藏' : '已取消收藏', 'ok');
            loadStatus();
            render();
          } catch (err) {
            toast(err.message, 'err');
          } finally {
            b.disabled = false;
          }
        };
      }
      $('btnCopyStream').onclick = () => copyText(m.stream_url || (location.origin + '/api/stream/' + m.id));
      if ($('btnFaststartOne')) {
        $('btnFaststartOne').onclick = async () => {
          const b = $('btnFaststartOne');
          b.disabled = true; b.textContent = '优化中...';
          try {
            const r = await api(`/api/movies/${m.id}/faststart`, { method: 'POST', body: {} });
            toast(r.message, 'ok');
            openDetail(m.id);
          } catch (err) {
            toast(err.message, 'err');
            b.disabled = false; b.textContent = '优化秒开';
          }
        };
      }
      if ($('btnCopySubUrl')) {
        $('btnCopySubUrl').onclick = () => copyText(m.subtitle_srt_url || (location.origin + '/api/subtitle/' + m.id + '.srt'));
      }
      if ($('btnRescrape')) {
        $('btnRescrape').onclick = async () => {
          const b = $('btnRescrape');
          b.disabled = true; b.textContent = '刮削中...';
          try {
            const r = await api(`/api/movies/${m.id}/scrape`, { method: 'POST', body: {} });
            toast(r.message, 'ok');
            loadStatus(); loadFacets(); render(); openDetail(m.id);
          } catch (err) {
            toast(err.message, 'err');
            b.disabled = false; b.textContent = '重新刮削';
          }
        };
      }
      if ($('btnTranslateOne')) {
        $('btnTranslateOne').onclick = async () => {
          const b = $('btnTranslateOne');
          b.disabled = true; b.textContent = '翻译中...';
          try {
            const r = await api(`/api/movies/${m.id}/translate`, { method: 'POST', body: { force: true } });
            toast(r.message, 'ok');
            loadStatus(); loadFacets(); render(); openDetail(m.id);
          } catch (err) {
            toast(err.message, 'err');
            b.disabled = false; b.textContent = '翻译为中文';
          }
        };
      }
      if ($('btnPickCand')) $('btnPickCand').onclick = () => openCandidates(m);
      if ($('btnEditMeta')) $('btnEditMeta').onclick = () => openEdit(m);
      if ($('btnImportInfo')) $('btnImportInfo').onclick = () => $('infoFileInput').click();
      if ($('btnUploadSub')) $('btnUploadSub').onclick = () => $('subFileInput').click();
      if ($('btnUploadPoster')) $('btnUploadPoster').onclick = () => $('posterFileInput').click();
      if ($('btnScrapeSub')) {
        $('btnScrapeSub').onclick = async () => {
          const b = $('btnScrapeSub');
          b.disabled = true; b.textContent = '搜寻字幕中...';
          try {
            const r = await api(`/api/movies/${m.id}/scrape-subtitle`, { method: 'POST', body: { force: true } });
            toast(r.message, 'ok');
            loadStatus(); render(); openDetail(m.id);
          } catch (err) {
            toast(err.message, 'err');
            b.disabled = false; b.textContent = m.has_subtitle ? '重刮字幕' : '刮削中文字幕';
          }
        };
      }
      if ($('btnOpenMovieDir')) {
        $('btnOpenMovieDir').onclick = () => api('/api/open-folder', { method: 'POST', body: { path: m.file_path } }).catch(e => toast(e.message, 'err'));
      }
    } catch (err) {
      if (err.message !== 'unauthorized') toast(err.message, 'err');
    }
  }

  $('posterFileInput').addEventListener('change', (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = '';
    if (!file || !st.currentMovie) return;
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        await api(`/api/movies/${st.currentMovie.id}/poster`, { method: 'POST', body: { data_url: reader.result } });
        toast('封面已保存到 /info 目录', 'ok');
        render(); openDetail(st.currentMovie.id);
      } catch (err) { toast(err.message, 'err'); }
    };
    reader.readAsDataURL(file);
  });

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => {
        const s = String(r.result || '');
        const idx = s.indexOf(',');
        resolve(idx >= 0 ? s.slice(idx + 1) : s);
      };
      r.onerror = () => reject(new Error('读取文件失败'));
      r.readAsDataURL(file);
    });
  }

  $('infoFileInput').addEventListener('change', async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = '';
    if (!file || !st.currentMovie) return;
    try {
      const b64 = await readFileBase64(file);
      const r = await api(`/api/movies/${st.currentMovie.id}/import-info`, {
        method: 'POST',
        body: { filename: file.name, data_base64: b64 },
      });
      toast(r.message, 'ok');
      loadFacets(); loadStatus(); render(); openDetail(st.currentMovie.id);
    } catch (err) { toast(err.message, 'err'); }
  });

  $('subFileInput').addEventListener('change', async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = '';
    if (!file || !st.currentMovie) return;
    try {
      const b64 = await readFileBase64(file);
      const r = await api(`/api/movies/${st.currentMovie.id}/subtitle`, {
        method: 'POST',
        body: { filename: file.name, data_base64: b64 },
      });
      toast(r.message, 'ok');
      loadStatus(); render(); openDetail(st.currentMovie.id);
    } catch (err) { toast(err.message, 'err'); }
  });

  // ---------- Video Player ----------
  function showPlayerHint(msg) {
    const el = $('playerHint');
    if (!msg) { el.style.display = 'none'; el.textContent = ''; return; }
    el.textContent = msg;
    el.style.display = 'block';
  }

  function destroyHls(stopServer) {
    if (st.hlsInstance) {
      try { st.hlsInstance.destroy(); } catch (_) {}
      st.hlsInstance = null;
    }
    if (stopServer && st.hlsSessionId) {
      const sid = st.hlsSessionId;
      st.hlsSessionId = '';
      if (navigator.sendBeacon) {
        try {
          navigator.sendBeacon('/api/transcode/stop', new Blob([JSON.stringify({ session_id: sid })], { type: 'application/json' }));
          return;
        } catch (_) {}
      }
      fetch('/api/transcode/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sid }),
        keepalive: true,
      }).catch(() => {});
    }
  }

  function newTranscodeSid() {
    return 'w' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  function attachSubtitleTrack(v, m) {
    v.querySelectorAll('track').forEach(t => t.remove());
    if (m && m.has_subtitle) {
      const tr = document.createElement('track');
      tr.kind = 'subtitles'; tr.label = '中文字幕'; tr.srclang = 'zh'; tr.default = true;
      tr.src = `/api/subtitle/${m.id}.vtt`;
      v.appendChild(tr);
    }
  }

  function enableFirstTrack(v) {
    if (v.textTracks && v.textTracks.length > 0) {
      for (let i = 0; i < v.textTracks.length; i++) {
        v.textTracks[i].mode = (i === 0) ? 'showing' : 'disabled';
      }
    }
  }

  function isLocalHostAccess() {
    const h = location.hostname;
    return h === 'localhost' || h === '127.0.0.1' || /^192\.168\./.test(h) || /^10\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h);
  }

  function loadPlayerSource(m, quality, resumeSec) {
    const v = $('videoEl');
    $('playerError').classList.remove('show');
    destroyHls(true);
    v.pause();
    v.removeAttribute('src');
    attachSubtitleTrack(v, m);

    const tcAvail = !!(st.transcodeStatus && st.transcodeStatus.ffmpeg_available);
    const chosen = (quality !== 'direct' && !tcAvail) ? 'direct' : quality;
    st.playingQuality = chosen;
    $('playerQuality').value = chosen;

    if (chosen === 'direct') {
      st.hlsOffsetSec = 0;
      showPlayerHint('');
      v.src = m.stream_url ? m.stream_url.replace(/^https?:\/\/[^/]+/, '') : `/api/stream/${m.id}`;
      v.load();
      v.onloadedmetadata = () => {
        enableFirstTrack(v);
        if (resumeSec > 10 && (!isFinite(v.duration) || resumeSec < v.duration - 15)) {
          v.currentTime = resumeSec;
          toast(`已从 ${fmtSec(resumeSec)} 继续播放`, 'ok');
        }
        v.play().catch(() => {});
      };
      v.onerror = () => $('playerError').classList.add('show');
      return;
    }

    const sid = newTranscodeSid();
    st.hlsSessionId = sid;
    const startAt = Math.max(0, Math.floor(resumeSec || 0));
    st.hlsOffsetSec = startAt;
    const hlsUrl = `/api/hls/${m.id}/playlist.m3u8?quality=${encodeURIComponent(chosen)}&start=${startAt}&sid=${encodeURIComponent(sid)}`;
    showPlayerHint(`正在启动 FFmpeg 转码（${chosen}${startAt > 0 ? ' · 从 ' + fmtSec(startAt) : ''}）...`);

    const onReady = () => {
      showPlayerHint('');
      enableFirstTrack(v);
      v.play().catch(() => {});
    };

    if (window.Hls && window.Hls.isSupported()) {
      const hls = new window.Hls({
        enableWorker: true,
        lowLatencyMode: false,
        backBufferLength: 60,
        manifestLoadingTimeOut: 25000,
        levelLoadingTimeOut: 25000,
      });
      st.hlsInstance = hls;
      hls.loadSource(hlsUrl);
      hls.attachMedia(v);
      hls.on(window.Hls.Events.MANIFEST_PARSED, onReady);
      hls.on(window.Hls.Events.ERROR, (_, data) => {
        if (data && data.fatal) {
          showPlayerHint('');
          $('playerError').classList.add('show');
          toast('转码流加载失败，可尝试切换其他画质或原画', 'err');
        }
      });
    } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
      v.src = hlsUrl;
      v.load();
      v.onloadedmetadata = onReady;
      v.onerror = () => { showPlayerHint(''); $('playerError').classList.add('show'); };
    } else {
      showPlayerHint('');
      toast('当前浏览器不支持 HLS 播放，已切换回原画', 'err');
      loadPlayerSource(m, 'direct', resumeSec);
    }
  }

  function startPlayer(m) {
    $('detailModal').classList.remove('open');
    st.playingMovieId = m.id;
    st.currentMovie = m;
    st.playingUrl = m.stream_url || (location.origin + '/api/stream/' + m.id);
    st.playingSubUrl = m.subtitle_srt_url || '';
    $('btnCopyPlaySub').style.display = st.playingSubUrl ? 'inline-flex' : 'none';
    $('playerTitle').textContent = (m.code ? `[${m.code}] ` : '') + (m.title || m.file_name);

    const savedPref = localStorage.getItem('mm_web_quality');
    const tc = st.transcodeStatus || {};
    const defaultQ = savedPref || (!isLocalHostAccess() && tc.ffmpeg_available ? (tc.default_wan_quality || '720p') : 'direct');
    const q = (tc.ffmpeg_available || defaultQ === 'direct') ? defaultQ : 'direct';

    $('playerOverlay').classList.add('open');
    api(`/api/movies/${m.id}/played`, { method: 'POST', body: {} }).catch(() => {});
    loadPlayerSource(m, q, m.last_position || 0);

    if (st.progressTimer) clearInterval(st.progressTimer);
    st.progressTimer = setInterval(saveProgress, 5000);
  }

  function saveProgress() {
    const v = $('videoEl');
    if (!st.playingMovieId || !v || isNaN(v.currentTime)) return;
    const pos = (st.hlsOffsetSec || 0) + (v.currentTime || 0);
    const dur = (st.currentMovie && st.currentMovie.duration_sec > 0)
      ? st.currentMovie.duration_sec
      : (isFinite(v.duration) ? v.duration : 0);
    api(`/api/movies/${st.playingMovieId}/progress`, {
      method: 'POST',
      body: { position: pos, duration: dur },
    }).catch(() => {});
  }

  $('playerQuality').addEventListener('change', () => {
    if (!st.currentMovie || !st.playingMovieId) return;
    const nextQ = $('playerQuality').value;
    if (nextQ !== 'direct' && !(st.transcodeStatus && st.transcodeStatus.ffmpeg_available)) {
      toast('服务端尚未检测到 ffmpeg.exe，请在「设置 → 转码与优化」查看', 'err');
      $('playerQuality').value = 'direct';
      return;
    }
    localStorage.setItem('mm_web_quality', nextQ);
    const v = $('videoEl');
    const curAbs = (st.hlsOffsetSec || 0) + (isNaN(v.currentTime) ? 0 : v.currentTime);
    loadPlayerSource(st.currentMovie, nextQ, curAbs);
    toast(nextQ === 'direct' ? '已切换至原画直链' : `已切换至 ${nextQ} 转码`, 'ok');
  });

  function setRotateBtnLabel() {
    $('btnRotatePlayer').textContent = st.isRotated ? '退出旋转' : '旋转全屏';
  }

  async function toggleRotateFullscreen() {
    const overlay = $('playerOverlay');
    if (st.isRotated || document.fullscreenElement) {
      st.isRotated = false;
      overlay.classList.remove('rotated');
      setRotateBtnLabel();
      try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch (_) {}
      try { if (document.fullscreenElement) await document.exitFullscreen(); } catch (_) {}
      return;
    }

    // Try native fullscreen + landscape orientation lock first (works on Android Chrome)
    let lockedNative = false;
    try {
      const reqFs = overlay.requestFullscreen || overlay.webkitRequestFullscreen;
      if (reqFs) {
        await Promise.resolve(reqFs.call(overlay));
      }
      if (screen.orientation && screen.orientation.lock) {
        await screen.orientation.lock('landscape');
        lockedNative = true;
      }
    } catch (_) {
      lockedNative = false;
    }

    if (lockedNative) {
      st.isRotated = true;
      setRotateBtnLabel();
    } else {
      // Fallback for iOS Safari / desktop / plain HTTP origins: CSS 90° rotated fullscreen
      if (document.fullscreenElement) {
        try { await document.exitFullscreen(); } catch (_) {}
      }
      overlay.classList.add('rotated');
      st.isRotated = true;
      setRotateBtnLabel();
      toast('已启用横屏旋转全屏', 'ok');
    }
  }

  document.addEventListener('fullscreenchange', () => {
    const overlay = $('playerOverlay');
    if (!document.fullscreenElement && !overlay.classList.contains('rotated')) {
      st.isRotated = false;
      setRotateBtnLabel();
      try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch (_) {}
    }
  });

  function closePlayer() {
    if (!$('playerOverlay').classList.contains('open')) return;
    saveProgress();
    if (st.progressTimer) { clearInterval(st.progressTimer); st.progressTimer = null; }
    const overlay = $('playerOverlay');
    st.isRotated = false;
    overlay.classList.remove('rotated');
    setRotateBtnLabel();
    try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch (_) {}
    try { if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); } catch (_) {}
    destroyHls(true);
    showPlayerHint('');
    const v = $('videoEl');
    v.pause(); v.removeAttribute('src'); v.load();
    st.playingMovieId = null;
    st.hlsOffsetSec = 0;
    overlay.classList.remove('open');
    render();
  }

  $('btnRotatePlayer').onclick = toggleRotateFullscreen;
  $('btnClosePlayer').onclick = closePlayer;
  $('btnCopyPlayUrl').onclick = () => copyText(st.playingUrl);
  $('btnCopyPlaySub').onclick = () => copyText(st.playingSubUrl);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if ($('playerOverlay').classList.contains('open')) { closePlayer(); return; }
      closeMobileMenu();
      ['detailModal', 'candModal', 'editModal', 'settingsModal', 'mergeActorsModal', 'renameActorModal'].forEach(id => $(id).classList.remove('open'));
    }
    if (!$('playerOverlay').classList.contains('open')) return;
    const v = $('videoEl');
    if (e.key === ' ') { e.preventDefault(); v.paused ? v.play() : v.pause(); }
    else if (e.key === 'ArrowRight') { v.currentTime = Math.min(v.duration || 1e9, v.currentTime + 10); }
    else if (e.key === 'ArrowLeft') { v.currentTime = Math.max(0, v.currentTime - 10); }
    else if (e.key === 'm' || e.key === 'M') { v.muted = !v.muted; }
    else if (e.key === 'f' || e.key === 'F') {
      if (document.fullscreenElement) document.exitFullscreen();
      else v.requestFullscreen && v.requestFullscreen();
    }
  });

  // ---------- Candidate Picker ----------
  function openCandidates(m) {
    $('candQuery').value = m.code || '';
    $('candResults').innerHTML = '<div style="color:var(--text-muted); font-size:13px;">点击「搜索」查询各刮削源结果</div>';
    $('candModal').classList.add('open');
    if (m.code) searchCandidates();
  }

  async function searchCandidates() {
    if (!st.currentMovie) return;
    const q = $('candQuery').value.trim();
    if (!q) return;
    $('candResults').innerHTML = '<div style="color:var(--text-muted); font-size:13px;">正在搜索刮削源...</div>';
    try {
      const r = await api(`/api/movies/${st.currentMovie.id}/candidates?q=${encodeURIComponent(q)}`);
      const cands = r.candidates || [];
      if (!cands.length) {
        $('candResults').innerHTML = '<div style="color:var(--text-muted); font-size:13px;">未找到匹配结果，请检查番号或代理设置</div>';
        return;
      }
      $('candResults').innerHTML = cands.map(c => `
        <div class="cand-item">
          <div class="cand-info">
            <div class="cand-title"><span class="badge">${esc(c.provider)}</span> ${esc(c.number || '')} ${esc(c.title || '')}</div>
            <div class="cand-meta">演员：${esc((c.actors || []).join(', ') || '未知')} · 发行：${esc((c.release_date || '').slice(0, 10) || '-')}</div>
          </div>
          <button class="btn btn-primary btn-sm" data-pick-p="${esc(c.provider)}" data-pick-id="${esc(c.id)}">使用此结果</button>
        </div>
      `).join('');
    } catch (err) {
      $('candResults').innerHTML = `<div style="color:#fb7185; font-size:13px;">${esc(err.message)}</div>`;
    }
  }

  $('btnCandSearch').onclick = searchCandidates;
  $('candResults').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-pick-p]');
    if (!b || !st.currentMovie) return;
    b.disabled = true; b.textContent = '拉取中...';
    try {
      const r = await api(`/api/movies/${st.currentMovie.id}/scrape`, {
        method: 'POST',
        body: { provider: b.getAttribute('data-pick-p'), provider_id: b.getAttribute('data-pick-id') },
      });
      toast(r.message, 'ok');
      $('candModal').classList.remove('open');
      loadStatus(); loadFacets(); render(); openDetail(st.currentMovie.id);
    } catch (err) {
      toast(err.message, 'err');
      b.disabled = false; b.textContent = '使用此结果';
    }
  });

  // ---------- Edit Metadata ----------
  function openEdit(m) {
    $('edCode').value = m.code || '';
    $('edDate').value = m.release_date || '';
    $('edTitle').value = m.title || '';
    $('edActors').value = (m.actors || []).map(a => a.name).join(', ');
    $('edMaker').value = m.maker || '';
    $('edSeries').value = m.series || '';
    $('edDirector').value = m.director || '';
    $('edRuntime').value = m.runtime || '';
    $('edScore').value = m.score || '';
    $('edGenres').value = (m.genres || []).join(', ');
    $('edSummary').value = m.summary || '';
    $('editModal').classList.add('open');
  }

  $('editForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!st.currentMovie) return;
    try {
      const payload = {
        code: $('edCode').value.trim(),
        release_date: $('edDate').value.trim(),
        title: $('edTitle').value.trim(),
        actors: $('edActors').value.trim(),
        maker: $('edMaker').value.trim(),
        series: $('edSeries').value.trim(),
        director: $('edDirector').value.trim(),
        runtime: Number($('edRuntime').value || 0),
        score: Number($('edScore').value || 0),
        genres: $('edGenres').value.trim(),
        summary: $('edSummary').value.trim(),
      };
      const r = await api(`/api/movies/${st.currentMovie.id}`, { method: 'PUT', body: payload });
      toast(r.message, 'ok');
      $('editModal').classList.remove('open');
      loadFacets(); loadStatus(); render(); openDetail(st.currentMovie.id);
    } catch (err) { toast(err.message, 'err'); }
  });

  // ---------- Settings ----------
  function renderDirList() {
    $('dirList').innerHTML = st.mediaDirs.map((d, i) => `
      <div class="dir-item">
        <span>${esc(d)}</span>
        <button type="button" class="btn btn-danger-outline btn-sm" data-rm-dir="${i}">移除</button>
      </div>
    `).join('') || '<div style="color:var(--text-soft); font-size:12.5px;">请至少添加一个媒体目录</div>';
  }

  $('dirList').addEventListener('click', (e) => {
    const b = e.target.closest('[data-rm-dir]');
    if (!b) return;
    st.mediaDirs.splice(Number(b.getAttribute('data-rm-dir')), 1);
    renderDirList();
  });

  $('btnAddDir').onclick = async () => {
    const val = $('newDirInput').value.trim();
    if (!val) return;
    try {
      const r = await api('/api/check-dir', { method: 'POST', body: { path: val } });
      if (!r.ok) { $('dirCheckHint').textContent = r.message; return; }
      if (!st.mediaDirs.some(d => d.toLowerCase() === r.path.toLowerCase())) {
        st.mediaDirs.push(r.path);
        renderDirList();
      }
      $('newDirInput').value = '';
      $('dirCheckHint').textContent = r.message + '（点击右下角「保存设置」生效并自动扫描）';
    } catch (err) { $('dirCheckHint').textContent = err.message; }
  };

  async function openSettings() {
    $('settingsModal').classList.add('open');
    try {
      const [sRes, stRes] = await Promise.all([api('/api/settings'), api('/api/status')]);
      const s = sRes.settings;
      st.mediaDirs = [...(s.library.media_dirs || [])];
      renderDirList();
      $('cfgInfoSub').value = s.library.info_subdir || 'info';
      $('cfgMinSize').value = s.library.min_file_size_mb;
      $('cfgScanInt').value = s.library.scan_interval_seconds;
      $('cfgExts').value = s.library.video_extensions || '';
      $('cfgAutoScrape').checked = !!s.library.auto_scrape;

      $('cfgScrapeMode').value = s.scraper.mode || 'builtin';
      $('cfgExtUrl').value = s.scraper.external_url || '';
      $('cfgExtTok').value = s.scraper.external_token || '';
      $('cfgProxy').value = s.scraper.proxy || 'auto';
      $('cfgTimeout').value = s.scraper.timeout_seconds || 25;
      $('cfgProviders').value = s.scraper.preferred_providers || '';
      $('cfgFetchAvatars').checked = !!s.scraper.fetch_actor_avatars;
      $('cfgFetchFanart').checked = !!s.scraper.fetch_fanart;
      $('cfgAutoSubs').checked = s.scraper.auto_scrape_subtitles !== false;
      $('cfgSubSources').value = s.scraper.subtitle_sources || 'subtitlecat,jav50,javbuzz';
      $('cfgAutoTranslate').checked = s.scraper.auto_translate_zh !== false;
      $('cfgTransProvider').value = s.scraper.translate_provider || 'auto';
      $('cfgTransUrl').value = s.scraper.translate_api_url || '';
      $('cfgTransModel').value = s.scraper.translate_model || 'gpt-4o-mini';
      $('cfgTransKey').value = s.scraper.translate_api_key || '';
      $('openaiTransGroup').style.display = $('cfgTransProvider').value === 'openai' ? 'block' : 'none';
      $('effProxyHint').textContent = `当前实际生效代理：${s.effective_proxy || '直连 (无代理)'}`;

      $('cfgDlnaEnabled').checked = !!s.dlna.enabled;
      $('cfgDlnaAuth').checked = !!s.dlna.require_auth;
      $('cfgDlnaName').value = s.dlna.friendly_name || '';
      $('cfgHost').value = s.server.host === '127.0.0.1' ? '127.0.0.1' : '0.0.0.0';
      $('cfgPort').value = s.server.port || 8096;
      $('cfgUser').value = s.server.username || 'admin';
      $('cfgPass').value = s.server.access_password || '';

      $('cfgFilePath').textContent = s.config_path || 'config.ini';
      const tcCfg = s.transcode || {};
      $('cfgTcEnabled').checked = tcCfg.enabled !== false;
      $('cfgTcPath').value = tcCfg.ffmpeg_path || 'auto';
      $('cfgTcHw').value = tcCfg.hwaccel || 'auto';
      $('cfgTcWanQuality').value = tcCfg.default_wan_quality || '720p';
      $('cfgTcMaxSess').value = tcCfg.max_sessions || 2;
      $('cfgTcBr1080').value = tcCfg.hls_bitrate_1080p || '4000k';
      $('cfgTcBr720').value = tcCfg.hls_bitrate_720p || '2000k';
      $('cfgTcBr480').value = tcCfg.hls_bitrate_480p || '1000k';
      $('cfgTcBr360').value = tcCfg.hls_bitrate_360p || '600k';
      if (stRes.transcode) {
        st.transcodeStatus = stRes.transcode;
        updateTranscodeStatusUi(stRes.transcode);
      }
      const lan = (stRes.lan_urls || []).join('  ');
      $('kodiInfoBox').textContent =
        `方式1 (DLNA/UPnP)：Kodi → 视频 → 添加视频 → 浏览 → UPnP 设备 → 选择「${s.dlna.friendly_name}」\n` +
        `方式2 (M3U 播放列表)：${stRes.playlist_url}\n` +
        `局域网 Web 地址：${lan || location.origin}`;
      $('scanLogsBox').textContent = ((stRes.scanner || {}).logs || []).join('\n') || '暂无日志';
      $('tuNoAdminPassWarn').style.display = s.server.access_password ? 'none' : 'block';
      await loadTempUsers();
    } catch (err) { toast(err.message, 'err'); }
  }

  $('btnOpenSettings').onclick = openSettings;

  document.querySelectorAll('.modal-tab').forEach(tab => {
    tab.onclick = () => {
      document.querySelectorAll('.modal-tab').forEach(t => t.classList.toggle('active', t === tab));
      const pid = tab.getAttribute('data-pane');
      document.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === pid));
    };
  });

  $('settingsForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!st.mediaDirs.length) { toast('请至少保留一个媒体目录', 'err'); return; }
    try {
      const payload = {
        library: {
          media_dirs: st.mediaDirs,
          info_subdir: $('cfgInfoSub').value.trim() || 'info',
          min_file_size_mb: Number($('cfgMinSize').value || 0),
          scan_interval_seconds: Number($('cfgScanInt').value || 0),
          video_extensions: $('cfgExts').value.trim(),
          auto_scrape: $('cfgAutoScrape').checked,
        },
        scraper: {
          mode: $('cfgScrapeMode').value,
          external_url: $('cfgExtUrl').value.trim(),
          external_token: $('cfgExtTok').value.trim(),
          proxy: $('cfgProxy').value.trim() || 'auto',
          timeout_seconds: Number($('cfgTimeout').value || 25),
          preferred_providers: $('cfgProviders').value.trim(),
          fetch_actor_avatars: $('cfgFetchAvatars').checked,
          fetch_fanart: $('cfgFetchFanart').checked,
          auto_scrape_subtitles: $('cfgAutoSubs').checked,
          subtitle_sources: $('cfgSubSources').value.trim() || 'subtitlecat,jav50,javbuzz',
          auto_translate_zh: $('cfgAutoTranslate').checked,
          translate_provider: $('cfgTransProvider').value,
          translate_api_url: $('cfgTransUrl').value.trim(),
          translate_model: $('cfgTransModel').value.trim() || 'gpt-4o-mini',
          translate_api_key: $('cfgTransKey').value.trim(),
        },
        dlna: {
          enabled: $('cfgDlnaEnabled').checked,
          require_auth: $('cfgDlnaAuth').checked,
          friendly_name: $('cfgDlnaName').value.trim() || 'MyMedia 私人影音库',
        },
        transcode: {
          enabled: $('cfgTcEnabled').checked,
          ffmpeg_path: $('cfgTcPath').value.trim() || 'auto',
          hwaccel: $('cfgTcHw').value || 'auto',
          default_wan_quality: $('cfgTcWanQuality').value || '720p',
          max_sessions: Number($('cfgTcMaxSess').value || 2),
          hls_bitrate_1080p: $('cfgTcBr1080').value.trim() || '4000k',
          hls_bitrate_720p: $('cfgTcBr720').value.trim() || '2000k',
          hls_bitrate_480p: $('cfgTcBr480').value.trim() || '1000k',
          hls_bitrate_360p: $('cfgTcBr360').value.trim() || '600k',
        },
        server: {
          host: $('cfgHost').value,
          port: Number($('cfgPort').value || 8096),
          username: $('cfgUser').value.trim() || 'admin',
          access_password: $('cfgPass').value,
        },
      };
      const r = await api('/api/settings', { method: 'PUT', body: payload });
      let msg = '设置已明文保存至 config.ini';
      if (r.app_restart_needed) msg += '（端口/监听地址/DLNA开关修改后需重启生效）';
      toast(msg, 'ok');
      $('settingsModal').classList.remove('open');
      setTimeout(() => { loadStatus(); loadFacets(); render(); }, 600);
    } catch (err) { toast(err.message, 'err'); }
  });

  function updateTranscodeStatusUi(tc) {
    if (!$('tcStatusBox')) return;
    if (!tc) { $('tcStatusBox').textContent = '暂无状态'; return; }
    const avail = (tc.available_encoders || []).join(', ') || '-';
    const active = (tc.active_sessions || []).length;
    const lines = [
      `状态：${tc.ffmpeg_available ? '已就绪' : '未就绪'}${tc.error ? '（' + tc.error + '）' : ''}`,
      `FFmpeg 路径：${tc.ffmpeg_path || '未检测到'}`,
      `当前编码器：${tc.encoder_label || '-'}（可用：${avail}）`,
      `活跃转码路数：${active} / ${tc.max_sessions || 2}`,
    ];
    $('tcStatusBox').textContent = lines.join('\n');
    const fs = tc.faststart || {};
    if (fs.running) {
      $('tcFaststartHint').textContent = `faststart 正在优化：${fs.current || ''}（${fs.done}/${fs.total}，失败 ${fs.failed}）`;
    } else if (fs.last_message) {
      $('tcFaststartHint').textContent = fs.last_message;
    }
  }

  $('btnReprobeFfmpeg').onclick = async () => {
    const b = $('btnReprobeFfmpeg');
    b.disabled = true; b.textContent = '检测中...';
    try {
      const r = await api('/api/transcode/reprobe', { method: 'POST', body: {} });
      st.transcodeStatus = r.transcode;
      updateTranscodeStatusUi(r.transcode);
      toast(r.transcode.ffmpeg_available ? `已就绪：${r.transcode.encoder_label}` : (r.transcode.error || '未检测到 FFmpeg'), r.transcode.ffmpeg_available ? 'ok' : 'err');
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      b.disabled = false; b.textContent = '重新检测 FFmpeg / 核显';
    }
  };

  $('btnFaststartAll').onclick = async () => {
    const b = $('btnFaststartAll');
    b.disabled = true;
    try {
      const r = await api('/api/faststart-all', { method: 'POST', body: {} });
      toast(r.message, 'ok');
      setTimeout(loadStatus, 500);
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      b.disabled = false;
    }
  };

  // ---------- Temp Users ----------
  function applyRoleUi() {
    const isTemp = st.role === 'temp';
    const hideIds = ['btnScan', 'btnScrapeAll', 'btnScrapeSubs', 'btnTranslateAll', 'btnOpenSettings'];
    hideIds.forEach(id => {
      const el = $(id);
      if (el) el.style.display = isTemp ? 'none' : '';
    });
    const sa = document.querySelector('.side-actions');
    if (sa) sa.style.display = isTemp ? 'none' : '';
  }

  function calcPresetExpiresAt(preset) {
    if (preset === 'forever') return '';
    if (preset === 'custom') return ($('tuCustomExp').value || '').replace('T', ' ').trim();
    const hoursMap = { '1h': 1, '6h': 6, '1d': 24, '3d': 72, '7d': 168, '30d': 720 };
    const hrs = hoursMap[preset] || 168;
    const d = new Date(Date.now() + hrs * 3600 * 1000);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function renderTempUsers(users) {
    const box = $('tuList');
    if (!box) return;
    if (!users || !users.length) {
      box.innerHTML = '<div class="field-hint">暂无临时用户</div>';
      return;
    }
    const statusMap = {
      active: { label: '生效中', cls: 'tu-status-active' },
      expired: { label: '已过期', cls: 'tu-status-expired' },
      disabled: { label: '已禁用', cls: 'tu-status-disabled' },
    };
    box.innerHTML = users.map(u => {
      const s = statusMap[u.status] || statusMap.active;
      const exp = u.expires_at ? `有效期至 ${esc(u.expires_at)}` : '永久有效';
      const note = u.note ? ` · 备注：${esc(u.note)}` : '';
      const toggleLabel = u.enabled ? '禁用' : '启用';
      return `
        <div class="tu-item" data-tu-name="${esc(u.username)}">
          <div class="tu-info">
            <div class="tu-head">
              <span>${esc(u.username)}</span>
              <span class="badge ${s.cls}">${s.label}</span>
            </div>
            <div class="tu-meta">密码：<code>${esc(u.password)}</code> · ${exp}${note}</div>
          </div>
          <div class="tu-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-tu-copy="${esc(u.username)}" data-tu-pw="${esc(u.password)}" data-tu-exp="${esc(u.expires_at || '')}">复制</button>
            <button type="button" class="btn btn-secondary btn-sm" data-tu-extend="${esc(u.username)}" data-tu-exp="${esc(u.expires_at || '')}">+7天</button>
            <button type="button" class="btn btn-secondary btn-sm" data-tu-toggle="${esc(u.username)}" data-tu-en="${u.enabled ? '0' : '1'}">${toggleLabel}</button>
            <button type="button" class="btn btn-danger-outline btn-sm" data-tu-del="${esc(u.username)}">删除</button>
          </div>
        </div>
      `;
    }).join('');
  }

  async function loadTempUsers() {
    try {
      const r = await api('/api/temp-users');
      renderTempUsers(r.users || []);
    } catch (err) {
      if ($('tuList')) $('tuList').innerHTML = `<div class="field-hint" style="color:#fda4af;">加载失败：${esc(err.message)}</div>`;
    }
  }

  $('tuDurationPreset').addEventListener('change', () => {
    $('tuCustomExpWrap').style.display = $('tuDurationPreset').value === 'custom' ? 'block' : 'none';
  });

  $('btnTuGenPw').onclick = () => {
    const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789';
    let pw = '';
    const arr = new Uint32Array(8);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(arr);
    for (let i = 0; i < 8; i++) pw += chars[(arr[i] || Math.floor(Math.random() * 1e6)) % chars.length];
    $('tuPassword').value = pw;
  };

  $('btnTuAdd').onclick = async () => {
    const username = $('tuUsername').value.trim();
    const password = $('tuPassword').value;
    const preset = $('tuDurationPreset').value;
    const expires_at = calcPresetExpiresAt(preset);
    const note = $('tuNote').value.trim();
    if (preset === 'custom' && !expires_at) {
      toast('请选择自定义过期时间', 'err');
      return;
    }
    const b = $('btnTuAdd');
    b.disabled = true;
    try {
      const r = await api('/api/temp-users', {
        method: 'POST',
        body: { username, password, expires_at, note, enabled: true },
      });
      toast(r.message, 'ok');
      $('tuUsername').value = '';
      $('tuPassword').value = '';
      $('tuNote').value = '';
      renderTempUsers(r.users || []);
    } catch (err) {
      toast(err.message, 'err');
    } finally {
      b.disabled = false;
    }
  };

  $('tuList').addEventListener('click', async (e) => {
    const cp = e.target.closest('[data-tu-copy]');
    if (cp) {
      const u = cp.getAttribute('data-tu-copy');
      const p = cp.getAttribute('data-tu-pw');
      const ex = cp.getAttribute('data-tu-exp');
      copyText(`地址：${location.origin}\n账号：${u}\n密码：${p}\n有效期：${ex ? ex : '永久'}`);
      return;
    }
    const ext = e.target.closest('[data-tu-extend]');
    if (ext) {
      const u = ext.getAttribute('data-tu-extend');
      const curExp = (ext.getAttribute('data-tu-exp') || '').replace(' ', 'T');
      const curMs = curExp ? Date.parse(curExp) : NaN;
      const baseMs = (!isNaN(curMs) && curMs > Date.now()) ? curMs : Date.now();
      const d = new Date(baseMs + 7 * 24 * 3600 * 1000);
      const pad = n => String(n).padStart(2, '0');
      const nextExp = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
      try {
        const r = await api(`/api/temp-users/${encodeURIComponent(u)}`, { method: 'PUT', body: { expires_at: nextExp, enabled: true } });
        toast(`已将「${u}」有效期延至 ${nextExp}`, 'ok');
        renderTempUsers(r.users || []);
      } catch (err) { toast(err.message, 'err'); }
      return;
    }
    const tg = e.target.closest('[data-tu-toggle]');
    if (tg) {
      const u = tg.getAttribute('data-tu-toggle');
      const en = tg.getAttribute('data-tu-en') === '1';
      try {
        const r = await api(`/api/temp-users/${encodeURIComponent(u)}`, { method: 'PUT', body: { enabled: en } });
        toast(en ? `已启用「${u}」` : `已禁用「${u}」（当前会话已立即踢出）`, 'ok');
        renderTempUsers(r.users || []);
      } catch (err) { toast(err.message, 'err'); }
      return;
    }
    const dl = e.target.closest('[data-tu-del]');
    if (dl) {
      const u = dl.getAttribute('data-tu-del');
      if (!confirm(`确定删除临时用户「${u}」吗？删除后该账号当前登录会立即失效。`)) return;
      try {
        const r = await api(`/api/temp-users/${encodeURIComponent(u)}`, { method: 'DELETE' });
        toast(r.message, 'ok');
        renderTempUsers(r.users || []);
      } catch (err) { toast(err.message, 'err'); }
    }
  });

  $('btnShutdown').onclick = async () => {
    if (!confirm('确定要退出影音库服务吗？')) return;
    try { await api('/api/shutdown', { method: 'POST', body: {} }); toast('服务正在退出', 'ok'); $('settingsModal').classList.remove('open'); }
    catch (err) { toast(err.message, 'err'); }
  };

  // ---------- Global Delegation ----------
  document.addEventListener('click', (e) => {
    const closeBtn = e.target.closest('[data-close]');
    if (closeBtn) { $(closeBtn.getAttribute('data-close')).classList.remove('open'); return; }
    if (e.target.classList.contains('modal-backdrop')) { e.target.classList.remove('open'); return; }

    const nav = e.target.closest('[data-view]');
    if (nav) {
      st.mergeMode = false;
      st.selectedActorIds.clear();
      clearSubFilters();
      setActiveNav(nav.getAttribute('data-view'));
      closeMobileMenu();
      render();
      return;
    }
    if (e.target.id === 'btnToggleMerge') {
      st.mergeMode = true; st.selectedActorIds.clear(); renderActors(); return;
    }
    if (e.target.id === 'btnCancelMerge' || e.target.id === 'btnCancelMergeBar') {
      st.mergeMode = false; st.selectedActorIds.clear(); renderActors(); return;
    }
    if (e.target.id === 'btnOpenMergeModal') {
      openMergeModal(); return;
    }
    if (e.target.id === 'btnRenameActor' && st.currentActorObj) {
      openRenameModal(st.currentActorObj); return;
    }
    const card = e.target.closest('[data-mid]');
    if (card) { openDetail(Number(card.getAttribute('data-mid'))); return; }
    const actorCard = e.target.closest('[data-actor]');
    if (actorCard) {
      if (st.mergeMode) {
        const aid = Number(actorCard.getAttribute('data-aid'));
        if (st.selectedActorIds.has(aid)) st.selectedActorIds.delete(aid);
        else st.selectedActorIds.add(aid);
        renderActors();
        return;
      }
      clearSubFilters();
      st.filterActor = actorCard.getAttribute('data-actor');
      render();
      return;
    }
    const fchip = e.target.closest('[data-fkind]');
    if (fchip) {
      const k = fchip.getAttribute('data-fkind'), v = fchip.getAttribute('data-fval');
      clearSubFilters();
      if (k === 'makers') st.filterMaker = v;
      else if (k === 'series') st.filterSeries = v;
      else if (k === 'genres') st.filterGenre = v;
      render();
      return;
    }
    if (e.target.id === 'btnBackActors') { clearSubFilters(); setActiveNav('actors'); render(); return; }
    if (e.target.id === 'btnClearFacet') { clearSubFilters(); render(); return; }

    const ja = e.target.closest('[data-jump-actor]');
    if (ja) { $('detailModal').classList.remove('open'); clearSubFilters(); setActiveNav('actors'); st.filterActor = ja.getAttribute('data-jump-actor'); render(); return; }
    const jm = e.target.closest('[data-jump-maker]');
    if (jm) { e.preventDefault(); $('detailModal').classList.remove('open'); clearSubFilters(); setActiveNav('makers'); st.filterMaker = jm.getAttribute('data-jump-maker'); render(); return; }
    const js = e.target.closest('[data-jump-series]');
    if (js) { e.preventDefault(); $('detailModal').classList.remove('open'); clearSubFilters(); setActiveNav('series'); st.filterSeries = js.getAttribute('data-jump-series'); render(); return; }
    const jg = e.target.closest('[data-jump-genre]');
    if (jg) { $('detailModal').classList.remove('open'); clearSubFilters(); setActiveNav('genres'); st.filterGenre = jg.getAttribute('data-jump-genre'); render(); return; }
    const ou = e.target.closest('[data-open-url]');
    if (ou) {
      const url = ou.getAttribute('data-open-url') || '';
      if (/^https?:\/\//i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
      return;
    }
  });

  $('btnScan').onclick = async () => {
    try { await api('/api/scan', { method: 'POST', body: {} }); toast('已开始扫描媒体目录', 'ok'); setTimeout(loadStatus, 400); }
    catch (err) { toast(err.message, 'err'); }
  };

  $('btnScrapeAll').onclick = async () => {
    try {
      const r = await api('/api/scrape-all', { method: 'POST', body: { include_failed: true } });
      toast(r.queued > 0 ? `已加入 ${r.queued} 部影片到刮削队列` : '所有影片均已刮削完成', 'ok');
      setTimeout(loadStatus, 400);
    } catch (err) { toast(err.message, 'err'); }
  };

  $('btnScrapeSubs').onclick = async () => {
    try {
      const r = await api('/api/scrape-subtitles', { method: 'POST', body: { include_failed: true } });
      toast(r.queued > 0 ? `开始批量刮削 ${r.queued} 部影片的中文字幕` : '所有影片均已有中文字幕', 'ok');
      setTimeout(loadStatus, 400);
    } catch (err) { toast(err.message, 'err'); }
  };

  $('btnTranslateAll').onclick = async () => {
    try {
      const r = await api('/api/translate-all', { method: 'POST', body: { force: false } });
      toast(r.queued > 0 ? `开始批量翻译 ${r.queued} 部影片元数据为中文` : '暂无已刮削影片可翻译', 'ok');
      setTimeout(loadStatus, 400);
    } catch (err) { toast(err.message, 'err'); }
  };

  $('btnToggleMenu').onclick = toggleMenu;
  $('sidebarBackdrop').onclick = closeMobileMenu;
  $('cfgTransProvider').addEventListener('change', () => {
    $('openaiTransGroup').style.display = $('cfgTransProvider').value === 'openai' ? 'block' : 'none';
  });

  // ---------- Actor Merge & Rename ----------
  function openMergeModal() {
    const selected = st.actorsList.filter(a => st.selectedActorIds.has(a.id));
    if (selected.length < 2) { toast('请至少选择 2 位演员', 'err'); return; }
    // Default target to actor with most movies (then avatar)
    const best = [...selected].sort((a, b) => (b.movie_count - a.movie_count) || (b.has_avatar - a.has_avatar))[0];
    $('mergeTargetName').value = best.name;
    $('mergeRememberAliases').checked = true;
    $('mergeCandidates').innerHTML = selected.map(a =>
      `<button type="button" class="tag-chip" data-pick-target="${esc(a.name)}">${esc(a.name)} (${a.movie_count})</button>`
    ).join('');
    $('mergeActorsModal').classList.add('open');
  }

  $('mergeCandidates').addEventListener('click', (e) => {
    const b = e.target.closest('[data-pick-target]');
    if (b) $('mergeTargetName').value = b.getAttribute('data-pick-target');
  });

  $('mergeActorsForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const targetName = $('mergeTargetName').value.trim();
    const sourceIds = Array.from(st.selectedActorIds);
    if (!targetName || sourceIds.length < 2) return;
    try {
      const r = await api('/api/actors/merge', {
        method: 'POST',
        body: { source_ids: sourceIds, target_name: targetName, remember_aliases: $('mergeRememberAliases').checked },
      });
      toast(`已合并为「${r.target_name}」，同步更新 ${ (r.affected_movie_ids || []).length } 部影片`, 'ok');
      $('mergeActorsModal').classList.remove('open');
      st.mergeMode = false;
      st.selectedActorIds.clear();
      loadStatus(); loadFacets(); render();
    } catch (err) { toast(err.message, 'err'); }
  });

  function openRenameModal(actorObj) {
    st.currentActorObj = actorObj;
    $('renameTargetName').value = actorObj.name;
    $('renameRememberAlias').checked = true;
    renderAliasPills(actorObj.aliases || []);
    $('renameActorModal').classList.add('open');
  }

  function renderAliasPills(aliases) {
    if (!aliases.length) {
      $('renameAliasList').innerHTML = '<span class="field-hint" style="margin:0;">暂无已保存别名</span>';
      return;
    }
    $('renameAliasList').innerHTML = aliases.map(al =>
      `<span class="alias-pill">${esc(al)}<button type="button" data-del-alias="${esc(al)}" title="移除此别名">&times;</button></span>`
    ).join('');
  }

  $('renameAliasList').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-del-alias]');
    if (!b || !st.currentActorObj) return;
    const al = b.getAttribute('data-del-alias');
    try {
      await api('/api/actors/aliases/delete', { method: 'POST', body: { alias: al } });
      st.currentActorObj.aliases = (st.currentActorObj.aliases || []).filter(x => x !== al);
      renderAliasPills(st.currentActorObj.aliases);
      toast(`已移除别名「${al}」`, 'ok');
      render();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('renameActorForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (!st.currentActorObj) return;
    const newName = $('renameTargetName').value.trim();
    if (!newName) return;
    try {
      const r = await api(`/api/actors/${st.currentActorObj.id}/rename`, {
        method: 'POST',
        body: { new_name: newName, remember_alias: $('renameRememberAlias').checked },
      });
      toast(`已更新为「${r.target_name}」`, 'ok');
      $('renameActorModal').classList.remove('open');
      st.filterActor = r.target_name;
      loadStatus(); loadFacets(); render();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('btnExportBackup').onclick = () => {
    const inc = $('chkBackupConfig').checked ? '1' : '0';
    location.href = `/api/backup/export?include_config=${inc}`;
    toast('正在打包下载全部刮削备份...', 'ok');
  };

  $('btnImportZip').onclick = () => $('backupZipInput').click();
  $('backupZipInput').addEventListener('change', async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = '';
    if (!file) return;
    $('importZipStatus').textContent = '正在上传并恢复...';
    try {
      const res = await fetch('/api/backup/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || '导入失败');
      const msg = `恢复 ${data.restored_files} 个文件，同步 ${data.imported_movies} 部元数据 / ${data.imported_subtitles} 条字幕`;
      $('importZipStatus').textContent = msg;
      toast(msg, 'ok');
      loadFacets(); loadStatus(); render();
    } catch (err) {
      $('importZipStatus').textContent = err.message;
      toast(err.message, 'err');
    }
  });

  $('btnImportFolder').onclick = async () => {
    const folder = $('importFolderInput').value.trim();
    if (!folder) { toast('请输入要导入的本地文件夹路径', 'err'); return; }
    $('importFolderHint').textContent = '正在扫描并导入...';
    try {
      const data = await api('/api/backup/import-folder', { method: 'POST', body: { folder } });
      const msg = `复制 ${data.copied_files} 个文件，同步 ${data.imported_movies} 部元数据 / ${data.imported_subtitles} 条字幕`;
      $('importFolderHint').textContent = msg;
      toast(msg, 'ok');
      loadFacets(); loadStatus(); render();
    } catch (err) {
      $('importFolderHint').textContent = err.message;
      toast(err.message, 'err');
    }
  };

  $('searchInput').addEventListener('input', () => {
    clearTimeout(st.searchTimer);
    st.searchTimer = setTimeout(() => { st.q = $('searchInput').value.trim(); render(); }, 250);
  });

  $('sortSelect').addEventListener('change', () => {
    st.sort = $('sortSelect').value;
    render();
  });

  $('loginForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      await api('/api/login', { method: 'POST', body: { username: $('loginUser').value.trim(), password: $('loginPass').value } });
      $('loginOverlay').classList.remove('open');
      $('btnLogout').style.display = 'inline-flex';
      boot();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('btnLogout').onclick = async () => {
    await fetch('/api/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    location.href = '/login';
  };

  async function boot() {
    await Promise.all([loadStatus(), loadFacets()]);
    await render();
  }

  async function init() {
    const auth = await fetch('/api/auth/status').then(r => r.json()).catch(() => ({ initialized: true, auth_enabled: false, authenticated: true, role: 'admin' }));
    if (auth.initialized === false) {
      location.href = '/setup';
      return;
    }
    st.authEnabled = !!auth.auth_enabled;
    st.role = auth.role || 'admin';
    st.username = auth.username || '';
    st.expiresAt = auth.expires_at || '';
    applyRoleUi();
    $('btnLogout').style.display = auth.auth_enabled ? 'inline-flex' : 'none';
    if (auth.auth_enabled && !auth.authenticated) {
      location.href = '/login';
      return;
    }
    await boot();
    setInterval(() => {
      if (!document.hidden) {
        loadStatus();
      }
    }, 3000);
    setInterval(() => {
      if (!document.hidden && !$('playerOverlay').classList.contains('open')) {
        loadFacets();
      }
    }, 10000);
  }

  init();
})();
