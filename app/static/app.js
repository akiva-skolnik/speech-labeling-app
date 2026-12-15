const cardsEl = document.getElementById('cards');
const saveBtnGlobal = document.getElementById('saveItem');
const nextBtn = document.getElementById('nextItem');
const shareBtn = document.getElementById('shareItem');
const statsEl = document.getElementById('stats');

const statusEl = document.getElementById('status');

const state = {
  // ?offset=N starts N items into the queue (0-based); the jump box changes it later.
  offset: Math.max(0, parseInt(new URLSearchParams(window.location.search).get('offset') || '0', 10) || 0),
  limit: 1,
  loading: false,
  currentSave: null,
  currentItem: null,
  currentAudio: null,
  fixedFile: null,
  retry: false,
};

saveBtnGlobal.disabled = true;
nextBtn.disabled = true;
shareBtn.disabled = true;

// ---- Who is labeling: asked once per device, sent with every request (no auth). ----
const NAME_KEY = 'labelerName';
let labelerName = '';
try { labelerName = (localStorage.getItem(NAME_KEY) || '').trim(); } catch (e) {}

function api(url, opts = {}) {
  const headers = Object.assign({}, opts.headers || {}, { 'X-Labeler': encodeURIComponent(labelerName) });
  return fetch(url, Object.assign({}, opts, { headers }));
}

function showName() {
  document.getElementById('whoName').textContent = labelerName;
  document.getElementById('whoami').hidden = !labelerName;
}

function askName(onDone) {
  const overlay = document.getElementById('nameOverlay');
  const form = document.getElementById('nameForm');
  const input = document.getElementById('nameInput');
  input.value = labelerName;
  overlay.hidden = false;
  input.focus();
  form.onsubmit = (event) => {
    event.preventDefault();
    const val = input.value.trim();
    if (val.length < 2) { input.focus(); return; }
    labelerName = val;
    try { localStorage.setItem(NAME_KEY, val); } catch (e) {}
    overlay.hidden = true;
    showName();
    if (onDone) onDone();
  };
}

document.getElementById('changeName').addEventListener('click', () => askName());

// ---- Review mode (?review=1, optional &since=2026-12-02T04:00&until=...): go over existing labels. ----
const pageParams = new URLSearchParams(window.location.search);
const REVIEW = pageParams.has('review');
const reviewBase = REVIEW
  ? `&mode=review&since=${encodeURIComponent(pageParams.get('since') || '')}&until=${encodeURIComponent(pageParams.get('until') || '')}`
  : '';

// ---- Chat filter (?chat=<jid>, remembered per device): only clips from one WhatsApp chat. ----
let chatFilter = pageParams.get('chat');
if (chatFilter === null) {
  try { chatFilter = localStorage.getItem('chatFilter') || ''; } catch (e) { chatFilter = ''; }
}
// ---- Source filter (?src=<folder>, remembered per device): e.g. phone_1 = recordings from her phone's keyboard. ----
let srcFilter = pageParams.get('src');
if (srcFilter === null) {
  try { srcFilter = localStorage.getItem('srcFilter') || ''; } catch (e) { srcFilter = ''; }
}
function queryExtra() {
  return reviewBase + (chatFilter ? `&chat=${encodeURIComponent(chatFilter)}` : '') +
    (srcFilter ? `&src=${encodeURIComponent(srcFilter)}` : '');
}

// Friendly names for queue folders and for the app a phone recording came from.
const SRC_NAMES = { phone_1: 'מהמקלדת בטלפון' };
const APP_NAMES = {
  'com.whatsapp': 'וואטסאפ', 'com.google.android.apps.youtube.music': 'YouTube Music',
  'com.google.android.youtube': 'YouTube', 'com.google.android.apps.maps': 'מפות',
  'com.google.android.googlequicksearchbox': 'חיפוש גוגל', 'test': 'בדיקה באפליקציה',
};
function sourceText(source, chat) {
  if (!source) return '';
  const app = source.replace(/^keyboard:/, '').replace(/:empty$/, '');
  return `🎤 הוקלט במקלדת · ${APP_NAMES[app] || app}` + (chat ? ` · אל ${chat}` : '') + (source.endsWith(':empty') ? ' · המודל לא שמע מילים' : '');
}

const srcSelect = document.getElementById('srcSelect');
async function loadSources() {
  try {
    const res = await api('api/sources');
    if (!res.ok) return;
    const sources = await res.json();
    if (sources.length < 2 || REVIEW) return;
    srcSelect.innerHTML = '';
    srcSelect.add(new Option('כל המקורות', ''));
    for (const s of sources) {
      if (s.unlabeled > 0 || s.name === srcFilter) srcSelect.add(new Option(`${SRC_NAMES[s.name] || s.name} (${s.unlabeled})`, s.name));
    }
    srcSelect.value = srcFilter;
    document.getElementById('srcFilter').hidden = false;
  } catch (e) {}
}
srcSelect.addEventListener('change', () => {
  srcFilter = srcSelect.value;
  try { localStorage.setItem('srcFilter', srcFilter); } catch (e) {}
  const url = new URL(window.location.href);
  if (srcFilter) url.searchParams.set('src', srcFilter); else url.searchParams.delete('src');
  url.searchParams.delete('offset');
  window.history.replaceState(null, '', url);
  if (state.fixedFile) clearFileParam();
  state.offset = 0;
  cardsEl.innerHTML = '';
  fetchItems();
});

const chatSelect = document.getElementById('chatSelect');
async function loadChats() {
  try {
    const res = await api('api/chats');
    if (!res.ok) return;
    const chats = await res.json();
    if (!chats.length) return;
    chatSelect.innerHTML = '';
    const all = new Option('כל הצ׳אטים', '');
    chatSelect.add(all);
    // Only chats with something left in this mode; the chosen chat stays even at 0 so the page can say it's done.
    const shown = chats.filter((c) => (REVIEW ? c.to_review : c.unlabeled) > 0 || c.jid === chatFilter);
    for (const c of shown) {
      const n = REVIEW ? c.to_review : c.unlabeled;
      chatSelect.add(new Option(`${c.name} (${n})`, c.jid));
    }
    if (chatFilter && !shown.some((c) => c.jid === chatFilter)) {
      chatSelect.add(new Option('צ׳אט שנבחר (0)', chatFilter));
    }
    chatSelect.value = chatFilter;
    document.getElementById('chatFilter').hidden = false;
  } catch (e) {}
}
chatSelect.addEventListener('change', () => {
  chatFilter = chatSelect.value;
  try { localStorage.setItem('chatFilter', chatFilter); } catch (e) {}
  const url = new URL(window.location.href);
  if (chatFilter) url.searchParams.set('chat', chatFilter); else url.searchParams.delete('chat');
  url.searchParams.delete('offset');
  window.history.replaceState(null, '', url);
  if (state.fixedFile) clearFileParam();
  state.offset = 0;
  cardsEl.innerHTML = '';
  fetchItems();
});
if (REVIEW) document.getElementById('reviewBanner').hidden = false;

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.style.color = isError ? '#b00' : '#6b7280';
}

function encodePath(path) {
  const clean = (path || '').replace(/\\/g, '/');
  return clean.split('/').map(encodeURIComponent).join('/');
}

function hasEdits(item) {
  return Boolean(
    (item.fix_text && item.fix_text.trim()) ||
    (item.notes && item.notes.trim()) ||
    item.not_her ||
    item.skip
  );
}

function getFileParam() {
  const params = new URLSearchParams(window.location.search);
  const val = params.get('file');
  return val ? val.replace(/\\/g, '/') : null;
}

function setFileParam(file) {
  const url = new URL(window.location.href);
  url.searchParams.set('file', file);
  history.replaceState(null, '', url.toString());
  state.fixedFile = file;
}

function clearFileParam() {
  const url = new URL(window.location.href);
  url.searchParams.delete('file');
  history.replaceState(null, '', url.toString());
  state.fixedFile = null;
}

// Each clip the queue shows gets its own browser-history entry (?file=…), so the Back button returns to the
// previous clip (loaded with its saved label, to fix it); saving or "next" continues the queue.
function pushHistory(file) {
  if (getFileParam() === file) return;
  const url = new URL(window.location.href);
  url.searchParams.set('file', file);
  history.pushState({ file }, '', url.toString());
}

window.addEventListener('popstate', () => {
  const f = getFileParam();
  if (f) {
    state.fixedFile = f;
    fetchItemByFile(f);
  } else {
    state.fixedFile = null;
    fetchItems();
  }
});

function buildShareUrl(file) {
  const url = new URL(window.location.href);
  url.searchParams.set('file', file);
  return url.toString();
}

async function fetchItemByFile(file) {
  if (state.loading) return;
  state.loading = true;
  setStatus('טוען...');
  try {
    const res = await api(`api/item?file=${encodeURIComponent(file)}`);
    if (!res.ok) throw new Error('Failed to load');
    const item = await res.json();
    cardsEl.innerHTML = '';
    renderItem(item);
    setStatus('');
    saveBtnGlobal.disabled = false;
    nextBtn.disabled = false;
    shareBtn.disabled = false;
  } catch (e) {
    setStatus('שגיאה בטעינה', true);
    saveBtnGlobal.disabled = true;
    nextBtn.disabled = true;
    shareBtn.disabled = true;
  } finally {
    state.loading = false;
  }
}

async function fetchItems() {
  if (state.loading) return;
  state.loading = true;
  setStatus('טוען...');
  try {
    const res = await api(`api/items?only_unlabeled=true&limit=${state.limit}&offset=${state.offset}${queryExtra()}`);
    if (!res.ok) throw new Error('Failed to load');
    const items = await res.json();
    if (!items.length) {
      if (state.offset > 0) {
        state.offset = 0;
        state.retry = true;
      } else {
        setStatus('אין עוד הקלטות');
        saveBtnGlobal.disabled = true;
        nextBtn.disabled = true;
        shareBtn.disabled = true;
        state.currentSave = null;
        state.currentAudio = null;
      }
    } else {
      cardsEl.innerHTML = '';
      items.forEach(renderItem);
      pushHistory(items[0].file);
      setStatus('');
      refreshStats();
      saveBtnGlobal.disabled = false;
      nextBtn.disabled = false;
      shareBtn.disabled = false;
    }
  } catch (e) {
    setStatus('שגיאה בטעינה', true);
  } finally {
    state.loading = false;
    if (state.retry) {
      state.retry = false;
      fetchItems();
    }
  }
}

// The speaker's name and gender come from the config (/api/config), loaded before the first item.
const speaker = { name: 'הדובר', gender: 'f' };
const said = () => (speaker.gender === 'm' ? 'אמר' : 'אמרה');
async function loadConfig() {
  try {
    const res = await api('api/config');
    if (res.ok) {
      const c = await res.json();
      if (c.display_name) speaker.name = c.display_name;
      if (c.gender) speaker.gender = c.gender;
    }
  } catch (e) {}
  document.title = `תמלול ל${speaker.name}`;
  const t = document.getElementById('pageTitle');
  if (t) t.textContent = `עוזרים לתמלל את ${speaker.name}`;
}

// WhatsApp info from wa_meta: who sent it, in which chat, and the messages before it.
// The backup is from the speaker's phone, so "sent" means it was recorded on that phone.
function renderWaMeta(wa, duration) {
  if (!wa) return null;
  const box = document.createElement('div');
  box.className = 'wa-meta';
  const line = document.createElement('div');
  // her_forward: the speaker's note, forwarded as an audio file by someone else
  const sent = wa.direction === 'sent' || wa.direction === 'her_forward';
  const who = wa.direction === 'her_forward'
    ? `${speaker.name} (הועבר ע"י ${wa.sender_name || wa.sender_phone || 'לא ידוע'})`
    : sent ? `נשלח מ${speaker.name}` : `התקבל מ־${wa.sender_name || wa.sender_phone || 'לא ידוע'}`;
  const where = wa.chat_type === 'group' ? `בקבוצה "${wa.chat_name}"` :
    wa.chat_type === 'newsletter' ? 'בערוץ' : (sent ? `אל ${wa.chat_name}` : '');
  const parts = [`${sent ? '📤' : '📥'} ${who}`, where, wa.wa_time,
    duration ? `${Number(duration).toFixed(1)} ש׳` : '', wa.forwarded ? '↪️ הועבר' : ''];
  line.textContent = parts.filter(Boolean).join(' · ');
  if (!sent) line.className = 'wa-received';
  box.appendChild(line);
  if (wa.reply_to_text) {
    const q = document.createElement('div');
    q.className = 'wa-quote';
    q.textContent = `בתגובה ל: ${wa.reply_to_text}`;
    box.appendChild(q);
  }
  // context: JSON list of the other side's previous messages (texts and voice notes)
  let ctx = [];
  try { ctx = wa.context ? JSON.parse(wa.context) : []; } catch (e) { ctx = []; }
  if (ctx.length) {
    const d = document.createElement('details');
    const s = document.createElement('summary');
    s.textContent = `מה שלחו לה לפני (${ctx.length})`;
    const list = document.createElement('div');
    list.className = 'wa-context';
    for (const e of ctx) {
      const row = document.createElement('div');
      row.className = 'wa-ctx-row';
      const head = document.createElement('span');
      head.className = 'wa-ctx-who';
      head.textContent = `${e.who} ${e.t}: `;
      row.appendChild(head);
      if (e.text !== undefined) {
        row.appendChild(document.createTextNode(e.text));
      } else if (e.audio) {
        const a = document.createElement('audio');
        a.controls = true;
        a.preload = 'none';
        a.className = 'wa-ctx-audio';
        a.src = `api/audio/${encodePath(e.audio)}`;
        row.appendChild(a);
      } else {
        row.appendChild(document.createTextNode(
          `🎤 הודעה קולית${e.dur ? ` (${e.dur} ש׳)` : ''} – ${e.wa_file} (אין קובץ)`));
      }
      list.appendChild(row);
    }
    d.appendChild(s);
    d.appendChild(list);
    box.appendChild(d);
  }
  return box;
}

function renderItem(item) {
  const card = document.createElement('div');
  card.className = 'card';

  const fileEl = document.createElement('div');
  fileEl.className = 'file';
  fileEl.textContent = item.file || '';

  const audio = document.createElement('audio');
  audio.controls = true;
  audio.className = 'audio';
  audio.src = `api/audio/${encodePath(item.file)}`;
  state.currentAudio = audio;

  const meta = document.createElement('div');
  meta.className = 'meta';
  if (item.labeler || item.updated_at) {
    const when = (item.updated_at || '').replace('T', ' ').slice(0, 16);
    meta.textContent = `תומלל ע"י ${item.labeler || 'לא ידוע'}${when ? ' · ' + when : ''}` +
      (item.reviewed_by ? ` · נבדק ע"י ${item.reviewed_by}` : '');
  }

  const waEl = renderWaMeta(item.wa, item.duration);
  if (item.source) {
    const srcEl = document.createElement('div');
    srcEl.className = 'meta';
    srcEl.textContent = sourceText(item.source, item.chat);
    meta.appendChild(srcEl);
  }

  const fixLabel = document.createElement('div');
  fixLabel.className = 'label';
  fixLabel.textContent = `מה ${speaker.name} ${said()}:`;

  const fixText = document.createElement('textarea');
  fixText.placeholder = 'כתבו כאן את התמלול המדויק...';
  const prefilled = !item.fix_text && item.suggestion ? item.suggestion : null;
  fixText.value = item.fix_text || prefilled || '';

  const autoBadge = document.createElement('div');
  autoBadge.className = 'auto-badge';
  autoBadge.textContent = 'טקסט שנוצר אוטומטית – יכול להיות שגוי, אנא תקנו';
  const clearBtn = document.createElement('button');
  clearBtn.type = 'button';
  clearBtn.className = 'clear-btn';
  clearBtn.textContent = 'נקה';
  clearBtn.addEventListener('click', () => {
    fixText.value = '';
    updateBadge();
    fixText.focus();
  });
  function updateBadge() {
    autoBadge.style.display = prefilled && fixText.value === prefilled ? '' : 'none';
  }
  fixText.addEventListener('input', updateBadge);
  updateBadge();

  const notesLabel = document.createElement('div');
  notesLabel.className = 'label';
  notesLabel.textContent = 'הערות (אופציונלי):';

  const notes = document.createElement('input');
  notes.type = 'text';
  notes.placeholder = 'למשל: רעש ברקע, לא ברור...';
  notes.value = item.notes || '';

  const checks = document.createElement('div');
  checks.className = 'checks';

  const notHerWrap = document.createElement('label');
  const notHer = document.createElement('input');
  notHer.type = 'checkbox';
  notHer.checked = Boolean(item.not_her);
  notHerWrap.appendChild(notHer);
  notHerWrap.append(` לא ${speaker.name}`);

  const skipWrap = document.createElement('label');
  const skip = document.createElement('input');
  skip.type = 'checkbox';
  skip.checked = Boolean(item.skip);
  skipWrap.appendChild(skip);
  skipWrap.append('לא הבנתי ');

  checks.appendChild(notHerWrap);
  checks.appendChild(skipWrap);

  const localItem = {
    file: item.file,
    fix_text: item.fix_text || '',
    notes: item.notes || '',
    not_her: Boolean(item.not_her),
    skip: Boolean(item.skip),
  };

  async function save(auto = false) {
    localItem.fix_text = fixText.value;
    // Checkbox auto-saves must not store an untouched machine suggestion as a human label.
    if (auto && prefilled && fixText.value === prefilled) localItem.fix_text = '';
    localItem.notes = notes.value;
    localItem.not_her = notHer.checked;
    localItem.skip = skip.checked;

    if (!hasEdits(localItem)) {
      if (!auto) setStatus('אין מה לשמור', true);
      return;
    }

    saveBtnGlobal.disabled = true;
    try {
      const res = await api('api/labels', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rows: [localItem], labeler: labelerName, review: REVIEW }),
      });
      if (res.status === 400) {
        // Server requires a name (e.g. it was cleared): ask again, then retry the save.
        askName(() => save(auto));
        return;
      }
      if (!res.ok) throw new Error('save failed');
      setStatus('נשמר');
      // The saved item drops out of the unlabeled list, so the same offset now
      // points at the following item; keep it so skipped items are not revisited.
      if (state.fixedFile) {
        clearFileParam();
      }
      cardsEl.innerHTML = '';
      fetchItems();
    } catch (e) {
      setStatus('שגיאה בשמירה', true);
    } finally {
      saveBtnGlobal.disabled = false;
    }
  }

  notHer.addEventListener('change', () => save(true));
  skip.addEventListener('change', () => save(true));

  card.appendChild(fileEl);
  if (meta.textContent) card.appendChild(meta);
  card.appendChild(audio);
  if (waEl) card.appendChild(waEl);
  card.appendChild(fixLabel);
  card.appendChild(fixText);
  if (REVIEW && item.suggestion && item.fix_text) {
    // In review the label is already in the box; show the model's text next to it for comparison.
    const ref = document.createElement('div');
    ref.className = 'ref-suggestion';
    ref.textContent = `המודל שמע: ${item.suggestion}`;
    card.appendChild(ref);
  }
  card.appendChild(autoBadge);
  card.appendChild(clearBtn);
  card.appendChild(notesLabel);
  card.appendChild(notes);
  card.appendChild(checks);
  cardsEl.appendChild(card);
  state.currentSave = () => save(false);
  state.currentItem = item;
}

saveBtnGlobal.addEventListener('click', () => {
  if (state.currentSave) {
    state.currentSave();
  } else {
    setStatus('אין פריט פעיל', true);
  }
});

nextBtn.addEventListener('click', () => {
  if (state.fixedFile) {
    clearFileParam();
    state.offset = 0;
    fetchItems();
    return;
  }
  state.offset += state.limit;
  fetchItems();
});

// Jump box: go to item #N of the current queue (1-based in the UI, offset is 0-based).
const jumpInput = document.getElementById('jumpTo');
document.getElementById('jumpForm').addEventListener('submit', (e) => {
  e.preventDefault();
  const n = parseInt(jumpInput.value, 10);
  if (!(n >= 1)) return;
  if (state.fixedFile) clearFileParam();
  state.offset = n - 1;
  fetchItems();
});

async function refreshStats() {
  try {
    const res = await api(`api/stats?x=1${queryExtra()}`);
    if (!res.ok) return;
    const s = await res.json();
    statsEl.textContent = `נשארו ${s.remaining} מתוך ${s.total} · מוצג #${state.offset + 1}`;
    jumpInput.max = Math.max(1, s.remaining);
  } catch (e) {}
}

shareBtn.addEventListener('click', async () => {
  if (!state.currentItem || !state.currentItem.file) {
    setStatus('אין פריט פעיל', true);
    return;
  }
  const url = buildShareUrl(state.currentItem.file);
  try {
    await navigator.clipboard.writeText(url);
    setStatus('הקישור הועתק');
    setFileParam(state.currentItem.file);
  } catch (e) {
    window.prompt('העתיקו את הקישור:', url);
    setFileParam(state.currentItem.file);
  }
});

window.addEventListener('keydown', (event) => {
  if ((event.code !== 'Space' && event.key !== ' ') || event.repeat) return;
  const target = event.target;
  if (target instanceof HTMLTextAreaElement ||
      (target instanceof HTMLInputElement &&
       ['email', 'number', 'password', 'search', 'tel', 'text', 'url'].includes(target.type)) ||
      target instanceof HTMLElement && target.isContentEditable) return;
  if (!state.currentAudio) return;

  event.preventDefault();
  if (state.currentAudio.paused) {
    state.currentAudio.play().catch(() => {});
  } else {
    state.currentAudio.pause();
  }
});

async function start() {
  await loadConfig();
  loadChats();
  loadSources();
  state.fixedFile = getFileParam();
  if (state.fixedFile) {
    fetchItemByFile(state.fixedFile);
  } else {
    fetchItems();
  }
}

if (labelerName) {
  showName();
  start();
} else {
  askName(start);
}
