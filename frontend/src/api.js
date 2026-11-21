// All server calls. The API base comes from build config; the default is same-origin /api via the nginx proxy.
const BASE = import.meta.env.VITE_API_BASE || '/api';

export class ApiError extends Error {
  constructor(status, code, message, details, retryAfter) {
    super(message || code);
    this.status = status;
    this.code = code;
    this.details = details || {};
    this.retryAfter = retryAfter;
  }
}

export async function api(path, { method = 'GET', body, token, form, editKey, player } = {}) {
  const headers = {};
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  if (token) headers['X-Attempt-Token'] = token;
  if (editKey) headers['X-Edit-Key'] = editKey;
  const playerKey = player && getPlayerKey(player);
  if (playerKey) headers['X-Player-Key'] = playerKey;
  let res;
  try {
    res = await fetch(BASE + path, { method, headers, body: payload });
  } catch {
    throw new ApiError(0, 'NETWORK', '');
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    /* non-JSON body (e.g. proxy error page) */
  }
  if (!res.ok) {
    const e = (data && data.error) || {};
    const retry = Number(res.headers.get('Retry-After')) || e.details?.retry_after_seconds;
    let code = e.code;
    if (!code) code = res.status === 413 ? 'FILE_TOO_LARGE' : res.status >= 500 ? 'UPSTREAM' : 'HTTP';
    throw new ApiError(res.status, code, e.message, e.details, retry);
  }
  if (path === '/players' && method === 'POST' && data?.player_key) savePlayerKey(data.username, data.player_key);
  return data;
}

function retryText(sec) {
  if (!sec) return 'a little while';
  if (sec < 90) return `${sec} seconds`;
  if (sec < 5400) return `${Math.ceil(sec / 60)} minutes`;
  return `${Math.ceil(sec / 3600)} hours`;
}

const USERNAME_ISSUES = {
  too_short: 'Username must be at least 3 characters.',
  too_long: 'Username must be at most 20 characters.',
  bad_characters: 'Username may only use letters a-z, digits, underscore (_) and hyphen (-).',
};

const FILE_REASONS = {
  bad_content: "The file's contents don't match its extension (is it really a PDF or text file?).",
  empty: 'The file is empty.',
  bad_extension: 'Only PDF and TXT files are supported.',
};

// Human message for every error code in docs/api.md.
export function errorText(err) {
  if (!(err instanceof ApiError)) return 'Something went wrong. Please try again.';
  const d = err.details;
  switch (err.code) {
    case 'NETWORK':
    case 'UPSTREAM': return 'Refreshing…'; // the server is restarting or briefly away; live views retry on their own
    case 'HTTP': return 'That didn’t go through. Please try again.';
    case 'FILE_REJECTED': return FILE_REASONS[d.reason] || 'That file was rejected.';
    case 'BAD_REQUEST': return 'That didn’t go through. Please try again.';
    case 'NOT_FOUND': return 'We couldn’t find that.';
    case 'USERNAME_TAKEN': return 'That username belongs to another player. Pick a different one.';
    case 'PLAYER_NOT_FOUND': return 'We don’t know that name yet. Pick your username again.';
    case 'QUIZ_NOT_FOUND': return 'That quiz no longer exists.';
    case 'ATTEMPT_NOT_FOUND': return 'This game was played in another browser, so it can only be opened there.';
    case 'QUESTION_NOT_FOUND':
      return d.reason === 'superseded'
        ? 'That question was just replaced by another edit. The list has been reloaded.'
        : 'That question isn’t in this quiz any more.';
    case 'INVALID_QUESTION': return 'Almost there. Fix the points shown below and save again.';
    case 'METHOD_NOT_ALLOWED': return 'That isn’t possible here.';
    case 'QUIZ_NOT_READY': return 'This quiz isn’t ready yet. Check back in a moment.';
    case 'QUIZ_BUSY':
      return d.status === 'regenerating'
        ? 'New questions are on the way. Try again when they’re ready.'
        : 'Another edit on this quiz is in progress. Try again in a moment.';
    case 'ATTEMPT_FINISHED': return 'This attempt is already finished.';
    case 'ALREADY_ANSWERED': return 'You already answered this question.';
    case 'HINT_LIMIT_REACHED': return 'You have used all your hints for this quiz.';
    case 'QUESTION_ALREADY_ANSWERED': return 'Hints are not available for an answered question.';
    case 'FILE_TOO_LARGE': return 'That file is too big. Try a smaller one (up to 50 MB).';
    case 'VALIDATION_ERROR': {
      return 'Something in that form needs a second look. Please check it and try again.';
    }
    case 'INVALID_USERNAME': return USERNAME_ISSUES[d.issue] || 'That username is not valid.';
    case 'RATE_LIMITED':
      if (d.limit === 'regenerations') return `Too many regenerations for this quiz. Try again in ${retryText(err.retryAfter)}.`;
      if (d.limit === 'uploads') return `You've made a lot of quizzes in the last hour. Try again in ${retryText(err.retryAfter)}.`;
      if (d.limit === 'uploads_daily') return 'You’ve reached today’s limit for new quizzes. Try again tomorrow.';
      if (d.limit === 'regenerations_daily') return 'You’ve reached today’s limit for regenerating. Try again tomorrow.';
      if (d.limit === 'ai_jobs') return `The quizmaster is very busy right now. Try again in ${retryText(err.retryAfter)}.`;
      return `Lots going on right now. Try again in ${retryText(err.retryAfter)}.`;
    case 'GENERATION_QUEUE_FULL': return `The quizmaster is busy with other quizzes. Try again in ${retryText(err.retryAfter)}.`;
    case 'TOO_MANY_IN_PROGRESS': return 'Your last quiz is still being made. You can upload the next one when it’s ready.';
    case 'DUPLICATE_DOCUMENT': return 'This document is already in the library.';
    case 'QUIZ_NOT_RETRYABLE':
      return d.reason === 'file_missing' || d.failure_code === 'file_missing'
        ? 'Please upload the file again to try once more.'
        : 'A retry won’t help with this file. Try a different one.';
    case 'INTERNAL_ERROR': return 'That didn’t go through. Please try again.';
    case 'REQUEST_TIMEOUT': return 'The upload was taking too long. Check your connection and try again.';
    case 'AI_UNAVAILABLE': return 'The quizmaster is taking a break. Try again in a little while.';
    case 'BUDGET_EXHAUSTED':
      return d.scope === 'daily'
        ? 'The quizmaster is done for today. Try again tomorrow.'
        : 'New quizzes are paused for now. Every quiz in the library can still be played.';
    default: return 'That didn’t go through. Please try again.';
  }
}

// Player keys: the browser that claims a username keeps its secret key (no passwords), one per name, so a
// player can switch between their own names here; nobody else can play as them. Kept on sign-out.
const PK = 'qm_player_key:';
export const getPlayerKey = (name) => { try { return localStorage.getItem(PK + String(name).trim().toLowerCase()); } catch { return null; } };
export const savePlayerKey = (name, key) => { try { localStorage.setItem(PK + String(name).trim().toLowerCase(), key); } catch { /* ignore */ } };

// Edit keys (quiz owner): kept per quiz id together with the username that uploaded it, so another name signed
// in on the same browser is not the owner. Lost with browser data; the server cannot recover it.
const currentUser = () => { try { return (localStorage.getItem('qm_username') || '').trim().toLowerCase(); } catch { return ''; } };
export const saveEditKey = (quizId, key) =>
  localStorage.setItem('qm_editkey:' + quizId, JSON.stringify({ key, owner: currentUser() }));
function readEditKey(raw) {
  try { const v = JSON.parse(raw); if (v && typeof v.key === 'string') return v; } catch { /* a key saved before owners were recorded */ }
  return raw ? { key: raw, owner: '' } : null;
}
// Keys saved before owners were recorded get the quiz's uploader name, taken from the server's quiz list.
export function tagEditKeys(quizzes) {
  for (const q of quizzes || []) {
    const raw = localStorage.getItem('qm_editkey:' + q.id);
    const v = readEditKey(raw);
    if (v && !v.owner && q.owner_username)
      localStorage.setItem('qm_editkey:' + q.id, JSON.stringify({ key: v.key, owner: q.owner_username.toLowerCase() }));
  }
}
export const getEditKey = (quizId) => {
  const v = readEditKey(localStorage.getItem('qm_editkey:' + quizId));
  return v && (!v.owner || v.owner === currentUser()) ? v.key : null;
};

// localStorage records no upload time, so "newest 50" means the last 50 entries found. Only the signed-in name's quizzes.
export function ownedQuizKeys() {
  const out = [];
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i);
    if (!k.startsWith('qm_editkey:')) continue;
    const key = getEditKey(k.slice(11));
    if (key) out.push({ quiz_id: k.slice(11), edit_key: key });
  }
  return out.slice(-50);
}

const REGEN_ERRORS = {
  scanned: 'the PDF has no text layer', encrypted: 'the PDF is password-protected', corrupt: 'the file could not be parsed',
  empty: 'no usable text', too_short: 'the document has too little text', duplicate: 'the same document is already in the library',
  too_many_pages: 'too many pages', too_few_questions: 'fewer than 5 valid questions could be made',
  ai_unavailable: 'the AI was unavailable', budget_exhausted: 'the AI budget was reached', interrupted: 'the server restarted',
  internal_error: 'an unexpected server error',
};
export const regenErrorText = (code) => REGEN_ERRORS[code] || code;

// Attempt tokens: localStorage key per attempt id. Value also records owner + quiz so we can offer resume.
const PREFIX = 'qm_attempt:';
export function saveAttempt(id, token, username, quizId) {
  localStorage.setItem(PREFIX + id, JSON.stringify({ token, username, quiz_id: quizId, t: Date.now() }));
}
export function markDone(id) {
  try {
    const v = JSON.parse(localStorage.getItem(PREFIX + id));
    if (v) localStorage.setItem(PREFIX + id, JSON.stringify({ ...v, done: true }));
  } catch {
    /* ignore */
  }
}
export function getToken(id) {
  try {
    return JSON.parse(localStorage.getItem(PREFIX + id))?.token || null;
  } catch {
    return null;
  }
}
// Newest stored attempt of this user on this quiz that is not known to be finished.
export function findAttempt(username, quizId) {
  let best = null;
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i);
    if (!k.startsWith(PREFIX)) continue;
    try {
      const v = JSON.parse(localStorage.getItem(k));
      if (v.username === username && v.quiz_id === quizId && !v.done && (!best || (v.t || 0) > best.t)) best = { id: k.slice(PREFIX.length), t: v.t || 0 };
    } catch {
      /* ignore bad entry */
    }
  }
  return best?.id || null;
}

export function locationText(loc) {
  if (!loc) return '';
  if (loc.type === 'page') return `page ${loc.page}`;
  if (loc.type === 'lines') return loc.start === loc.end ? `line ${loc.start}` : `lines ${loc.start}-${loc.end}`;
  return '';
}
