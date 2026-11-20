import { useEffect, useRef, useState } from 'react';
import { api, findAttempt, saveAttempt } from './api.js';
import { Err } from './App.jsx';

export default function Library({ user, health, onPlay }) {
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
  const anyProcessing = quizzes?.some((q) => q.status === 'processing');
  useEffect(() => {
    if (!anyProcessing) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [anyProcessing]);

  return (
    <>
      <Upload onUploaded={load} health={health} />
      <section>
        <h2>Library</h2>
        <Err error={err} />
        {!quizzes && !err && <p>Loading...</p>}
        {quizzes && quizzes.length === 0 && <p>No quizzes yet. Upload a document to make one.</p>}
        <ul className="quizzes">
          {quizzes?.map((q) => (
            <li key={q.id} className="card">
              <h3>{q.title}</h3>
              <p className="meta">
                {q.source_filename} ({q.source_type.toUpperCase()}) - {new Date(q.created_at).toLocaleString()}
              </p>
              {q.status === 'processing' && <p className="status" aria-live="polite">Processing: the quizmaster is writing questions...</p>}
              {q.status === 'failed' && (
                <p className="status failed">Failed: {q.failure_reason || q.failure_code || 'unknown reason'}</p>
              )}
              {q.status === 'ready' && (
                <>
                  <p className="status ready">
                    Ready: {q.question_count} questions{q.ai_mode === 'stub' && ' (demo mode)'}
                  </p>
                  <Cost id={q.id} />
                  {starting === q.id ? (
                    <Start quiz={q} user={user} onPlay={onPlay} onCancel={() => setStarting(null)} />
                  ) : (
                    <PlayButton quiz={q} user={user} onPlay={onPlay} onStart={() => setStarting(q.id)} />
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

function PlayButton({ quiz, user, onPlay, onStart }) {
  const local = findAttempt(user, quiz.id);
  if (local) return <button type="button" onClick={() => onPlay(local)}>Resume / view my attempt</button>;
  return <button type="button" onClick={onStart}>Play</button>;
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
      await api('/quizzes', { method: 'POST', form });
      setMsg(`Uploaded ${file.name}. Processing has started; it will appear as ready below.`);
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
      const a = await api(`/quizzes/${quiz.id}/attempts`, { method: 'POST', body: { username: user, quizmaster_id: choice } });
      saveAttempt(a.attempt_id, a.attempt_token, user, quiz.id);
      onPlay(a.attempt_id);
    } catch (e2) {
      setErr(e2);
      setBusy(false);
    }
  }

  const local = err?.code === 'ATTEMPT_EXISTS' ? findAttempt(user, quiz.id) : null;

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
      <button type="button" onClick={onCancel}>Cancel</button>
      <Err error={err} />
      {err?.code === 'ATTEMPT_EXISTS' &&
        (local ? (
          <button type="button" onClick={() => onPlay(local)}>Resume my attempt</button>
        ) : (
          <p>That attempt was started in another browser (its token isn't stored here), so it can't be continued from here.</p>
        ))}
    </form>
  );
}
