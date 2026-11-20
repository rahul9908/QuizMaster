import { useEffect, useRef, useState } from 'react';
import { api, findAttempt, getEditKey, regenErrorText, saveAttempt, saveEditKey } from './api.js';
import { Err, NotFound } from './App.jsx';

export default function Library({ user, health, onPlay, onEdit, onBoard }) {
  const [quizzes, setQuizzes] = useState(null);
  const [err, setErr] = useState(null);
  const [starting, setStarting] = useState(null); // quiz id whose start panel is open

  async function load() {
    try {
      const d = await api('/quizzes');
      setQuizzes(d.quizzes);
      setErr(null);
    } catch (e) {
      setErr(e);
    }
  }

  useEffect(() => {
    load();
  }, []);

  // Poll every 2 s while anything is still processing (one list request covers all of them).
  const anyProcessing = quizzes?.some((q) => q.status === 'processing' || q.regenerating);
  useEffect(() => {
    if (!anyProcessing) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [anyProcessing]);

  return (
    <>
      <HowItWorks />
      <Upload onUploaded={load} health={health} />
      <section>
        <h2>Library</h2>
        <Err error={err} />
        {!quizzes && !err && <p>Loading...</p>}
        {quizzes && quizzes.length === 0 && <p>No quizzes yet. Upload a PDF or TXT file above to make the first one.</p>}
        <ul className="quizzes">
          {quizzes?.map((q) => (
            <li key={q.id} className="card">
              <h3>{q.title}</h3>
              <p className="meta">
                {q.source_filename} ({q.source_type.toUpperCase()}) - {new Date(q.created_at).toLocaleString()}
              </p>
              {q.status === 'processing' && <p className="status" aria-live="polite">Processing: the quizmaster is writing questions...</p>}
              {q.status === 'failed' && <Failed quiz={q} user={user} onRetried={load} />}
              {q.status === 'ready' && (
                <>
                  <p className="status ready">
                    Ready: {q.question_count} questions{q.ai_mode === 'stub' && ' (demo mode)'}
                    {q.version > 1 && ` (version ${q.version})`}
                  </p>
                  {q.regenerating && <p className="notice" aria-live="polite">Regenerating... the current version stays playable.</p>}
                  {q.last_regen_error && (
                    <p className="error">Last regeneration failed: {regenErrorText(q.last_regen_error)}. The previous version is still live.</p>
                  )}
                  <Cost id={q.id} />
                  {starting === q.id ? (
                    <Start quiz={q} user={user} onPlay={onPlay} onCancel={() => setStarting(null)} />
                  ) : (
                    <p>
                      <PlayButton quiz={q} user={user} onPlay={onPlay} onStart={() => setStarting(q.id)} />{' '}
                      <button type="button" onClick={() => onBoard(q.id)}>Leaderboard</button>
                      {' '}<CopyLink id={q.id} />
                      {getEditKey(q.id) && <>{' '}<button type="button" onClick={() => onEdit(q.id)}>Edit quiz</button></>}
                    </p>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

const HOW_KEY = 'qm_howto_closed';
function HowItWorks() {
  const [open, setOpen] = useState(() => !localStorage.getItem(HOW_KEY));
  return (
    <details className="card" open={open}
      onToggle={(e) => { setOpen(e.target.open); if (e.target.open) localStorage.removeItem(HOW_KEY); else localStorage.setItem(HOW_KEY, '1'); }}>
      <summary>How it works</summary>
      <ol>
        <li>Upload a PDF or TXT file.</li>
        <li>The AI quizmaster writes 5-10 questions from it.</li>
        <li>Play, use up to 3 hints, and climb the leaderboard.</li>
      </ol>
    </details>
  );
}

// Failed quiz: reason plus retry (owner, retryable), "upload a different file", or owner-only hint.
function Failed({ quiz, user, onRetried }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [asked, setAsked] = useState(null); // null | 'sent' | 'already'
  const [ready, setReady] = useState(false);
  const owner = !!getEditKey(quiz.id);

  // After asking, keep watching the quiz: processing hands over to the parent's poll, ready shows a play button.
  useEffect(() => {
    if (!asked || ready) return;
    const t = setInterval(async () => {
      try {
        const q = await api(`/quizzes/${quiz.id}`);
        if (q.status === 'ready') setReady(true);
        else if (q.status === 'processing') onRetried();
      } catch { /* keep polling */ }
    }, 5000);
    return () => clearInterval(t);
  }, [asked, ready, quiz.id]);

  async function ask() {
    setBusy(true);
    setErr(null);
    try {
      const r = await api(`/quizzes/${quiz.id}/retry-requests`, { method: 'POST', body: { username: user } });
      setAsked(r.already ? 'already' : 'sent');
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  }
  async function retry() {
    setBusy(true);
    setErr(null);
    try {
      await api(`/quizzes/${quiz.id}/retry`, { method: 'POST', editKey: getEditKey(quiz.id) });
      onRetried(); // reload shows processing and resumes polling
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <p className="status failed">Failed: {(quiz.failure_reason || quiz.failure_code || 'unknown reason').replace(/\.+$/, '')}. This quiz cannot be played.</p>
      {!owner && !(quiz.retryable && user) && <p className="meta">Only the uploader can retry.</p>}
      {!owner && quiz.retryable && user && !asked && (
        <p><button type="button" onClick={ask} disabled={busy}>{busy ? 'Sending...' : 'Ask the owner to retry'}</button></p>
      )}
      {asked && !ready && <p className="meta" role="status">{asked === 'sent' ? 'Request sent' : 'Already requested'}. This updates when the owner retries.</p>}
      {ready && <p><button type="button" onClick={onRetried}>Ready — play now</button></p>}
      {owner && quiz.retryable && (
        <p><button type="button" onClick={retry} disabled={busy}>{busy ? 'Retrying...' : 'Retry'}</button></p>
      )}
      {owner && !quiz.retryable && <p className="meta">This cannot be fixed by retrying. Upload a different file.</p>}
      <Err error={err} />
    </>
  );
}

function PlayButton({ quiz, user, onPlay, onStart }) {
  const local = findAttempt(user, quiz.id);
  return (
    <>
      {local && <><button type="button" onClick={() => onPlay(local)}>Resume attempt</button>{' '}</>}
      <button type="button" onClick={onStart}>{local ? 'Start new attempt' : 'Take quiz'}</button>
    </>
  );
}

function Upload({ onUploaded, health }) {
  const input = useRef(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [msg, setMsg] = useState(null);

  async function submit(e) {
    e.preventDefault();
    const file = input.current.files[0];
    if (!file) return;
    const form = new FormData();
    form.append('file', file);
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const r = await api('/quizzes', { method: 'POST', form });
      saveEditKey(r.id, r.edit_key);
      setMsg(`Uploaded ${file.name}. Processing has started; it will appear as ready below. This browser is the quiz owner; clearing browser data loses edit access.`);
      input.current.value = '';
      onUploaded();
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card">
      <h2>Make a quiz</h2>
      {health && !health.generation_available && (
        <p className="error">New quizzes can't be generated right now (AI unavailable or budget reached).</p>
      )}
      <label htmlFor="file">PDF or TXT file (max 10 MB)</label>
      <input id="file" type="file" ref={input} accept=".pdf,.txt,application/pdf,text/plain" required />
      <button type="submit" disabled={busy}>{busy ? 'Uploading...' : 'Upload'}</button>
      <div aria-live="polite">{msg && <p className="ok">{msg}</p>}</div>
      <Err error={err} />
    </form>
  );
}

function Cost({ id }) {
  const [cost, setCost] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    api(`/quizzes/${id}/cost`).then(setCost, () => setFailed(true));
  }, [id]);
  if (failed) return <p className="meta">Cost unavailable.</p>;
  if (!cost) return null;
  return (
    <p className="meta">
      Cost: ${cost.make.total_usd.toFixed(4)} to make ({cost.make.calls} AI calls), ${cost.play.total_usd.toFixed(4)} to play
    </p>
  );
}

export function CopyLink({ id, label = 'Copy link' }) {
  const url = `${window.location.origin}/quiz/${id}`;
  const [state, setState] = useState(null); // 'copied' | 'manual'
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setState('copied');
    } catch {
      setState('manual'); // no clipboard permission or insecure origin: show a selectable field
    }
  }
  return (
    <>
      <button type="button" onClick={copy}>{label}</button>
      {state === 'copied' && <small role="status"> Link copied.</small>}
      {state === 'manual' && (
        <input readOnly value={url} aria-label="Quiz link" size={Math.min(url.length, 50)} autoFocus onFocus={(e) => e.target.select()} />
      )}
    </>
  );
}

// Share-link landing page: /quiz/<id>.
export function QuizPage({ quizId, user, onPlay, onLibrary }) {
  const [quiz, setQuiz] = useState(null);
  const [err, setErr] = useState(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let stop = false;
    let timer;
    async function load() {
      try {
        const q = await api(`/quizzes/${quizId}`);
        if (stop) return;
        setQuiz(q);
        setErr(null);
        if (q.status === 'processing') timer = setTimeout(load, 2000);
      } catch (e) {
        if (!stop) setErr(e);
      }
    }
    load();
    return () => { stop = true; clearTimeout(timer); };
  }, [quizId, reload]);

  if (err && (err.status === 404 || err.code === 'QUIZ_NOT_FOUND'))
    return <NotFound title="This quiz doesn't exist" onLibrary={onLibrary} />;
  return (
    <section className="card">
      <Err error={err} />
      {!quiz && !err && <p>Loading...</p>}
      {quiz && (
        <>
          <h2>{quiz.title}</h2>
          <p className="meta">
            {quiz.status === 'ready' && <>{quiz.question_count} questions. </>}
            {quiz.hints_per_attempt != null && <>Hints per attempt: {quiz.hints_per_attempt}.</>}
          </p>
          {quiz.status === 'processing' && <p className="status" aria-live="polite">Processing: the quizmaster is still writing questions. This page updates by itself.</p>}
          {quiz.status === 'failed' && <Failed quiz={quiz} user={user} onRetried={() => setReload((n) => n + 1)} />}
          {quiz.status === 'ready' && <Start quiz={quiz} user={user} onPlay={onPlay} />}
          <p><CopyLink id={quiz.id} /></p>
        </>
      )}
      <p><button type="button" onClick={onLibrary}>Back to library</button></p>
    </section>
  );
}

function Start({ quiz, user, onPlay, onCancel }) {
  const [qms, setQms] = useState(null);
  const [choice, setChoice] = useState(null);
  const [loadErr, setLoadErr] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api('/quizmasters').then((d) => {
      setQms(d.quizmasters);
      setChoice(d.default);
    }, setLoadErr);
  }, []);

  async function start(e) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const a = await api(`/quizzes/${quiz.id}/attempts`, {
        method: 'POST',
        body: { username: user, quizmaster_id: choice },
        editKey: getEditKey(quiz.id) || undefined,
      });
      saveAttempt(a.attempt_id, a.attempt_token, user, quiz.id);
      onPlay(a.attempt_id);
    } catch (e2) {
      setErr(e2);
      setBusy(false);
    }
  }

  return (
    <form onSubmit={start} className="start">
      <Err error={loadErr} />
      {!qms && !loadErr && <p>Loading quizmasters...</p>}
      {qms && (
        <fieldset>
          <legend>Choose your quizmaster</legend>
          {qms.map((m) => (
            <label key={m.id} className="choice">
              <input type="radio" name={`qm-${quiz.id}`} value={m.id} checked={choice === m.id} onChange={() => setChoice(m.id)} />
              <span>
                <strong>{m.name}</strong> - {m.tagline}
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <button type="submit" disabled={busy || !qms}>{busy ? 'Starting...' : 'Start quiz'}</button>{' '}
      {onCancel && <button type="button" onClick={onCancel}>Cancel</button>}
      <Err error={err} />
      {getEditKey(quiz.id) && <p className="meta">You own this quiz, so your attempts are listed but not ranked.</p>}
    </form>
  );
}
