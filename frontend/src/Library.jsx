import { useEffect, useRef, useState } from 'react';
import { api, findAttempt, getEditKey, saveAttempt, saveEditKey, tagEditKeys } from './api.js';
import { Err, NotFound } from './App.jsx';
import Ico from './icons.jsx';
import { Character } from './Quizmaster.jsx';
import { Btn, LiveDot, Menu, Owner, Skel, Tip, Working, toast, useLive } from './ui.jsx';

export default function Library({ user, health, onPlay, onEdit, onBoard }) {
  const [quizzes, setQuizzes] = useState(null);
  const [err, setErr] = useState(null);
  const [starting, setStarting] = useState(null); // quiz id whose start panel is open
  const [fresh, setFresh] = useState(null); // just-uploaded quiz id: scrolled to and highlighted
  const [filter, setFilter] = useState(() => { try { return localStorage.getItem('qm_lib_filter') || 'all'; } catch { return 'all'; } });
  function pickFilter(f) { setFilter(f); try { localStorage.setItem('qm_lib_filter', f); } catch { /* ignore */ } }

  async function load() {
    try {
      const d = await api('/quizzes');
      tagEditKeys(d.quizzes);
      setQuizzes(d.quizzes);
      setErr(null);
    } catch (e) {
      setQuizzes((old) => { if (!old) setErr(e); return old; }); // a failed refresh keeps the last list
    }
  }

  // Real-time library: quizzes from anyone appear at once (live stream); a slow refresh is the fallback.
  const anyProcessing = quizzes?.some((q) => q.status === 'processing' || q.regenerating);
  useLive(load, anyProcessing ? 5000 : 30000, [anyProcessing], 'library');

  useEffect(() => {
    if (!fresh) return;
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    document.getElementById('quiz-' + fresh)?.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
    const t = setTimeout(() => setFresh(null), 3500);
    return () => clearTimeout(t);
  }, [fresh]);

  // A copy refused as a duplicate only matters to whoever uploaded it.
  const shown = (quizzes || []).filter((q) => (q.failure_code !== 'duplicate' || getEditKey(q.id)) &&
    (filter === 'all' ? true : filter === 'mine' ? !!getEditKey(q.id) : !getEditKey(q.id)));
  function showQuiz(id) {
    if (!(quizzes || []).some((q) => q.id === id)) return window.location.assign('/quiz/' + id);
    pickFilter('all');
    setFresh(id);
  }

  return (
    <>
      <HowItWorks />
      <Upload user={user} onUploaded={async (id) => { await load(); setFresh(id); }} health={health} onShow={showQuiz} onEdit={onEdit} />
      <section>
        <div className="headrow">
          <h2>Library <LiveDot /></h2>
          <div className="segmented" role="group" aria-label="Show quizzes">
            {[['all', 'All'], ['mine', 'My quizzes'], ['shared', 'Shared']].map(([v, label]) => (
              <button key={v} type="button" aria-pressed={filter === v} className={filter === v ? 'on' : ''} onClick={() => pickFilter(v)}>{label}</button>
            ))}
          </div>
        </div>
        <Err error={err} />
        {!quizzes && !err && <Skel rows={3} label="Loading quizzes" />}
        {quizzes && quizzes.length === 0 && <p className="meta">No quizzes yet. Upload a file to start.</p>}
        {quizzes && quizzes.length > 0 && shown.length === 0 && (
          <p className="meta">{filter === 'mine' ? 'You haven’t uploaded any quizzes yet.' : 'No shared quizzes from others yet.'}</p>
        )}
        <ul className="quizzes">
          {shown.map((q) => (
            <li key={q.id} id={'quiz-' + q.id} className={'card' + (fresh === q.id ? ' fresh' : '') + (q.status === 'processing' || q.regenerating ? ' ai-working' : '')}>
              {getEditKey(q.id) && <Owner className="corner" />}
              <h3>{q.title}</h3>
              <p className="meta">
                {q.owner_username ? <>by <strong>{getEditKey(q.id) ? 'you' : q.owner_username}</strong> - </> : null}{q.source_filename} - {new Date(q.created_at).toLocaleDateString()}
              </p>
              {q.status === 'processing' && <><p className="status" title="The quizmaster is writing questions">Processing</p><Working text="AI is writing your quiz…" /></>}
              {q.status === 'failed' && <Failed quiz={q} user={user} onRetried={load} onShow={showQuiz} />}
              {q.status === 'ready' && (
                <>
                  <p className="status ready">Ready</p>
                  <p className="meta">
                    {q.question_count} questions{q.ai_mode === 'stub' && ' - demo'}{q.version > 1 && ` - v${q.version}`}
                  </p>
                  {q.regenerating && <><p className="notice">Regenerating. Current version stays playable.</p><Working text="AI is regenerating…" /></>}
                  {q.last_regen_error && (
                    <p className="meta">The new version didn't come through, so the current questions stay.</p>
                  )}
                  {starting === q.id ? (
                    <Start quiz={q} user={user} onPlay={onPlay} onCancel={() => setStarting(null)} />
                  ) : (
                    <div className="actions">
                      <PlayButton quiz={q} user={user} onPlay={onPlay} onStart={() => setStarting(q.id)} />
                      {getEditKey(q.id) && (
                        <button type="button" onClick={() => onEdit(q.id)} title="Edit questions, hints and settings"><Ico n="edit" />Edit</button>
                      )}
                      <Menu>
                        <button type="button" onClick={() => onBoard(q.id)}><Ico n="board" />Leaderboard</button>
                        <CopyLink id={q.id} />
                      </Menu>
                    </div>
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

function HowItWorks() {
  return (
    <p className="info">
      <Ico n="help" />
      <span><strong>How it works:</strong> upload a PDF or text file (up to 300 pages) and the quizmaster writes 5 to 10
        questions, each showing where in your document it came from. Play with up to 3 hints. Your first try at each quiz
        counts on the leaderboard.</span>
    </p>
  );
}

// Plain words for each failure, so players never see technical details.
const FAILED_TEXT = {
  too_few_questions: 'The quizmaster needs another go at this one. A retry usually works',
  ai_unavailable: 'The quizmaster is taking a break. Try again in a little while',
  internal_error: 'This one needs another try',
  interrupted: 'This was paused by a restart. A retry will finish it',
  budget_exhausted: 'Quiz making is paused for now. Check back later',
  scanned: 'This PDF is made of images, so there is no text to quiz on. Try a text-based PDF',
  encrypted: 'This PDF is password-protected. Try a copy without a password',
  corrupt: 'This file could not be opened. Try saving it again or use another file',
  empty: 'This file has no text to quiz on. Try another file',
  too_short: 'This document is a bit short for a quiz. Try a longer one',
  too_many_pages: 'This PDF is longer than we can take. Try a shorter one',
};

// Failed quiz: reason plus retry (owner, retryable), "upload a different file", or owner-only hint.
// A copy of a document already in the library links to that quiz instead.
function Failed({ quiz, user, onRetried, onShow }) {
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
      const r = await api(`/quizzes/${quiz.id}/retry-requests`, { method: 'POST', body: { username: user }, player: user });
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
  async function remove() {
    if (!window.confirm('Delete this quiz? It will be removed for everyone.')) return;
    setBusy(true);
    setErr(null);
    try {
      await api(`/quizzes/${quiz.id}`, { method: 'DELETE', editKey: getEditKey(quiz.id) });
      localStorage.removeItem('qm_editkey:' + quiz.id);
      onRetried(); // reload the list without it
    } catch (e) {
      setErr(e);
      setBusy(false);
    }
  }
  if (quiz.failure_code === 'duplicate' && quiz.duplicate_of) {
    return (
      <>
        <p className="notice">Already in the library. No new quiz was made.</p>
        <p className="regen-row">
          <Btn variant="primary" icon="next" onClick={() => onShow(quiz.duplicate_of)}>Show it</Btn>
          {owner && <button type="button" className="icon-del" onClick={remove} disabled={busy}
            title="Delete this quiz" aria-label="Delete this quiz"><Ico n="trash" /></button>}
        </p>
      </>
    );
  }
  return (
    <>
      <p className="status failed" title="This quiz cannot be played yet">Not ready</p>
      <p className="meta">{(FAILED_TEXT[quiz.failure_code] || 'This one needs another try').replace(/\.+$/, '')}.</p>
      {!owner && !(quiz.retryable && user) && <p className="meta">Only the uploader can retry.</p>}
      {!owner && quiz.retryable && user && !asked && (
        <p><Btn icon="retry" onClick={ask} disabled={busy}>{busy ? 'Sending...' : 'Ask owner to retry'}</Btn></p>
      )}
      {asked && !ready && <p className="meta" role="status">{asked === 'sent' ? 'Request sent' : 'Already requested'}. Updates when the owner retries.</p>}
      {ready && <p><Btn variant="primary" icon="play" onClick={onRetried}>Ready - play</Btn></p>}
      {owner && (
        <p className="regen-row">
          {quiz.retryable ? <Btn variant="primary" icon="retry" onClick={retry} disabled={busy}>{busy ? 'Retrying...' : 'Retry'}</Btn> : <span />}
          <button type="button" className="icon-del" onClick={remove} disabled={busy}
            title="Delete this quiz" aria-label="Delete this quiz"><Ico n="trash" /></button>
        </p>
      )}
      {owner && !quiz.retryable && <p className="meta">Retrying won't help. Upload a different file.</p>}
      <Err error={err} />
    </>
  );
}

function PlayButton({ quiz, user, onPlay, onStart }) {
  const local = findAttempt(user, quiz.id);
  return (
    <>
      {local && <Btn variant="primary" icon="play" onClick={() => onPlay(local)}>Resume</Btn>}
      <Btn variant={local ? undefined : 'primary'} icon={local ? 'retry' : 'play'} onClick={onStart} title={local ? 'Start a practice attempt (only your first attempt is ranked)' : undefined}>{local ? 'New' : 'Play'}</Btn>
    </>
  );
}

// Upload progress: [start %, end %, seconds to get most of the way]. The server reports the stage; the % inside a
// stage is an estimate (the AI call gives no progress), so it eases toward the stage's end and never goes back.
const RANGE = { uploading: [0, 10, 2], queued: [10, 15, 10], reading: [15, 30, 3], writing: [30, 95, 12], ready: [100, 100, 1] };
const STEP = {
  uploading: 'Uploading your file',
  queued: 'Waiting for a free quizmaster',
  reading: 'Reading your document',
  writing: 'Writing questions and checking each one against your document',
  ready: 'Your quiz is ready',
};

const size = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

function Upload({ user, onUploaded, health, onShow, onEdit }) {
  const maxMb = health?.upload_max_mb || 75; // the server's real limits (UPLOAD_MAX_MB, MAX_PDF_PAGES)
  const input = useRef(null);
  const [file, setFile] = useState(null);
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [bad, setBad] = useState(null); // client-side validation message
  const [dup, setDup] = useState(null); // { quiz_id, title, status } of the quiz that already has this document
  const [job, setJob] = useState(null); // { id, name, stage, since } while a quiz is being made
  const [pct, setPct] = useState(0);
  const stage = (st) => setJob((j) => (j && j.stage !== st ? { ...j, stage: st, since: Date.now() } : j));
  const done = () => { setJob(null); setPct(0); };

  useEffect(() => {
    if (!job) return;
    const t = setInterval(() => {
      const [lo, hi, tau] = RANGE[job.stage];
      const sec = (Date.now() - job.since) / 1000;
      setPct((p) => Math.max(p, Math.round(lo + (hi - lo) * (1 - Math.exp(-sec / tau)))));
    }, 200);
    return () => clearInterval(t);
  }, [job]);

  useEffect(() => {
    if (!job?.id || job.stage === 'ready') return;
    const id = job.id;
    const t = setInterval(async () => {
      try {
        const q = await api('/quizzes/' + id);
        if (q.status === 'processing') return stage(q.stage || 'queued');
        if (q.status === 'ready') {
          stage('ready');
          setTimeout(() => { done(); onUploaded(id); }, 1200);
        } else {
          done();
          setBad(q.failure_reason || 'The quizmaster couldn’t make this quiz.');
          onUploaded(id);
        }
      } catch { /* a blip: keep polling */ }
    }, 1000);
    return () => clearInterval(t);
  }, [job?.id, job?.stage]);

  // Browser-side check only saves a round trip; the server still validates.
  function choose(f) {
    setErr(null);
    setBad(null);
    setDup(null);
    setFile(null);
    if (!f) return;
    if (!/\.(pdf|txt)$/i.test(f.name)) return setBad('Only PDF or TXT files.');
    if (f.size > maxMb * 1024 * 1024) return setBad(`${size(f.size)} is over the ${maxMb} MB limit.`);
    if (f.size === 0) return setBad('That file is empty.');
    setFile(f);
  }

  async function submit(e) {
    e.preventDefault();
    if (!file) return;
    const form = new FormData();
    form.append('file', file);
    if (user) form.append('username', user);
    setBusy(true);
    setErr(null);
    setDup(null);
    setPct(0);
    setJob({ id: null, name: file.name, stage: 'uploading', since: Date.now() });
    try {
      const r = await api('/quizzes', { method: 'POST', form, player: user });
      saveEditKey(r.id, r.edit_key);
      setFile(null);
      setJob((j) => ({ ...j, id: r.id }));
      stage('queued');
    } catch (e2) {
      done();
      if (e2.code === 'DUPLICATE_DOCUMENT' && e2.details?.quiz_id) {
        setDup(e2.details);
        setFile(null);
      } else {
        setErr(e2);
      }
    } finally {
      setBusy(false);
    }
  }
  const dupMine = dup && getEditKey(dup.quiz_id) && dup.status === 'ready';

  if (job) return (
    <section className="card upload" aria-live="polite">
      <h2>Making your quiz</h2>
      <p className="meta">{job.name}</p>
      <div className="up-bar" role="progressbar" aria-label="Quiz progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
        <span style={{ width: pct + '%' }} />
      </div>
      <p className="progress-step"><strong>{pct}%</strong> · {STEP[job.stage]}</p>
    </section>
  );

  return (
    <form onSubmit={submit} className={'card upload' + (busy ? ' ai-working' : '')}>
      <h2>Upload <Tip text="This browser becomes the quiz owner; clearing browser data loses edit access." /></h2>
      {health && !health.generation_available && (
        <p className="meta">Quiz making is paused for now. You can still play every quiz in the library.</p>
      )}
      <label className={'drop' + (drag ? ' over' : '')}
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); choose(e.dataTransfer.files[0]); }}>
        <Ico n={file ? 'file' : 'upload'} size={24} />
        <span>{file ? <><strong>{file.name}</strong> <small>{size(file.size)} of {maxMb} MB max</small></> : 'Drop a PDF or TXT file, or click to browse'}</span>
        <small className="drop-limits">PDF or TXT · up to {maxMb} MB · up to 300 pages</small>
        <input id="file" type="file" ref={input} aria-label="PDF or TXT file" accept=".pdf,.txt,application/pdf,text/plain" onChange={(e) => choose(e.target.files[0])} />
      </label>
      {bad && <p className="error" role="alert">{bad}</p>}
      <p className="upload-go">
        <Btn type="submit" variant="primary" icon="upload" disabled={busy || !file} title={!file ? 'Choose a file first' : undefined}>{busy ? 'Uploading...' : 'Upload'}</Btn>
      </p>
      {dup && (
        <div className="dup" role="status">
          <p>
            <strong>{dupMine ? 'You already uploaded this document.' : 'This document is already in the library.'}</strong>{' '}
            “{dup.title}”{dupMine ? '. Regenerate it for new questions.' : '.'}
          </p>
          <p className="actions">
            {dupMine && <Btn variant="primary" icon="retry" onClick={() => onEdit(dup.quiz_id)}>Regenerate</Btn>}
            <Btn icon="next" onClick={() => onShow(dup.quiz_id)}>Show it</Btn>
          </p>
        </div>
      )}
      <Err error={err} />
    </form>
  );
}

export function CopyLink({ id, label = 'Share' }) {
  const url = `${window.location.origin}/quiz/${id}`;
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      toast('Link copied');
    } catch {
      toast(`Copy this link: ${url}`, 12000); // no clipboard permission or insecure origin
    }
  }
  return <Btn icon="link" onClick={copy} title="Copy link to this quiz">{label}</Btn>;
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
        tagEditKeys([q]);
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
    return <NotFound title="Quiz not found" onLibrary={onLibrary} />;
  return (
    <section className={'card' + (quiz && (quiz.status === 'processing' || quiz.regenerating) ? ' ai-working' : '')}>
      <Err error={err} />
      {!quiz && !err && <Skel rows={3} label="Loading quiz" />}
      {quiz && (
        <>
          <div className="headrow"><h2>{quiz.title}</h2>{getEditKey(quiz.id) && <Owner />}</div>
          <p className="meta">
            {quiz.owner_username && <>by <strong>{getEditKey(quiz.id) ? 'you' : quiz.owner_username}</strong> - </>}
            {quiz.status === 'ready' && <>{quiz.question_count} questions</>}
            {quiz.hints_per_attempt != null && <> - {quiz.hints_per_attempt} hints</>}
          </p>
          {quiz.status === 'processing' && <><p className="status" title="This page updates by itself">Processing</p><Working text="AI is writing your quiz…" /></>}
          {quiz.regenerating && <Working text="AI is regenerating…" />}
          {quiz.status === 'failed' && <Failed quiz={quiz} user={user} onRetried={() => setReload((n) => n + 1)}
            onShow={(id) => window.location.assign('/quiz/' + id)} />}
          {quiz.status === 'ready' && <Start quiz={quiz} user={user} onPlay={onPlay} />}
        </>
      )}
      <p className="actions">
        <Btn variant="ghost" icon="back" onClick={onLibrary}>Library</Btn>
        {quiz && <CopyLink id={quiz.id} />}
      </p>
    </section>
  );
}

const QM_KEY = 'qm_last_quizmaster';
function Start({ quiz, user, onPlay, onCancel }) {
  const [qms, setQms] = useState(null);
  const [choice, setChoice] = useState(null);
  const [loadErr, setLoadErr] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api('/quizmasters').then((d) => {
      setQms(d.quizmasters);
      const last = localStorage.getItem(QM_KEY);
      setChoice(d.quizmasters.some((m) => m.id === last) ? last : d.default);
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
        player: user,
      });
      localStorage.setItem(QM_KEY, choice);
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
      {!qms && !loadErr && <Skel rows={3} label="Loading quizmasters" />}
      {qms && (
        <fieldset>
          <legend>Quizmaster</legend>
          {qms.map((m) => (
            <label key={m.id} className="choice qm-choice">
              <input type="radio" name={`qm-${quiz.id}`} value={m.id} checked={choice === m.id} onChange={() => setChoice(m.id)} />
              <Character persona={m.id} mood={choice === m.id ? 'happy' : 'idle'} size={52} />
              <span>
                <strong>{m.name}</strong> <small>{m.tagline}</small>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <div className="actions">
        <Btn type="submit" variant="primary" icon="play" disabled={busy || !qms} title={!qms ? 'Loading quizmasters' : undefined}>{busy ? 'Starting...' : 'Start'}</Btn>
        {onCancel && <Btn variant="ghost" onClick={onCancel}>Cancel</Btn>}
      </div>
      <Err error={err} />
    </form>
  );
}
