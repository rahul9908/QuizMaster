import { useEffect, useState } from 'react';
import { api, ApiError, getToken, locationText, markDone } from './api.js';
import { Err } from './App.jsx';

export default function Play({ attemptId, onFinished, onLeave }) {
  const token = getToken(attemptId);
  const [att, setAtt] = useState(null);
  const [loadErr, setLoadErr] = useState(token ? null : new ApiError(404, 'ATTEMPT_NOT_FOUND'));
  const [idx, setIdx] = useState(0);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(null); // 'hint' | 'answer' | 'finish'
  const [err, setErr] = useState(null);

  async function load() {
    try {
      const a = await api(`/attempts/${attemptId}`, { token });
      if (a.finished) return finish(a);
      setAtt(a);
      const first = a.questions.findIndex((q) => !q.answer);
      setIdx(first === -1 ? 0 : first);
      setLoadErr(null);
    } catch (e) {
      setLoadErr(e);
    }
  }

  useEffect(() => {
    if (token) load();
  }, []);

  async function finish(a = att) {
    setBusy('finish');
    setErr(null);
    try {
      const r = await api(`/attempts/${attemptId}/finish`, { method: 'POST', token });
      markDone(attemptId);
      onFinished({ ...r, quizmaster: a?.quizmaster });
    } catch (e) {
      setErr(e);
      setBusy(null);
    }
  }

  function patchQuestion(id, fn) {
    setAtt((a) => ({ ...a, questions: a.questions.map((q) => (q.id === id ? fn(q) : q)) }));
  }

  async function hint(q) {
    setBusy('hint');
    setErr(null);
    try {
      const h = await api(`/attempts/${attemptId}/questions/${q.id}/hint`, { method: 'POST', token });
      patchQuestion(q.id, (x) => ({ ...x, hints: [...(x.hints || []), { level: h.level, text: h.text }] }));
      setAtt((a) => ({ ...a, hints_remaining: h.hints_remaining }));
    } catch (e) {
      setErr(e);
      if (e.code === 'HINT_LIMIT_REACHED') setAtt((a) => ({ ...a, hints_remaining: 0 }));
    } finally {
      setBusy(null);
    }
  }

  async function answer(e, q) {
    e.preventDefault();
    if (selected === null) return;
    setBusy('answer');
    setErr(null);
    try {
      const r = await api(`/attempts/${attemptId}/answers`, {
        method: 'POST',
        token,
        body: { question_id: q.id, selected_index: selected },
      });
      patchQuestion(q.id, (x) => ({ ...x, answer: r }));
    } catch (e2) {
      setErr(e2);
      if (e2.code === 'ALREADY_ANSWERED') load(); // show the stored result
      if (e2.code === 'ATTEMPT_FINISHED') finish();
    } finally {
      setBusy(null);
    }
  }

  function goTo(i) {
    setIdx(i);
    setSelected(null);
    setErr(null);
  }

  if (loadErr)
    return (
      <section className="card">
        <Err error={loadErr} />
        <button type="button" onClick={onLeave}>Back to library</button>
      </section>
    );
  if (!att) return <p>Loading quiz...</p>;

  const q = att.questions[idx];
  const total = att.questions.length;
  const answered = att.questions.filter((x) => x.answer).length;
  const a = q.answer;

  return (
    <section className="play">
      <div className="card">
        <h2>{att.quizmaster.name}</h2>
        <p className="meta">Playing as {att.display_name}</p>
        <blockquote>
          <p>{att.quizmaster.intro}</p>
        </blockquote>
      </div>

      <form className="card" onSubmit={(e) => answer(e, q)}>
        <div className="progress" aria-hidden="true"><div style={{ width: `${(q.number / total) * 100}%` }} /></div>
        <p className="meta">
          Question {q.number} of {total} - answered {answered}/{total} - source: {locationText(q.source_location)}
        </p>
        <fieldset disabled={!!a || busy === 'answer'}>
          <legend className="question">{q.text}</legend>
          {q.options.map((opt, i) => {
            let cls = 'choice';
            if (a && i === a.correct_index) cls += ' correct';
            else if (a && i === a.selected_index) cls += ' wrong';
            return (
              <label key={i} className={cls}>
                <input
                  type="radio"
                  name={`opt-${q.id}`}
                  checked={a ? a.selected_index === i : selected === i}
                  onChange={() => setSelected(i)}
                />
                <span>
                  {opt}
                  {a && i === a.correct_index && ' (correct answer)'}
                  {a && i === a.selected_index && i !== a.correct_index && ' (your answer)'}
                </span>
              </label>
            );
          })}
        </fieldset>

        {q.hints?.length > 0 && (
          <ol className="hints" aria-label="Hints">
            {q.hints.map((h) => (
              <li key={h.level}>Hint {h.level}: {h.text}</li>
            ))}
          </ol>
        )}

        {!a && (
          <p>
            <button type="submit" disabled={selected === null || !!busy}>{busy === 'answer' ? 'Checking...' : 'Submit answer'}</button>{' '}
            {att.hints_total > 0 && (
              <button type="button" onClick={() => hint(q)} disabled={!!busy || att.hints_remaining <= 0}>
                {busy === 'hint' ? 'Getting hint...' : `Hint (${att.hints_remaining} of ${att.hints_total} left)`}
              </button>
            )}
          </p>
        )}

        <div aria-live="polite">
          {a && (
            <div className={a.correct ? 'result ok' : 'result bad'}>
              <p className="verdict">{a.correct ? 'Correct!' : 'Incorrect.'} The answer is: {q.options[a.correct_index]}</p>
              <p>Source ({locationText(a.source_location || q.source_location)}):</p>
              <blockquote className="quote">
                <p>{a.source_quote}</p>
              </blockquote>
              {a.reaction && (
                <blockquote>
                  <p>{a.reaction}</p>
                  <footer>{att.quizmaster.name}</footer>
                </blockquote>
              )}
            </div>
          )}
        </div>
        <Err error={err} />
      </form>

      <nav className="card" aria-label="Questions">
        <button type="button" onClick={() => goTo(idx - 1)} disabled={idx === 0 || !!busy}>Previous</button>{' '}
        <button type="button" onClick={() => goTo(idx + 1)} disabled={idx === total - 1 || !!busy}>Next</button>{' '}
        <button
          type="button"
          disabled={!!busy}
          onClick={() => {
            if (answered < total && !window.confirm(`${total - answered} unanswered questions will count as wrong. Finish now?`)) return;
            finish();
          }}
        >
          {busy === 'finish' ? 'Finishing...' : answered === total ? 'See results' : 'Finish quiz'}
        </button>{' '}
        <button type="button" onClick={onLeave} disabled={!!busy}>Leave (resume later)</button>
      </nav>
    </section>
  );
}
