import { useEffect, useState } from 'react';
import { api, errorText, getToken } from './api.js';
import Library from './Library.jsx';
import Play from './Play.jsx';
import Edit from './Edit.jsx';
import Bell from './Bell.jsx';
import { QuizPage } from './Library.jsx';
import Ico from './icons.jsx';

const USER_KEY = 'qm_username';
const CURRENT_KEY = 'qm_current_attempt';

// Only /quiz/<id> is a real URL; everything else lives at /.
const parsePath = () => {
  const m = /^\/quiz\/([^/]+)\/?$/.exec(window.location.pathname);
  if (m) return { name: 'quiz', quizId: decodeURIComponent(m[1]) };
  if (/^\/leaderboard\/?$/.test(window.location.pathname))
    return { name: 'leaderboard', quizId: new URLSearchParams(window.location.search).get('quiz') || '' };
  if (window.location.pathname === '/') return { name: 'library' };
  return { name: 'notfound' };
};

export function Err({ error }) {
  return error ? <p className="error" role="alert" aria-live="polite">{errorText(error)}</p> : null;
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [healthErr, setHealthErr] = useState(null);
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(!!localStorage.getItem(USER_KEY));
  const [restoreErr, setRestoreErr] = useState(null);
  const [view, setViewRaw] = useState(parsePath);

  function setView(v) {
    let path = '/';
    if (v.name === 'quiz') path = '/quiz/' + encodeURIComponent(v.quizId);
    if (v.name === 'leaderboard') path = '/leaderboard' + (v.quizId ? '?quiz=' + encodeURIComponent(v.quizId) : '');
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
    api('/players', { method: 'POST', body: { username: stored } })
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

  function play(attemptId) {
    localStorage.setItem(CURRENT_KEY, attemptId);
    setView({ name: 'play', attemptId });
  }

  function go(name) {
    localStorage.removeItem(CURRENT_KEY);
    setView({ name });
  }

  let body;
  if (checking) body = <p role="status">Loading...</p>;
  else if (!user) body = <Login onLogin={login} initialError={restoreErr} />;
  else if (view.name === 'play')
    body = (
      <Play
        key={view.attemptId}
        attemptId={view.attemptId}
        onFinished={(result) => {
          localStorage.removeItem(CURRENT_KEY);
          setView({ name: 'results', result });
        }}
        onLeave={() => go('library')}
      />
    );
  else if (view.name === 'quiz')
    body = <QuizPage key={view.quizId} quizId={view.quizId} user={user} onPlay={play} onLibrary={() => go('library')} />;
  else if (view.name === 'notfound')
    body = <NotFound title="Page not found" onLibrary={() => go('library')} />;
  else if (view.name === 'results') body = <Results result={view.result} go={go} />;
  else if (view.name === 'edit') body = <Edit key={view.quizId} quizId={view.quizId} onBack={() => go('library')} />;
  else if (view.name === 'leaderboard') body = <Leaderboard user={user} quizId={view.quizId || ''} onSelect={(id) => setView({ name: 'leaderboard', quizId: id })} />;
  else if (view.name === 'me') body = <History user={user} onPlay={play} />;
  else body = <Library user={user} health={health} onPlay={play}
      onEdit={(quizId) => setView({ name: 'edit', quizId })} onBoard={(quizId) => setView({ name: 'leaderboard', quizId })} />;

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand"><Ico n="mark" size={30} /><span>The Quizmaster</span></div>
        {user && (
          <nav aria-label="Main">
            <button type="button" onClick={() => go('library')} aria-current={view.name === 'library' ? 'page' : undefined}><Ico n="library" />Library</button>
            <button type="button" onClick={() => go('leaderboard')} aria-current={view.name === 'leaderboard' ? 'page' : undefined}><Ico n="board" />Leaderboard</button>
            <button type="button" onClick={() => go('me')} aria-current={view.name === 'me' ? 'page' : undefined}><Ico n="history" />My history</button>
            <div className="side-foot">
              <Bell viewKey={view.name} onEdit={(quizId) => setView({ name: 'edit', quizId })} onBoard={(quizId) => setView({ name: 'leaderboard', quizId })} />
              <span className="who">
                <span className="whoname">Playing as <strong>{user}</strong>{' '}</span>
                <button type="button" className="link" onClick={logout}><Ico n="user" />Switch user</button>
              </span>
            </div>
          </nav>
        )}
      </aside>
      <div className="content">
        {health?.ai_mode === 'stub' && <p className="notice">Demo mode (no AI key): questions are generated without AI.</p>}
        {healthErr && <p className="error" role="alert">Server health check failed: {errorText(healthErr)}</p>}
        <main>{body}</main>
        <Footer />
      </div>
    </div>
  );
}

export function NotFound({ title, onLibrary }) {
  return (
    <section className="card">
      <h2>{title}</h2>
      <p>The link may be mistyped, or the quiz may have been removed.</p>
      <button type="button" onClick={onLibrary}>Back to library</button>
    </section>
  );
}

function Footer() {
  const [health, setHealth] = useState(null);
  const [costs, setCosts] = useState(null);
  useEffect(() => {
    api('/health').then(setHealth, () => {});
    api('/costs').then(setCosts, () => {});
  }, []);
  const spent = costs?.providers?.reduce((n, p) => n + p.spent_usd, 0);
  const budget = costs?.providers?.reduce((n, p) => n + p.budget_usd, 0);
  return (
    <footer className="site">
      <p>
        AI mode: {health ? (health.ai_mode === 'live' ? 'live' : 'demo (no AI key)') : 'unknown'}
        {spent != null && <> | AI spend ${spent.toFixed(2)} of ${budget.toFixed(2)} budget</>}
      </p>
      <p>Each upload becomes a quiz in a shared library.</p>
    </footer>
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
      const p = await api('/players', { method: 'POST', body: { username: name } });
      onLogin(p.username);
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="card">
      <h2>Pick a username</h2>
      <p>3-20 characters: letters, digits, _ or -. No password: anyone using the same name is the same player.</p>
      <label htmlFor="username">Username</label>
      <input id="username" value={name} onChange={(e) => setName(e.target.value)} autoComplete="username" required
        aria-describedby={err ? 'username-err' : undefined} />
      <button type="submit" disabled={busy || !name.trim()}>{busy ? 'Checking...' : 'Continue'}</button>
      <div id="username-err"><Err error={err} /></div>
    </form>
  );
}

function Results({ result, go }) {
  return (
    <section className="card">
      <h2>Results{result.display_name ? ` for ${result.display_name}` : ''}</h2>
      <p className="score">
        Score: {result.correct} / {result.total}
      </p>
      <p>Hints used: {result.hints_used}</p>
      {result.verdict && (
        <blockquote>
          <p>{result.verdict}</p>
          {result.quizmaster && <footer>{result.quizmaster.name}</footer>}
        </blockquote>
      )}
      <button type="button" onClick={() => go('library')}>Back to library</button>{' '}
      <button type="button" onClick={() => go('leaderboard')}>Overall leaderboard</button>
      <QuizBoard quizId={result.quiz_id} mine={result.display_name} />
    </section>
  );
}

function Leaderboard({ user, quizId, onSelect }) {
  const [quizzes, setQuizzes] = useState([]);
  const [qErr, setQErr] = useState(null);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    api('/quizzes').then((d) => setQuizzes(d.quizzes.filter((q) => q.status === 'ready')), setQErr);
  }, []);
  useEffect(() => {
    setData(null);
    setErr(null);
    api(quizId ? `/quizzes/${encodeURIComponent(quizId)}/leaderboard?limit=50` : '/leaderboard?limit=50').then(setData, setErr);
  }, [quizId]);
  const label = (q) =>
    quizzes.filter((o) => o.title === q.title).length > 1 ? `${q.title} (${new Date(q.created_at).toLocaleString()})` : q.title;
  const known = !quizId || quizzes.some((q) => q.id === quizId);
  return (
    <section>
      <h2>Leaderboard</h2>
      <label htmlFor="board">Leaderboard</label>{' '}
      <select id="board" value={quizId} onChange={(e) => onSelect(e.target.value)}>
        <option value="">Overall (all quizzes)</option>
        {quizzes.map((q) => <option key={q.id} value={q.id}>{label(q)}</option>)}
        {!known && !qErr && quizzes.length > 0 && <option value={quizId}>Selected quiz</option>}
      </select>
      <Err error={qErr} />
      {!quizId && <p>Total correct answers across all quizzes, counting your best attempt per quiz. Uploaders of a quiz are not ranked on it.</p>}
      <Err error={err} />
      {!data && !err && <p>Loading...</p>}
      {data && data.entries.length === 0 && <p>{quizId ? 'No attempts on this quiz yet.' : 'No scores yet.'} Play a quiz from the library to get on the board.</p>}
      {data && data.entries.length > 0 && (quizId ? <QuizTable entries={data.entries} mine={user} /> : (
        <div className="scroll"><table>
          <thead>
            <tr><th>Rank</th><th>Player</th><th>Correct</th><th>Quizzes played</th><th>Attempts</th></tr>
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

function History({ user, onPlay }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    api('/players/' + encodeURIComponent(user)).then(setData, setErr);
  }, [user]);
  return (
    <section>
      <h2>My history</h2>
      <Err error={err} />
      {!data && !err && <p>Loading...</p>}
      {data && (
        <>
          <p>
            {data.total_correct} correct answers over {data.quizzes_played} quizzes.
          </p>
          {data.attempts.length === 0 ? (
            <p>No quizzes played yet. Pick one in the library to start.</p>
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
                        {a.counts_for_leaderboard === false && <small> (doesn't count — your own upload)</small>}
                      </td>
                      <td>{a.correct} / {a.total}</td>
                      <td>{a.hints_used}</td>
                      <td>{a.finished ? 'Finished' : 'In progress'}</td>
                      <td>{new Date(a.started_at).toLocaleString()}</td>
                      <td>
                        {local ? (
                          <button type="button" onClick={() => onPlay(local)}>{a.finished ? 'View result' : 'Resume'}</button>
                        ) : (
                          !a.finished && <small>Started in another browser</small>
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
  useEffect(() => {
    api(`/quizzes/${quizId}/leaderboard?limit=50`).then(setData, setErr);
  }, [quizId]);
  return (
    <section>
      <h3>Leaderboard for this quiz</h3>
      <Err error={err} />
      {!data && !err && <p>Loading...</p>}
      {data && data.entries.length === 0 && <p>No attempts on this quiz yet.</p>}
      {data && data.entries.length > 0 && <QuizTable entries={data.entries} mine={mine} />}
    </section>
  );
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
                <td>{e.display_name}{!e.counts_for_leaderboard && <small> (owner, not ranked)</small>}</td>
                <td>{e.correct} / {e.total}</td>
                <td>{e.hints_used}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
    </>
  );
}
