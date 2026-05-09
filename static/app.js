/* ── State ───────────────────────────────────────────────── */
const state = {
  currentTab: 'search',
  videosPage: 1,
  videoFilter: '',
  filterTimer: null,
};

/* ── DOM Helpers ─────────────────────────────────────────── */
const $  = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function show(el) { el?.classList.remove('hidden'); }
function hide(el) { el?.classList.add('hidden'); }

function formatDate(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleDateString('tr-TR', {
    year: 'numeric', month: 'long', day: 'numeric',
  });
}

/* ── Tab Navigation ──────────────────────────────────────── */
$$('.nav-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    const tab = btn.dataset.tab;
    $$('.nav-btn').forEach(b => b.classList.remove('active'));
    $$('.tab').forEach(t => {
      t.classList.remove('active');
      t.classList.add('hidden');
    });
    btn.classList.add('active');
    const target = $(`#tab-${tab}`);
    target?.classList.add('active');
    target?.classList.remove('hidden');
    state.currentTab = tab;
    if (tab === 'videos' && $('#videos-grid').children.length === 0) {
      loadVideos();
      loadStats();
    }
    if (tab === 'claims') {
      loadClaimsStats();
      loadClaims();
    }
    if (tab === 'roadmap' && !window.__roadmapLoaded) {
      loadRoadmap();
      window.__roadmapLoaded = true;
    }
    if (tab === 'glossary' && !window.__glossaryLoaded) {
      loadGlossary();
      window.__glossaryLoaded = true;
    }
  });
});

/* ── Search ──────────────────────────────────────────────── */
$('#search-btn').addEventListener('click', runSearch);
$('#search-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); runSearch(); }
});

// Yazarken arama (300ms debounce)
let searchDebounce;
$('#search-input').addEventListener('input', () => {
  clearTimeout(searchDebounce);
  const q = $('#search-input').value.trim();
  if (q.length < 2) {
    hide($('#search-results'));
    setUrlQuery('');
    return;
  }
  searchDebounce = setTimeout(runSearch, 300);
});

// Mod değişince anlık yeniden ara
$$('input[name="mode"]').forEach(r => {
  r.addEventListener('change', () => {
    if ($('#search-input').value.trim().length >= 2) runSearch();
  });
});

// Popüler arama chip'leri
$$('.quick-chip').forEach(chip => {
  chip.addEventListener('click', () => {
    $('#search-input').value = chip.dataset.q;
    runSearch();
  });
});

// URL'de arama saklama / geri tuşu
function setUrlQuery(q) {
  const url = new URL(window.location);
  if (q) url.searchParams.set('q', q);
  else url.searchParams.delete('q');
  window.history.replaceState({}, '', url);
}

window.addEventListener('popstate', () => {
  const q = new URLSearchParams(window.location.search).get('q') || '';
  $('#search-input').value = q;
  if (q) runSearch();
  else hide($('#search-results'));
});

// Sayfa açılışında URL'den arama
document.addEventListener('DOMContentLoaded', () => {
  const q = new URLSearchParams(window.location.search).get('q');
  if (q) {
    $('#search-input').value = q;
    runSearch();
  }
  loadHeroStats();
});

async function loadHeroStats() {
  try {
    const res = await fetch('/api/stats');
    const s = await res.json();
    $('#hero-stats').innerHTML = `
      <div class="hs-item">
        <span class="hs-num">${s.total_videos.toLocaleString('tr-TR')}</span>
        video
      </div>
      <div class="hs-item">
        <span class="hs-num">${s.transcribed.toLocaleString('tr-TR')}</span>
        transkript
      </div>
      <div class="hs-item">
        <span class="hs-num">${s.total_segments.toLocaleString('tr-TR')}</span>
        aranabilir segment
      </div>
    `;
    // Hero başlığını gerçek sayıyla güncelle
    const heroH1 = $('.search-hero h1');
    if (heroH1) heroH1.textContent = `${s.total_videos} videoda ara`;
  } catch (_) {}
}

async function runSearch() {
  const q = $('#search-input').value.trim();
  if (q.length < 2) return;

  setUrlQuery(q);
  const mode = $('input[name="mode"]:checked').value;

  hide($('#search-results'));
  hide($('#no-results'));
  show($('#search-loading'));

  try {
    const endpoint = mode === 'transcript'
      ? `/api/search/transcript?q=${encodeURIComponent(q)}`
      : `/api/search/title?q=${encodeURIComponent(q)}`;

    const res = await fetch(endpoint);
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();

    renderSearchResults(data, mode, q);
  } catch (err) {
    console.error(err);
    alert('Arama sırasında hata oluştu.');
  } finally {
    hide($('#search-loading'));
  }
}

function renderSearchResults(data, mode, q) {
  const grid = $('#results-grid');
  const section = $('#search-results');
  const noResults = $('#no-results');
  const countEl = $('#results-count');
  const modeEl = $('#results-mode-label');

  grid.innerHTML = '';

  if (mode === 'transcript') {
    const totalMatches = (data.results || []).reduce((s, r) => s + (r.matches?.length || 0), 0);
    countEl.textContent = `${data.count} videoda ${totalMatches} sonuç`;
  } else {
    countEl.textContent = `${data.count} video`;
  }
  modeEl.textContent = mode === 'transcript' ? '— transkript içinde' : '— başlıklarda';

  show(section);

  if (data.count === 0) {
    show(noResults);
    return;
  }

  hide(noResults);

  if (mode === 'transcript') {
    data.results.forEach(r => grid.appendChild(buildTranscriptCard(r, q)));
    grid.querySelectorAll('.claim-btn').forEach(btn => {
      btn.addEventListener('click', e => {
        e.preventDefault();
        e.stopPropagation();
        draftClaimFromSegment(btn);
      });
    });
  } else {
    data.results.forEach(r => grid.appendChild(buildTitleCard(r)));
  }
}

async function draftClaimFromSegment(btn) {
  const videoId  = btn.dataset.vid;
  const timecode = parseFloat(btn.dataset.tc);

  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="cb-icon">⏳</span><span class="cb-label">AI...</span>';

  try {
    const res = await fetch('/api/claims/draft', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ video_id: videoId, timecode }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    const draft = await res.json();

    switchToTab('claims');
    openClaimModal({
      claim_text:   draft.claim_text || '',
      video_id:     videoId,
      timecode:     timecode,
      claim_date:   draft.claim_date || '',
      category:     draft.category || '',
      status:       draft.status || 'pending',
      outcome_text: draft.outcome_text || '',
      outcome_date: '',
    });

    if (!draft.is_clear) {
      const errEl = $('#cf-error');
      if (errEl) errEl.textContent = '⚠ AI net iddia çıkaramadı, lütfen düzenle.';
    }
  } catch (err) {
    alert('İddia taslağı oluşturulamadı: ' + err.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

// Programmatic tab switching
function switchToTab(name) {
  const navBtn = document.querySelector(`.nav-btn[data-tab="${name}"]`);
  if (navBtn) navBtn.click();
}

function buildTranscriptCard(r, q) {
  const card = document.createElement('div');
  card.className = 'result-card grouped';

  const thumb = r.thumbnail_url
    ? `<img src="${r.thumbnail_url}" alt="" loading="lazy" />`
    : '';
  const date = formatDate(r.published_at);

  const matches = r.matches || [];
  const firstThree = matches.slice(0, 3);
  const rest = matches.slice(3);

  const matchBlocks = firstThree.map(m => `
    <div class="match-row">
      <a class="match-link" href="${m.youtube_url}" target="_blank" rel="noopener">
        <span class="match-time">${m.timecode}</span>
        <span class="match-text">${highlight(m.excerpt || m.match_text, q)}</span>
      </a>
      <button class="claim-btn"
              data-vid="${r.video_id}"
              data-tc="${m.start_time}"
              title="AI ile iddia oluştur">
        <span class="cb-icon">✦</span><span class="cb-label">İddia</span>
      </button>
    </div>
  `).join('');

  const moreChips = rest.length
    ? `<div class="more-times">
         ${rest.map(m => `
           <a class="time-chip" href="${m.youtube_url}" target="_blank" rel="noopener">
             ${m.timecode}
           </a>`).join('')}
       </div>`
    : '';

  const countLabel = matches.length > 1
    ? `<span class="match-count">${matches.length} sonuç</span>`
    : '';

  card.innerHTML = `
    <a class="card-header" href="${r.youtube_url}" target="_blank" rel="noopener">
      <div class="thumb-wrap">${thumb}</div>
      <div class="header-text">
        <div class="card-title">${escHtml(r.title)}</div>
        <div class="card-meta">
          <span>${date}</span>
          ${countLabel}
        </div>
      </div>
    </a>
    <div class="match-list">
      ${matchBlocks}
      ${moreChips}
    </div>
  `;
  return card;
}

function buildTitleCard(r) {
  const card = document.createElement('div');
  card.className = 'result-card';
  card.onclick = () => window.open(r.youtube_url, '_blank');

  const thumb = r.thumbnail_url
    ? `<img src="${r.thumbnail_url}" alt="" loading="lazy" />`
    : '';

  const date = formatDate(r.published_at);

  card.innerHTML = `
    <div class="thumb-wrap">${thumb}</div>
    <div class="card-body">
      <div class="card-title">${escHtml(r.title)}</div>
      <div class="card-meta">
        <span>${date}</span>
        <a class="card-link" href="${r.youtube_url}" target="_blank" rel="noopener"
           onclick="event.stopPropagation()">
          ▶ İzle
        </a>
      </div>
    </div>
  `;
  return card;
}

/* ── Videos Tab ──────────────────────────────────────────── */
async function loadVideos() {
  show($('#videos-loading'));
  hide($('#pagination'));

  const q = state.videoFilter;
  const url = `/api/videos?page=${state.videosPage}&limit=24${q ? `&q=${encodeURIComponent(q)}` : ''}`;

  try {
    const res = await fetch(url);
    const data = await res.json();
    renderVideos(data);
  } catch (err) {
    console.error(err);
  } finally {
    hide($('#videos-loading'));
  }
}

function renderVideos(data) {
  const grid = $('#videos-grid');
  grid.innerHTML = '';

  data.videos.forEach(v => {
    const card = document.createElement('div');
    card.className = 'video-card';
    card.onclick = () => window.open(v.youtube_url, '_blank');

    const thumb = v.thumbnail_url
      ? `<img src="${v.thumbnail_url}" alt="" loading="lazy" />`
      : '';

    const badge = v.transcript_fetched
      ? `<span class="vc-badge ok">Transkript ✓</span>`
      : `<span class="vc-badge">Transkript yok</span>`;

    card.innerHTML = `
      <div class="thumb-wrap">${thumb}</div>
      <div class="vc-body">
        <div class="vc-title">${escHtml(v.title)}</div>
        <div class="vc-date">${formatDate(v.published_at)}</div>
        ${badge}
      </div>
    `;
    grid.appendChild(card);
  });

  renderPagination(data.total, data.page, data.limit);
}

function renderPagination(total, page, limit) {
  const pg = $('#pagination');
  pg.innerHTML = '';
  const totalPages = Math.ceil(total / limit);
  if (totalPages <= 1) return;

  show(pg);

  const prev = document.createElement('button');
  prev.className = 'pg-btn';
  prev.textContent = '← Önceki';
  prev.disabled = page <= 1;
  prev.onclick = () => { state.videosPage--; loadVideos(); window.scrollTo(0, 0); };
  pg.appendChild(prev);

  // Show page numbers around current page
  const range = pageRange(page, totalPages);
  range.forEach(p => {
    if (p === '...') {
      const dots = document.createElement('span');
      dots.textContent = '…';
      dots.style.padding = '0 6px';
      dots.style.color = 'var(--faint)';
      pg.appendChild(dots);
      return;
    }
    const btn = document.createElement('button');
    btn.className = 'pg-btn' + (p === page ? ' active' : '');
    btn.textContent = p;
    btn.onclick = () => { state.videosPage = p; loadVideos(); window.scrollTo(0, 0); };
    pg.appendChild(btn);
  });

  const next = document.createElement('button');
  next.className = 'pg-btn';
  next.textContent = 'Sonraki →';
  next.disabled = page >= totalPages;
  next.onclick = () => { state.videosPage++; loadVideos(); window.scrollTo(0, 0); };
  pg.appendChild(next);
}

function pageRange(current, total) {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const pages = [1];
  if (current > 3) pages.push('...');
  for (let p = Math.max(2, current - 1); p <= Math.min(total - 1, current + 1); p++) {
    pages.push(p);
  }
  if (current < total - 2) pages.push('...');
  pages.push(total);
  return pages;
}

/* ── Stats ───────────────────────────────────────────────── */
async function loadStats() {
  try {
    const res = await fetch('/api/stats');
    const s = await res.json();
    const bar = $('#videos-stats');
    bar.innerHTML = `
      <div class="stat-item"><strong>${s.total_videos}</strong> video</div>
      <div class="stat-item"><strong>${s.transcribed}</strong> transkripti olan</div>
      <div class="stat-item"><strong>${s.total_segments.toLocaleString('tr-TR')}</strong> konuşma segmenti</div>
      <div class="stat-item"><strong>${s.pending}</strong> bekleyen</div>
    `;
  } catch (_) {}
}

/* ── Video Filter ────────────────────────────────────────── */
$('#video-filter').addEventListener('input', e => {
  clearTimeout(state.filterTimer);
  state.filterTimer = setTimeout(() => {
    state.videoFilter = e.target.value.trim();
    state.videosPage = 1;
    loadVideos();
  }, 350);
});

/* ── Utilities ───────────────────────────────────────────── */
function escHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function highlight(text, query) {
  const safe = escHtml(text);
  if (!query) return safe;
  const words = query.trim().split(/\s+/).filter(Boolean);
  let result = safe;
  words.forEach(w => {
    const re = new RegExp(`(${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
    result = result.replace(re, '<mark>$1</mark>');
  });
  return result;
}

/* ─── Claims (Tahmin Takipçisi) ─────────────────────────────── */

const STATUS_LABELS = {
  pending:  { tr: 'Bekliyor',     icon: '⏳' },
  realized: { tr: 'Gerçekleşti',  icon: '✓'  },
  failed:   { tr: 'Yanlış Çıktı', icon: '✗'  },
  partial:  { tr: 'Kısmen',       icon: '◐'  },
};

const claimsState = {
  status: '',
  category: '',
  year: '',
  apiKey: localStorage.getItem('npAdminKey') || '',
};

async function loadClaimsStats() {
  try {
    const res = await fetch('/api/claims/stats');
    const data = await res.json();
    const c = data.counts;
    $('#claims-stats').innerHTML = `
      <div class="cs-card"><span class="cs-num">${c.total}</span><span class="cs-label">Toplam</span></div>
      <div class="cs-card pending"><span class="cs-num">${c.pending || 0}</span><span class="cs-label">⏳ Bekleyen</span></div>
      <div class="cs-card realized"><span class="cs-num">${c.realized || 0}</span><span class="cs-label">✓ Gerçekleşen</span></div>
      <div class="cs-card failed"><span class="cs-num">${c.failed || 0}</span><span class="cs-label">✗ Yanlış</span></div>
      <div class="cs-card partial"><span class="cs-num">${c.partial || 0}</span><span class="cs-label">◐ Kısmen</span></div>
    `;
  } catch (_) {}
}

async function loadClaims() {
  const params = new URLSearchParams();
  if (claimsState.status) params.set('status', claimsState.status);
  if (claimsState.category) params.set('category', claimsState.category);
  if (claimsState.year) params.set('year', claimsState.year);

  try {
    const res = await fetch('/api/claims?' + params.toString());
    const data = await res.json();
    renderClaims(data.claims);
  } catch (_) {}
}

function renderClaims(claims) {
  const list = $('#claims-list');
  const empty = $('#claims-empty');
  list.innerHTML = '';

  if (!claims.length) {
    show(empty);
    return;
  }
  hide(empty);

  claims.forEach(c => list.appendChild(buildClaimCard(c)));
}

function buildClaimCard(c) {
  const card = document.createElement('article');
  card.className = `claim-card ${c.status}`;

  const lbl = STATUS_LABELS[c.status] || STATUS_LABELS.pending;

  const sourceHtml = c.video_id ? `
    <a class="claim-evidence" href="${c.youtube_url}" target="_blank" rel="noopener">
      ${c.thumbnail_url ? `<img class="ce-thumb" src="${escHtml(c.thumbnail_url)}" alt="" loading="lazy">` : ''}
      <div class="ce-meta">
        <div class="ce-title">${escHtml(c.video_title || 'Video')}</div>
        <div class="ce-time">
          ${c.timecode_str ? `<span class="src-tag">${c.timecode_str}</span>` : ''}
          <span class="ce-watch">▶ kaynağı izle</span>
        </div>
      </div>
    </a>` : '';

  const outcomeHtml = (c.outcome_text || c.outcome_date) ? `
    <div class="claim-outcome">
      <strong>Sonuç:</strong> ${escHtml(c.outcome_text || '')}
      ${c.outcome_date ? `<span class="oc-date">· ${formatDate(c.outcome_date)}</span>` : ''}
    </div>` : '';

  card.innerHTML = `
    <button class="claim-edit" type="button" title="Düzenle">✎ Düzenle</button>
    <div class="claim-head">
      <span class="claim-status-badge ${c.status}">${lbl.icon} ${lbl.tr}</span>
      <div class="claim-meta-right">
        ${c.category ? `<span class="claim-category">${escHtml(c.category)}</span>` : ''}
        ${c.claim_date ? `<span class="claim-date">${formatDate(c.claim_date)}</span>` : ''}
      </div>
    </div>
    <h3 class="claim-headline">${escHtml(c.claim_text)}</h3>
    ${sourceHtml}
    ${outcomeHtml}
  `;
  const editBtn = card.querySelector('.claim-edit');
  editBtn.addEventListener('click', e => {
    e.preventDefault();
    e.stopPropagation();
    openClaimModal(c);
  });
  return card;
}

/* ── Status / kategori / yıl filtreleri ─────────────────── */
$$('.status-tab').forEach(btn => {
  btn.addEventListener('click', () => {
    $$('.status-tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    claimsState.status = btn.dataset.status;
    loadClaims();
  });
});
$$('.hunt-chip, .inline-link').forEach(chip => {
  chip.addEventListener('click', () => {
    switchToTab('search');
    $('#search-input').value = chip.dataset.q;
    const transcriptMode = $('input[name="mode"][value="transcript"]');
    if (transcriptMode) transcriptMode.checked = true;
    runSearch();
    setTimeout(() => $('#search-results')?.scrollIntoView({ behavior: 'smooth' }), 200);
  });
});

$('#category-filter').addEventListener('change', e => {
  claimsState.category = e.target.value;
  loadClaims();
});
$('#year-filter').addEventListener('change', e => {
  claimsState.year = e.target.value;
  loadClaims();
});

/* ── Admin modal ─────────────────────────────────────────── */
const modal = $('#admin-modal');

function openClaimModal(claim = null) {
  $('#cf-error').textContent = '';
  $('#cf-id').value         = claim?.id ?? '';
  $('#cf-text').value       = claim?.claim_text ?? '';
  if ($('#cf-quote')) $('#cf-quote').value = claim?.quote_text ?? '';
  $('#cf-video').value      = claim?.video_id ?? '';
  $('#cf-timecode').value   = claim?.timecode != null ? Math.round(claim.timecode) : '';
  $('#cf-date').value       = claim?.claim_date ?? '';
  // ai-taslak-X → X (select dropdown'da bulunsun)
  const cat = (claim?.category ?? '').replace(/^ai-taslak-/, '');
  $('#cf-category').value   = cat;
  $('#cf-status').value     = claim?.status ?? 'pending';
  $('#cf-outcome').value    = claim?.outcome_text ?? '';
  $('#cf-outcome-date').value = claim?.outcome_date ?? '';
  $('#cf-key').value        = claimsState.apiKey;

  $('#modal-title').textContent = claim ? 'İddiayı Düzenle' : 'Yeni İddia';
  $('#cf-delete').style.display = claim ? '' : 'none';
  show(modal);
}

function closeClaimModal() { hide(modal); }

$('#admin-toggle').addEventListener('click', () => openClaimModal(null));
$('#modal-close').addEventListener('click', closeClaimModal);
$('#cf-cancel').addEventListener('click', closeClaimModal);
modal.addEventListener('click', e => {
  if (e.target === modal) closeClaimModal();
});

$('#claim-form').addEventListener('submit', async e => {
  e.preventDefault();
  $('#cf-error').textContent = '';

  const id   = $('#cf-id').value;
  const key  = $('#cf-key').value.trim();
  if (!key) { $('#cf-error').textContent = 'Admin anahtarı gerekli.'; return; }

  const tcRaw = $('#cf-timecode').value;
  const body = {
    claim_text:   $('#cf-text').value.trim(),
    quote_text:   $('#cf-quote').value.trim(),
    video_id:     $('#cf-video').value.trim() || null,
    timecode:     tcRaw === '' ? null : parseFloat(tcRaw),
    claim_date:   $('#cf-date').value,
    category:     $('#cf-category').value,
    status:       $('#cf-status').value,
    outcome_text: $('#cf-outcome').value.trim(),
    outcome_date: $('#cf-outcome-date').value,
  };

  try {
    const url    = id ? `/api/claims/${id}?api_key=${encodeURIComponent(key)}`
                      : `/api/claims?api_key=${encodeURIComponent(key)}`;
    const method = id ? 'PUT' : 'POST';
    const res = await fetch(url, {
      method,
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    claimsState.apiKey = key;
    localStorage.setItem('npAdminKey', key);
    closeClaimModal();
    await loadClaimsStats();
    await loadClaims();
  } catch (err) {
    $('#cf-error').textContent = err.message;
  }
});

$('#cf-delete').addEventListener('click', async () => {
  const id  = $('#cf-id').value;
  const key = $('#cf-key').value.trim();
  if (!id || !key) return;
  if (!confirm('Bu iddiayı silmek istediğine emin misin?')) return;

  try {
    const res = await fetch(`/api/claims/${id}?api_key=${encodeURIComponent(key)}`, {
      method: 'DELETE',
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    closeClaimModal();
    await loadClaimsStats();
    await loadClaims();
  } catch (err) {
    $('#cf-error').textContent = err.message;
  }
});

/* ─── Yol Haritası ───────────────────────────────────────── */
async function loadRoadmap() {
  const target = $('#roadmap-content');
  try {
    const res = await fetch('/api/roadmap');
    const data = await res.json();
    renderRoadmap(data.sections || []);
  } catch (err) {
    target.innerHTML = '<div class="no-results">Yüklenirken hata oluştu.</div>';
  }
}

function renderRoadmap(sections) {
  const target = $('#roadmap-content');
  if (!sections.length) {
    target.innerHTML = `
      <div class="no-results">
        <p>Henüz yol haritası bölümü yok.</p>
        <p class="hint"><code>data/roadmap.json</code> dosyasından düzenleyebilirsin.</p>
      </div>`;
    return;
  }

  target.innerHTML = sections.map((s, i) => {
    const videos = (s.videos || []);
    return `
      <section class="roadmap-section">
        <header class="rm-header">
          <div class="rm-step">${i + 1}</div>
          <div class="rm-meta">
            <h3>${escHtml(s.title)}</h3>
            ${s.description ? `<p class="rs-desc">${escHtml(s.description)}</p>` : ''}
          </div>
        </header>
        ${videos.length
          ? `<div class="roadmap-videos">${videos.map(renderRoadmapVideo).join('')}</div>`
          : '<p class="roadmap-empty">Bu bölüme henüz video eklenmedi.</p>'}
      </section>
    `;
  }).join('');
}

function renderRoadmapVideo(v) {
  if (!v.video_id) {
    return `
      <div class="roadmap-video missing">
        <div class="rv-body">
          <div class="rv-title">Video ID belirtilmemiş</div>
          ${v.note ? `<div class="rv-note">${escHtml(v.note)}</div>` : ''}
        </div>
      </div>`;
  }
  if (!v.title) {
    return `
      <div class="roadmap-video missing">
        <div class="rv-body">
          <div class="rv-title">[${escHtml(v.video_id)}] — Veritabanında yok</div>
          ${v.note ? `<div class="rv-note">${escHtml(v.note)}</div>` : ''}
        </div>
      </div>`;
  }
  return `
    <a class="roadmap-video" href="${v.youtube_url}" target="_blank" rel="noopener">
      <div class="thumb-wrap">
        ${v.thumbnail_url ? `<img src="${escHtml(v.thumbnail_url)}" alt="" loading="lazy">` : ''}
      </div>
      <div class="rv-body">
        <div class="rv-title">${escHtml(v.title)}</div>
        ${v.note ? `<div class="rv-note">${escHtml(v.note)}</div>` : ''}
      </div>
    </a>`;
}

/* ─── Sözlük ─────────────────────────────────────────────── */
let _glossaryItems = [];

async function loadGlossary() {
  try {
    const res = await fetch('/api/glossary');
    const data = await res.json();
    _glossaryItems = data.items || [];
    renderGlossary(_glossaryItems);
  } catch (err) {
    $('#glossary-grid').innerHTML = '<div class="no-results">Yüklenirken hata oluştu.</div>';
  }
}

function renderGlossary(items) {
  const grid = $('#glossary-grid');
  if (!items.length) {
    grid.innerHTML = '<div class="no-results"><p>Sözlükte sonuç yok.</p></div>';
    return;
  }
  // Türkçe alfabetik sıralama
  const sorted = [...items].sort((a, b) => a.term.localeCompare(b.term, 'tr'));
  grid.innerHTML = sorted.map(renderGlossaryCard).join('');

  grid.querySelectorAll('.gc-search-link, .gc-related-chip, .gc-mention-link').forEach(btn => {
    btn.addEventListener('click', e => {
      e.preventDefault();
      switchToTab('search');
      $('#search-input').value = btn.dataset.q;
      $('input[name="mode"][value="transcript"]').checked = true;
      runSearch();
    });
  });
}

function renderGlossaryCard(g) {
  const mc = g.mention_count || 0;
  const vc = g.video_count || 0;
  const searchQ = escHtml(g.search_term || g.term);
  const mentionPill = mc > 0 ? `
    <button class="gc-mention-link" data-q="${searchQ}" title="${mc} segmentte, ${vc} videoda geçiyor">
      <span class="gc-mc-num">${mc}</span>
      <span class="gc-mc-lbl">bahsetme · ${vc} video</span>
    </button>
  ` : '';

  return `
    <article class="glossary-card">
      <header class="gc-head">
        <h3 class="gc-term">${escHtml(g.term)}</h3>
        ${mentionPill}
      </header>
      <p class="gc-def">${escHtml(g.definition)}</p>
      <footer class="gc-actions">
        <button class="gc-search-link" data-q="${searchQ}">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4">
            <circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>
          </svg>
          videolarda ara
        </button>
        ${g.see_also && g.see_also.length ? `
          <div class="gc-related">
            <span class="gc-related-lbl">İlgili:</span>
            ${g.see_also.map(s =>
              `<button class="gc-related-chip" data-q="${escHtml(s)}">${escHtml(s)}</button>`
            ).join('')}
          </div>` : ''}
      </footer>
    </article>
  `;
}

$('#glossary-filter')?.addEventListener('input', e => {
  const q = e.target.value.toLowerCase().trim();
  if (!q) { renderGlossary(_glossaryItems); return; }
  const filtered = _glossaryItems.filter(g =>
    g.term.toLowerCase().includes(q) ||
    g.definition.toLowerCase().includes(q) ||
    (g.see_also || []).some(s => s.toLowerCase().includes(q))
  );
  renderGlossary(filtered);
});
