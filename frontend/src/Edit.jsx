import Ico from './icons.jsx';
import { useEffect, useState } from 'react';
import { api, getEditKey, locationText, regenErrorText } from './api.js';
import { Err } from './App.jsx';
import { Btn, Owner, Skel, Tip, Working } from './ui.jsx';
import { CopyLink } from './Library.jsx';

const ISSUES = {
  quote_not_found: ['quote', 'This quote was not found in the document. Copy it exactly from the source.'],
  bad_options: ['options', 'Need 4 different, non-empty options.'],
  bad_correct_index: ['correct', 'Pick which option is correct.'],
  hint_reveals_answer: ['hints', 'A hint contains the correct answer text. Reword it.'],
  bad_hints: ['hints', 'Need 3 non-empty hints.'],
  empty_text: ['text', 'The question text cannot be empty.'],
  too_long: ['text', 'Something is too long. Shorten the text, options, hints or quote.'],
};

export default function Edit({ quizId, onBack }) {
  const key = getEditKey(quizId);
  const [data, setData] = useState(null);
  const [stats, setStats] = useState(null);
  const [err, setErr] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(null); // 'all' or question id
  const [editing, setEditing] = useState(null);

  async function load() {
    try {
      const [d, s] = await Promise.all([
        api(`/quizzes/${quizId}/edit`, { editKey: key }),
        api(`/quizzes/${quizId}/stats`, { editKey: key }),
      ]);
      setData(d);
      setStats(s);
      return true;
    } catch (e) {
      setErr(e);
      return false;
    }
  }

  useEffect(() => {
    if (key) load();
  }, []);

  // Poll while a whole-quiz regeneration runs.
  const regenerating = data?.quiz.regenerating;
  useEffect(() => {
    if (!regenerating) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [regenerating]);

  // Shared error handling for owner actions: stale/busy states reload the list.
  async function run(id, fn, okMsg) {
    setBusy(id);
    setErr(null);
    setNotice(null);
    try {
      await fn();
      if (okMsg) setNotice(okMsg);
      await load();
      return true;
    } catch (e) {
      setErr(e);
      if (e.code === 'QUESTION_NOT_FOUND' || e.code === 'QUIZ_BUSY') {
        await load();
        setEditing(null);
      }
      return false;
    } finally {
      setBusy(null);
    }
  }

  const post = (path) => api(`/quizzes/${quizId}${path}`, { method: 'POST', editKey: key });

  function regenAll() {
    if (!window.confirm('Regenerate the whole quiz? New attempts get new questions; scores are kept. Uses AI budget.')) return;
    run('all', () => post('/regenerate'), 'Regeneration started. The current version stays playable until it finishes.');
  }

  async function deleteQuiz() {
    if (!window.confirm('Delete this quiz for everyone? Its questions, attempts and scores are removed. This cannot be undone.')) return;
    setBusy('delete');
    setErr(null);
    try {
      await api(`/quizzes/${quizId}`, { method: 'DELETE', editKey: key });
      localStorage.removeItem('qm_editkey:' + quizId);
      onBack();
    } catch (e) {
      setErr(e);
      setBusy(null);
    }
  }

  if (!key)
    return (
      <section className="card">
        <p className="error">This browser does not hold the edit key for this quiz, so it cannot edit it.</p>
        <Btn icon="back" onClick={onBack}>Library</Btn>
      </section>
    );

  const q = data?.quiz;
  const locked = !!busy || regenerating;

  return (
    <section className={regenerating || busy === 'all' ? 'ai-working' : undefined}>
      <p><Btn variant="ghost" icon="back" onClick={onBack}>Library</Btn></p>
      <div className="headrow"><h2>Edit{q ? `: ${q.title}` : ''}</h2><Owner /></div>
      <Err error={err} />
      {!data && !err && <Skel rows={4} />}
      {notice && <p className="ok" aria-live="polite">{notice}</p>}
      {q && (
        <>
          <p className="meta">Version {q.version} <Tip text="Edits never change existing scores; players mid-quiz keep their original questions." /></p>
          {regenerating && <p className="notice">Regenerating. Editing is paused.</p>}
          {(regenerating || busy === 'all') && <Working text="AI is regenerating…" />}
          {q.last_regen_error && !regenerating && (
            <p className="error">Regeneration failed: {regenErrorText(q.last_regen_error)}. Previous version is live.</p>
          )}
          <p><CopyLink id={quizId} /></p>
          <HintSetting quiz={q} quizId={quizId} editKey={key} onSaved={load} />
          <p className="regen-row">
            <Btn icon="sparkles" onClick={regenAll} disabled={locked} title={locked ? 'Busy' : 'Replace all questions (uses AI budget)'}>{busy === 'all' ? 'Starting...' : 'Regenerate all'}</Btn>
            <button type="button" className="icon-del" onClick={deleteQuiz} disabled={locked}
              title={locked ? 'Busy' : 'Delete this quiz'} aria-label="Delete this quiz"><Ico n="trash" /></button>
          </p>
          <Stats stats={stats} />
          <h3>Questions</h3>
          <ol className="editlist">
            {data.questions.map((x) =>
              editing === x.id ? (
                <li key={x.id} className="card">
                  <EditForm
                    q={x}
                    quizId={quizId}
                    editKey={key}
                    onCancel={() => setEditing(null)}
                    onSaved={() => { setEditing(null); setNotice('Question saved.'); load(); }}
                    onStale={() => { setEditing(null); load(); }}
                  />
                </li>
              ) : (
                <li key={x.id} className={'card' + (busy === x.id ? ' ai-working' : '')}>
                  <p><strong>{x.text}</strong></p>
                  <ul className="opts">
                    {x.options.map((o, i) => (
                      <li key={i} className={i === x.correct_index ? 'correct-opt' : undefined}>
                        {o}{i === x.correct_index && ' (correct)'}
                      </li>
                    ))}
                  </ul>
                  <p className="meta">Source ({locationText(x.source_location)}):</p>
                  <blockquote className="quote"><p>{x.source_quote}</p></blockquote>
                  <ol className="hints" aria-label="Hints">
                    {x.hints.map((h) => <li key={h.level}>{h.text}</li>)}
                  </ol>
                  <p>
                    <Btn icon="sparkles" disabled={locked} title={locked ? 'Busy' : undefined} onClick={() => run(x.id, () => post(`/questions/${x.id}/regenerate`), 'Question regenerated.')}>
                      {busy === x.id ? 'Working...' : 'Regenerate'}
                    </Btn>{' '}
                    <Btn icon="edit" disabled={locked} title={locked ? 'Busy' : undefined} onClick={() => { setErr(null); setNotice(null); setEditing(x.id); }}>Edit</Btn>
                  </p>
                  {busy === x.id && <Working text="AI is regenerating…" />}
                </li>
              ),
            )}
          </ol>
        </>
      )}
    </section>
  );
}

function EditForm({ q, quizId, editKey, onSaved, onStale, onCancel }) {
  const [text, setText] = useState(q.text);
  const [options, setOptions] = useState(q.options);
  const [correct, setCorrect] = useState(q.correct_index);
  const [hints, setHints] = useState(q.hints.map((h) => h.text));
  const [quote, setQuote] = useState(q.source_quote);
  const [f, setF] = useState({});
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setF({});
    setErr(null);
    setBusy(true);
    try {
      await api(`/quizzes/${quizId}/questions/${q.id}`, {
        method: 'PATCH',
        editKey,
        body: { text, options, correct_index: correct, hints, source_quote: quote },
      });
      onSaved();
    } catch (e2) {
      setBusy(false);
      if (e2.code === 'INVALID_QUESTION') {
        // Map each issue code to the field it belongs to.
        const m = {};
        for (const code of e2.details.issues || []) {
          const [field, msg] = ISSUES[code] || ['text', `Problem: ${code}`];
          m[field] = m[field] ? `${m[field]} ${msg}` : msg;
        }
        setF(m);
      } else if (e2.code === 'QUESTION_NOT_FOUND' || e2.code === 'QUIZ_BUSY') {
        setErr(e2);
        if (e2.code === 'QUESTION_NOT_FOUND') setTimeout(onStale, 1500);
      } else setErr(e2);
    }
  }

  const set = (arr, setArr, i) => (e) => setArr(arr.map((x, j) => (j === i ? e.target.value : x)));
  return (
    <form onSubmit={submit}>
      <label htmlFor="eq-text">Question text</label>
      <textarea id="eq-text" rows={2} value={text} onChange={(e) => setText(e.target.value)} />
      <FieldErr msg={f.text} />
      <fieldset>
        <legend>Options (select the correct one)</legend>
        {options.map((o, i) => (
          <div key={i} className="optrow">
            <input type="radio" name="eq-correct" checked={correct === i} onChange={() => setCorrect(i)} aria-label={`Option ${i + 1} is correct`} />
            <input value={o} aria-label={`Option ${i + 1}`} onChange={set(options, setOptions, i)} />
          </div>
        ))}
        <FieldErr msg={f.options} />
        <FieldErr msg={f.correct} />
      </fieldset>
      <fieldset>
        <legend>Hints (vague to specific)</legend>
        {hints.map((h, i) => (
          <div key={i} className="optrow">
            <input value={h} aria-label={`Hint ${i + 1}`} onChange={set(hints, setHints, i)} />
          </div>
        ))}
        <FieldErr msg={f.hints} />
      </fieldset>
      <label htmlFor="eq-quote">Source quote (must appear in the document)</label>
      <textarea id="eq-quote" rows={3} value={quote} onChange={(e) => setQuote(e.target.value)} />
      <FieldErr msg={f.quote} />
      <p>
        <Btn type="submit" variant="primary" icon="check" disabled={busy}>{busy ? 'Saving...' : 'Save'}</Btn>{' '}
        <Btn variant="ghost" onClick={onCancel} disabled={busy}>Cancel</Btn>
      </p>
      <Err error={err} />
    </form>
  );
}

function HintSetting({ quiz, quizId, editKey, onSaved }) {
  const [val, setVal] = useState(String(quiz.hints_per_attempt ?? 3));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const [ok, setOk] = useState(null);
  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    setOk(null);
    try {
      const r = await api(`/quizzes/${quizId}/settings`, { method: 'PATCH', editKey, body: { hints_per_attempt: Number(val) } });
      setOk(`Saved: ${r.hints_per_attempt} hints per attempt.`);
      onSaved();
    } catch (e2) {
      setErr(e2);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={save} className="card">
      <label htmlFor="hpa">Hints per player (0-3)</label>
      <input id="hpa" type="number" min="0" max="3" step="1" value={val} onChange={(e) => setVal(e.target.value)} required />{' '}
      <Btn type="submit" icon="check" disabled={busy}>{busy ? 'Saving...' : 'Save'}</Btn>
      <p className="meta">New attempts only.</p>
      {ok && <p className="ok" aria-live="polite">{ok}</p>}
      <Err error={err} />
    </form>
  );
}

function FieldErr({ msg }) {
  return msg ? <p className="error" role="alert">{msg}</p> : null;
}

function Stats({ stats: s }) {
  if (!s) return null;
  const pct = (v) => (v == null ? 'n/a' : `${Math.round(v)}%`);
  return (
    <div className="card">
      <h3>Stats</h3>
      <p>
        Attempts: {s.attempts} ({s.finished_attempts} finished) - Players: {s.unique_players} - Average score:{' '}
        {s.avg_correct == null ? 'n/a' : `${s.avg_correct} (${pct(s.avg_percent)})`}
      </p>
      <p>Hints used: {s.hints.total_used}{s.hints.avg_per_attempt != null && ` (${s.hints.avg_per_attempt} per attempt)`}</p>
      <p>
        Cost: ${s.cost.total_usd.toFixed(4)} (make ${s.cost.make_usd.toFixed(4)}, edit ${s.cost.edit_usd.toFixed(4)})
      </p>
      <div className="scroll"><table>
        <thead><tr><th>#</th><th>Question</th><th>Answered</th><th>Correct</th><th>Hints</th></tr></thead>
        <tbody>
          {s.questions.map((x) => (
            <tr key={x.id}>
              <td>{x.number}</td>
              <td>{x.text}</td>
              <td>{x.answered}</td>
              <td>
                <div className="bar" role="img" aria-label={`${pct(x.percent_correct)} correct`}>
                  <div style={{ width: `${x.percent_correct || 0}%` }} />
                </div>
                {pct(x.percent_correct)}
              </td>
              <td>{x.hints_used}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}
