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

export async function api(path, { method = 'GET', body, token, form } = {}) {
  const headers = {};
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  if (token) headers['X-Attempt-Token'] = token;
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
    if (!code) code = res.status === 413 ? 'FILE_TOO_LARGE' : res.status >= 502 ? 'UPSTREAM' : 'HTTP';
    throw new ApiError(res.status, code, e.message, e.details, retry);
  }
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
    case 'NETWORK': return 'Could not reach the server. Check that it is running and try again.';
    case 'UPSTREAM': return 'The server is not responding right now. Please try again shortly.';
    case 'FILE_REJECTED': return FILE_REASONS[d.reason] || 'That file was rejected.';
    case 'BAD_REQUEST': return 'The request could not be read. Please try again.';
    case 'NOT_FOUND': return 'Not found.';
    case 'PLAYER_NOT_FOUND': return 'No player with that username. Pick your username again.';
    case 'QUIZ_NOT_FOUND': return 'That quiz no longer exists.';
    case 'ATTEMPT_NOT_FOUND': return 'This attempt could not be found, or this browser does not hold its token.';
    case 'QUESTION_NOT_FOUND': return 'That question is not part of this quiz.';
    case 'METHOD_NOT_ALLOWED': return 'That action is not allowed.';
    case 'QUIZ_NOT_READY': return `This quiz is not ready to play (status: ${d.status || 'unknown'}).`;
    case 'ATTEMPT_EXISTS': return 'You already have an attempt for this quiz. Only one attempt per player per quiz is allowed.';
    case 'ATTEMPT_FINISHED': return 'This attempt is already finished.';
    case 'ALREADY_ANSWERED': return 'You already answered this question.';
    case 'HINT_LIMIT_REACHED': return 'You have used all your hints for this quiz.';
    case 'QUESTION_ALREADY_ANSWERED': return 'Hints are not available for an answered question.';
    case 'FILE_TOO_LARGE': return 'That file is too large (limit 10 MB).';
    case 'VALIDATION_ERROR': {
      const f = (d.fields || []).map((x) => `${x.field}: ${x.issue}`).join('; ');
      return f ? `Invalid input (${f}).` : 'Invalid input.';
    }
    case 'INVALID_USERNAME': return USERNAME_ISSUES[d.issue] || 'That username is not valid.';
    case 'RATE_LIMITED':
      if (d.limit === 'attempts') return 'This network has already started the maximum number of attempts for this quiz.';
      return `Too many requests${d.limit ? ` (${d.limit})` : ''}. Try again in ${retryText(err.retryAfter)}.`;
    case 'GENERATION_QUEUE_FULL': return `Too many quizzes are being generated right now. Try again in ${retryText(err.retryAfter)}.`;
    case 'INTERNAL_ERROR': return 'The server hit an unexpected error. Please try again.';
    case 'REQUEST_TIMEOUT': return 'The upload took too long to arrive and was cancelled. Check your connection and try again.';
    case 'AI_UNAVAILABLE': return 'The AI quizmaster is unavailable right now. Please try again later.';
    case 'BUDGET_EXHAUSTED': return 'The AI budget has been reached, so no new AI work can be done.';
    default: return err.message || `Request failed (HTTP ${err.status}).`;
  }
}

// Attempt tokens: localStorage key per attempt id. Value also records owner + quiz so we can offer resume.
const PREFIX = 'qm_attempt:';
export function saveAttempt(id, token, username, quizId) {
  localStorage.setItem(PREFIX + id, JSON.stringify({ token, username, quiz_id: quizId }));
}
export function getToken(id) {
  try {
    return JSON.parse(localStorage.getItem(PREFIX + id))?.token || null;
  } catch {
    return null;
  }
}
export function findAttempt(username, quizId) {
  for (let i = 0; i < localStorage.length; i++) {
    const k = localStorage.key(i);
    if (!k.startsWith(PREFIX)) continue;
    try {
      const v = JSON.parse(localStorage.getItem(k));
      if (v.username === username && v.quiz_id === quizId) return k.slice(PREFIX.length);
    } catch {
      /* ignore bad entry */
    }
  }
  return null;
}

export function locationText(loc) {
  if (!loc) return '';
  if (loc.type === 'page') return `page ${loc.page}`;
  if (loc.type === 'lines') return loc.start === loc.end ? `line ${loc.start}` : `lines ${loc.start}-${loc.end}`;
  return '';
}
