import { useEffect, useRef, useState } from 'react';
import { api, errorText, getToken } from './api.js';
import Library from './Library.jsx';
import Play from './Play.jsx';
import Edit from './Edit.jsx';
import Bell from './Bell.jsx';
import QuizChat from './Chat.jsx';
import ProfileMenu from './Profile.jsx';
import Costs from './Costs.jsx';
import { QuizPage } from './Library.jsx';
import Ico, { BrandMark } from './icons.jsx';
import { Btn, ScreenGlow, Skel, Tip, ToastHost, useLive, LiveDot } from './ui.jsx';
import { QuizmasterStage, useVoice, verdictMood } from './Quizmaster.jsx';

const USER_KEY = 'qm_username';
const CURRENT_KEY = 'qm_current_attempt';

// Every screen has its own URL (/history, /cost, /edit/<id>, ...), so the address bar, reload and back all work.
// /results/<id> opens the attempt again: a finished attempt shows its results.
const PAGES = { '/': 'library', '/history': 'me', '/cost': 'cost' };
const parsePath = () => {
  const path = window.location.pathname.replace(/(.)\/$/, '$1');
  if (PAGES[path]) return { name: PAGES[path] };
  if (path === '/leaderboard') return { name: 'leaderboard', quizId: new URLSearchParams(window.location.search).get('quiz') || '' };
  const m = /^\/(quiz|edit|play|results)\/([^/]+)$/.exec(path);
  if (!m) return { name: 'notfound' };
  const id = decodeURIComponent(m[2]);
  return m[1] === 'quiz' || m[1] === 'edit' ? { name: m[1], quizId: id } : { name: 'play', attemptId: id };
};
const pathOf = (v) => {
  const id = encodeURIComponent(v.quizId || v.attemptId || '');
  if (v.name === 'leaderboard') return '/leaderboard' + (v.quizId ? '?quiz=' + id : '');
  if (v.name === 'quiz' || v.name === 'edit' || v.name === 'play') return `/${v.name}/${id}`;
  if (v.name === 'results') return v.attemptId ? '/results/' + id : '/history';
  return Object.keys(PAGES).find((k) => PAGES[k] === v.name) || '/';
};

export function Err({ error }) {
  if (!error) return null;
  if (['NETWORK', 'UPSTREAM'].includes(error.code)) return <p className="meta" aria-live="polite">{errorText(error)}</p>; // a blip, not an error
  return <p className="error" role="alert" aria-live="polite">{errorText(error)}</p>;
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [healthErr, setHealthErr] = useState(null);
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(!!localStorage.getItem(USER_KEY));
  const [restoreErr, setRestoreErr] = useState(null);
  const [view, setViewRaw] = useState(parsePath);

  function setView(v) {
    const path = pathOf(v);
    if (window.location.pathname + window.location.search !== path) window.history.pushState(null, '', path);
    setViewRaw(v);
  }

  useEffect(() => {
    const onPop = () => setViewRaw(parsePath());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  useEffect(() => {
    api('/health').then(setHealth, setHealthErr);
  }, []);

  // The stored name is only a convenience; the server confirms it (POST is idempotent).
  useEffect(() => {
    const stored = localStorage.getItem(USER_KEY);
    if (!stored) return;
    api('/players', { method: 'POST', body: { username: stored }, player: stored })
      .then((p) => login(p.username), setRestoreErr)
      .finally(() => setChecking(false));
  }, []);

  function login(name) {
    localStorage.setItem(USER_KEY, name);
    setUser(name);
    const current = localStorage.getItem(CURRENT_KEY);
    if (parsePath().name !== 'library') setViewRaw(parsePath()); // opened via share link
    else if (current) setView({ name: 'play', attemptId: current });
    else setView({ name: 'library' });
  }

  function logout() {
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(CURRENT_KEY);
    setUser(null);
  }

  function play(attemptId, fromHistory = false) {
    localStorage.setItem(CURRENT_KEY, attemptId);
    setView({ name: 'play', attemptId, fromHistory });
  }

  function go(name) {
    localStorage.removeItem(CURRENT_KEY);
    setView({ name });
  }

  // Screen change: update the tab title and move focus to the page so keyboard and screen-reader users start at the top.
  const mainRef = useRef(null);
  const first = useRef(true);
  const TITLES = { library: 'Library', leaderboard: 'Leaderboard', me: 'My history', cost: 'Cost', play: 'Quiz', results: 'Results', edit: 'Edit quiz', quiz: 'Quiz', notfound: 'Not found' };
  useEffect(() => {
    document.title = (user ? TITLES[view.name] || '' : 'Sign in') + ' - The Quizmaster';
    if (first.current) { first.current = false; return; }
    mainRef.current?.focus({ preventScroll: true });
  }, [view.name, view.quizId, view.attemptId, !user]);

  let body;
  if (checking) body = <Skel rows={3} />;
  else if (!user) body = <Login onLogin={login} initialError={restoreErr} />;
  else if (view.name === 'play')
    body = (
      <Play
        key={view.attemptId}
        attemptId={view.attemptId}
        onFinished={(result) => {
          localStorage.removeItem(CURRENT_KEY);
          setView({ name: 'results', result, attemptId: view.attemptId, fromHistory: !!view.fromHistory });
        }}
        onLeave={() => go('library')}
      />
    );
  else if (view.name === 'quiz')
    body = <QuizPage key={view.quizId} quizId={view.quizId} user={user} onPlay={play} onLibrary={() => go('library')} />;
  else if (view.name === 'notfound')
    body = <NotFound title="Page not found" onLibrary={() => go('library')} />;
  else if (view.name === 'results') body = <Results result={view.result} go={go} fromHistory={view.fromHistory} />;
  else if (view.name === 'edit') body = <Edit key={view.quizId} quizId={view.quizId} onBack={() => go('library')} />;
  else if (view.name === 'leaderboard') body = <Leaderboard user={user} quizId={view.quizId || ''} onSelect={(id) => setView({ name: 'leaderboard', quizId: id })} />;
  else if (view.name === 'cost') body = <Costs user={user} />;
  else if (view.name === 'me') body = <History user={user} onPlay={play} onBoard={(quizId) => setView({ name: 'leaderboard', quizId })} />;
  else body = <Library user={user} health={health} onPlay={play}
      onEdit={(quizId) => setView({ name: 'edit', quizId })} onBoard={(quizId) => setView({ name: 'leaderboard', quizId })} />;

  return (
    <div className="shell">
      <ScreenGlow />
      <aside className="side">
        <div className="brand"><BrandMark size={34} /><span>The Quizmaster</span></div>
        {user && (
          <nav aria-label="Main">
            <button type="button" onClick={() => go('library')} aria-current={view.name === 'library' ? 'page' : undefined}><Ico n="library" />Library</button>
            <button type="button" onClick={() => go('leaderboard')} aria-current={view.name === 'leaderboard' ? 'page' : undefined}><Ico n="board" />Leaderboard</button>
            <button type="button" onClick={() => go('me')} aria-current={view.name === 'me' ? 'page' : undefined}><Ico n="history" />History</button>
            <button type="button" onClick={() => go('cost')} aria-current={view.name === 'cost' ? 'page' : undefined}><Ico n="coin" />Cost</button>
            <div className="side-foot">
              <Bell viewKey={view.name} onEdit={(quizId) => setView({ name: 'edit', quizId })} onBoard={(quizId) => setView({ name: 'leaderboard', quizId })} />
            </div>
          </nav>
        )}
      </aside>
      <div className="content">
        {user && (
          <header className="topbar">
            {health?.ai_mode === 'stub' ? <span className="mode-pill" title="No AI key is set: quizzes are built by simple rules">Demo mode</span> : <span />}
            <ProfileMenu user={user} onHistory={() => go('me')} onSignOut={logout} />
          </header>
        )}
        {!user && health?.ai_mode === 'stub' && <p className="notice">Demo mode (no AI key)</p>}
        {healthErr && <p className="meta" aria-live="polite">Connecting…</p>}
        <main ref={mainRef} tabIndex={-1}>{body}</main>
      </div>
      <ToastHost />
    </div>
  );
}

export function NotFound({ title, onLibrary }) {
  return (
    <section className="card">
      <h2>{title}</h2>
      <p className="meta">The link may be wrong, or the quiz was removed.</p>
      <Btn icon="back" onClick={onLibrary}>Library</Btn>
    </section>
  );
}

function Login({ onLogin, initialError }) {
  const [name, setName] = useState(localStorage.getItem(USER_KEY) || '');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(initialError);

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const p = await api('/players', { method: 'POST', body: { username: name }, player: name });
      onLogin(p.username);
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card">
      <h2>Username <Tip text="3-20 characters: letters, digits, _ or -. No password: anyone using the same name is the same player." /></h2>
      <label htmlFor="username">Username</label>
      <input id="username" value={name} onChange={(e) => setName(e.target.value)} autoComplete="username" required
        aria-describedby={err ? 'username-err' : undefined} />
      <p><Btn type="submit" variant="primary" icon="next" disabled={busy || !name.trim()} title={!name.trim() ? 'Enter a username first' : undefined}>{busy ? 'Checking...' : 'Continue'}</Btn></p>
      <div id="username-err"><Err error={err} /></div>
    </form>
  );
}

function Results({ result, go, fromHistory }) {
  const qm = result.quizmaster;
  const [chatMood, setChatMood] = useState(null);
  const mood = chatMood || verdictMood(result.correct, result.total);
  const voice = useVoice(result.attempt_id, qm?.id);
  const said = useRef(false);
  useEffect(() => {
    if (said.current || !voice.available || !result.verdict) return;
    said.current = true;
    voice.speak(result.verdict, mood === 'disappointed' ? 'sad' : 'happy');
  }, [voice.available]);
  return (
    <section className="card">
      {qm && <QuizmasterStage persona={qm.id} name={qm.name} line={result.verdict} mood={mood} voice={voice} />}
      <h2>Results{result.display_name ? ` - ${result.display_name}` : ''}</h2>
      <p className="score">{result.correct} / {result.total}</p>
      <p>{result.hints_used} hints used</p>
      {!qm && result.verdict && <blockquote><p>{result.verdict}</p></blockquote>}
      <p className="actions">
        <Btn variant="primary" icon="library" onClick={() => go('library')}>Library</Btn>
        {fromHistory
          ? <Btn icon="back" onClick={() => go('me')}>Back to history</Btn>
          : <Btn icon="board" onClick={() => go('leaderboard')}>Overall</Btn>}
      </p>
      <QuizChat attemptId={result.attempt_id} voice={voice} onMood={setChatMood} name={qm?.name} />
      <QuizBoard quizId={result.quiz_id} mine={result.display_name} />
    </section>
  );
}

function Leaderboard({ user, quizId, onSelect }) {
  const [quizzes, setQuizzes] = useState([]);
  const [qErr, setQErr] = useState(null);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useLive(() => api('/quizzes').then((d) => { setQuizzes(d.quizzes.filter((q) => q.status === 'ready')); setQErr(null); },
    (e) => setQuizzes((old) => { if (!old.length) setQErr(e); return old; })), 60000, [], 'library'); // a failed refresh keeps the list
  useEffect(() => { setData(null); setErr(null); }, [quizId]);
  // Real time: anyone's new score appears at once (live stream), with a slow refresh as a fallback.
  useLive(() => api(quizId ? `/quizzes/${encodeURIComponent(quizId)}/leaderboard?limit=100` : '/leaderboard?limit=100')
    .then((d) => { setData(d); setErr(null); }, (e) => setData((old) => { if (!old) setErr(e); return old; })), 30000, [quizId], 'boards');
  const label = (q) =>
    quizzes.filter((o) => o.title === q.title).length > 1 ? `${q.title} (${new Date(q.created_at).toLocaleString()})` : q.title;
  const known = !quizId || quizzes.some((q) => q.id === quizId);
  return (
    <section>
      <h2>Leaderboard <LiveDot /></h2>
      <select id="board" aria-label="Leaderboard" value={quizId} onChange={(e) => onSelect(e.target.value)}>
        <option value="">Overall (all quizzes)</option>
        {quizzes.map((q) => <option key={q.id} value={q.id}>{label(q)}</option>)}
        {!known && !qErr && quizzes.length > 0 && <option value={quizId}>Selected quiz</option>}
      </select>
      <Err error={qErr} />
      {!quizId && <p className="meta">First attempt per quiz. <Tip text="Total correct answers across all quizzes, counting each player's first attempt at each quiz. Later attempts are practice. Uploaders of a quiz are not ranked on it." /></p>}
      <Err error={err} />
      {!data && !err && <Skel rows={4} label="Loading leaderboard" />}
      {data && data.entries.length === 0 && <p className="meta">{quizId ? 'No attempts yet.' : 'No scores yet.'} Play a quiz to get on the board.</p>}
      {data && data.entries.length > 0 && (quizId ? <QuizTable entries={data.entries} mine={user} /> : (
        <div className="scroll"><table>
          <thead>
            <tr><th>Rank</th><th>Player</th><th>Correct</th><th>Quizzes</th><th>Attempts</th></tr>
          </thead>
          <tbody>
            {data.entries.map((e) => (
              <tr key={e.username} className={e.username === user ? 'me' : undefined}>
                <td>{e.rank}</td><td>{e.username}</td><td>{e.total_correct}</td><td>{e.quizzes_played}</td><td>{e.attempts}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      ))}
    </section>
  );
}

function History({ user, onPlay, onBoard }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    api('/players/' + encodeURIComponent(user)).then(setData, setErr);
  }, [user]);
  return (
    <section>
      <h2>My history</h2>
      <Err error={err} />
      {!data && !err && <Skel rows={4} label="Loading history" />}
      {data && (
        <>
          <p className="meta">
            {data.total_correct} correct over {data.quizzes_played} quizzes
          </p>
          {data.attempts.length === 0 ? (
            <p className="meta">Nothing played yet.</p>
          ) : (
            <div className="scroll"><table>
              <thead>
                <tr><th>Quiz</th><th>Attempt</th><th>Score</th><th>Hints</th><th>Status</th><th>Started</th><th></th></tr>
              </thead>
              <tbody>
                {data.attempts.map((a) => {
                  const local = getToken(a.attempt_id) ? a.attempt_id : null;
                  return (
                    <tr key={a.attempt_id}>
                      <td>
                        {a.quiz_title}
                        {a.counts_for_leaderboard === false && (a.is_uploader
                          ? <small title="Your own upload"> (your quiz, not ranked)</small>
                          : <small title="Only your first attempt at a quiz is ranked"> (practice)</small>)}
                      </td>
                      <td>{a.display_name || a.attempt_number}</td>
                      <td>{a.correct} / {a.total}</td>
                      <td>{a.hints_used}</td>
                      <td>{a.finished ? 'Finished' : 'In progress'}</td>
                      <td>{new Date(a.started_at).toLocaleString()}</td>
                      <td>
                        {local ? (
                          <Btn icon={a.finished ? 'flag' : 'play'} onClick={() => onPlay(local, a.finished)}>{a.finished ? 'Result' : 'Resume'}</Btn>
                        ) : a.finished ? (
                          <Btn icon="board" title="Chat is available in the browser you played on" onClick={() => onBoard(a.quiz_id)}>Ranking</Btn>
                        ) : (
                          <small>Other browser</small>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table></div>
          )}
        </>
      )}
    </section>
  );
}

function QuizBoard({ quizId, mine }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useLive(() => api(`/quizzes/${quizId}/leaderboard?limit=100`)
    .then((d) => { setData(d); setErr(null); }, (e) => setData((old) => { if (!old) setErr(e); return old; })), 30000, [quizId], 'boards');
  return (
    <section>
      <h3>This quiz <LiveDot /></h3>
      <Err error={err} />
      {!data && !err && <Skel rows={3} label="Loading leaderboard" />}
      {data && data.entries.length === 0 && <p className="meta">No attempts yet.</p>}
      {data && data.entries.length > 0 && <><RankLine entries={data.entries} mine={mine} /><QuizTable entries={data.entries} mine={mine} /></>}
    </section>
  );
}

function RankLine({ entries, mine }) {
  const row = entries.find((e) => e.display_name === mine);
  const n = entries.filter((e) => e.counts_for_leaderboard).length;
  let t;
  if (!row) t = / \(\d+\)$/.test(mine || '') ? 'Practice attempt: only your first attempt is ranked.'
    : entries.length >= 100 ? 'Your attempt is not in the top 100 shown.' : '';
  else if (!row.counts_for_leaderboard) t = 'Your own quiz: not ranked';
  else t = `Your rank: #${row.rank} of ${n}${entries.length >= 100 ? '+' : ''}`;
  return t ? <p className="rank-line"><strong>{t}</strong></p> : null;
}

function QuizTable({ entries, mine }) {
  return (
    <>
        <div className="scroll"><table>
          <thead>
            <tr><th>Rank</th><th>Player</th><th>Correct</th><th>Hints</th></tr>
          </thead>
          <tbody>
            {entries.map((e, i) => (
              <tr key={i} className={e.display_name === mine ? 'me' : undefined}>
                <td>{e.counts_for_leaderboard ? e.rank : '-'}</td>
                <td>{e.display_name}{!e.counts_for_leaderboard && <small title="Quiz owner"> (not ranked)</small>}</td>
                <td>{e.correct} / {e.total}</td>
                <td>{e.hints_used}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
    </>
  );
}
