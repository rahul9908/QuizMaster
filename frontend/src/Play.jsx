import { useEffect, useRef, useState } from 'react';
import { api, ApiError, getToken, locationText, markDone } from './api.js';
import { Err } from './App.jsx';
import { Btn, Skel, Working } from './ui.jsx';
import { QuizmasterStage, useVoice } from './Quizmaster.jsx';

export default function Play({ attemptId, onFinished, onLeave }) {
  const token = getToken(attemptId);
  const [att, setAtt] = useState(null);
  const [loadErr, setLoadErr] = useState(token ? null : new ApiError(404, 'ATTEMPT_NOT_FOUND'));
  const [idx, setIdx] = useState(0);
  const [selected, setSelected] = useState(null);
  const [busy, setBusy] = useState(null); // 'hint' | 'answer' | 'finish'
  const [err, setErr] = useState(null);
  const voice = useVoice(attemptId, att?.quizmaster?.id);
  const greeted = useRef(false);

  // Greet once the quiz has loaded (the Start click already counts as a user gesture for audio).
  useEffect(() => {
    if (!att || greeted.current || !voice.available) return;
    greeted.current = true;
    const cur = att.questions.find((x) => !x.answer);
    if (cur) voice.speak(att.quizmaster.intro, 'neutral');
  }, [att, voice.available]);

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
      if (r.reaction) voice.speak(r.reaction, r.correct ? 'happy' : 'sad');
    } catch (e2) {
      setErr(e2);
      if (e2.code === 'ALREADY_ANSWERED') load(); // show the stored result
      if (e2.code === 'ATTEMPT_FINISHED') finish();
    } finally {
      setBusy(null);
    }
  }

  function goTo(i) {
    voice.stop();
    setIdx(i);
    setSelected(null);
    setErr(null);
  }

  // Shortcuts: 1-4 select, Enter submit, H hint. Latest closure kept in a ref so the listener is bound once.
  const keys = useRef(null);
  keys.current = (e) => {
    if (!att || e.ctrlKey || e.metaKey || e.altKey) return;
    const cur = att.questions[idx];
    if (!cur || cur.answer || busy) return;
    const t = e.target;
    if (t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || (t.tagName === 'INPUT' && t.type !== 'radio')) return;
    if (/^[1-4]$/.test(e.key) && Number(e.key) <= cur.options.length) setSelected(Number(e.key) - 1);
    else if ((e.key === 'h' || e.key === 'H') && att.hints_total > 0 && att.hints_remaining > 0) hint(cur);
    else if (e.key === 'Enter' && selected !== null && t.tagName !== 'BUTTON') answer({ preventDefault() {} }, cur);
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    const on = (e) => keys.current(e);
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, []);

  if (loadErr)
    return (
      <section className="card">
        <Err error={loadErr} />
        <Btn icon="back" onClick={onLeave}>Library</Btn>
      </section>
    );
  if (!att) return <section className="card ai-working"><Skel rows={5} label="Loading quiz" /><Working text="Starting your quiz…" /></section>;

  const q = att.questions[idx];
  const total = att.questions.length;
  const answered = att.questions.filter((x) => x.answer).length;
  const a = q.answer;
  // Streak of correct answers ending at this question (by question order).
  let streak = 0;
  for (let i = idx; i >= 0 && att.questions[i].answer?.correct; i--) streak++;
  const mood = a ? (a.correct ? (streak >= 3 ? 'excited' : 'happy') : 'sad')
    : busy === 'hint' || selected !== null ? 'thinking' : 'idle';
  const line = a ? a.reaction || (a.correct ? 'Correct!' : 'Not quite.') : att.quizmaster.intro;

  return (
    <section className="play">
      <div className="card qm-card">
        <QuizmasterStage persona={att.quizmaster.id} name={att.quizmaster.name} line={line} mood={mood} voice={voice} />
      </div>

      <form className="card" onSubmit={(e) => answer(e, q)}>
        <div className="progress" aria-hidden="true"><div style={{ width: `${(q.number / total) * 100}%` }} /></div>
        <p className="meta">
          Question {q.number}/{total} - {locationText(q.source_location)}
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
                  {a && i === a.correct_index && ' ✓ (correct)'}
                  {a && i === a.selected_index && i !== a.correct_index && ' ✕ (yours)'}
                </span>
                {!a && i < 4 && <kbd aria-hidden="true">{i + 1}</kbd>}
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
          <div className="actions">
            <Btn type="submit" variant="primary" icon="check" disabled={selected === null || !!busy}
              title={selected === null ? 'Select an answer first' : 'Enter'}>{busy === 'answer' ? 'Checking...' : 'Submit'} <kbd aria-hidden="true">Enter</kbd></Btn>
            {att.attempt_number > 1 && <p className="meta">Practice round: not ranked, no hints. Your first attempt is the one that counts.</p>}
            {att.hints_total > 0 && (
              <Btn icon="hint" onClick={() => hint(q)} disabled={!!busy || att.hints_remaining <= 0}
                title={att.hints_remaining <= 0 ? 'No hints left' : 'Press H'}
                aria-label={`Hint, ${att.hints_remaining} of ${att.hints_total} left`}>
                {busy === 'hint' ? 'Getting hint...' : `Hint ${att.hints_remaining}/${att.hints_total}`} <kbd aria-hidden="true">H</kbd>
              </Btn>
            )}
          </div>
        )}

        <div aria-live="polite">
          {a && (
            <div className={a.correct ? 'result ok' : 'result bad'}>
              <p className="verdict">{a.correct ? 'Correct!' : 'Incorrect.'} Answer: {q.options[a.correct_index]}</p>
              <p className="meta">Source - {locationText(a.source_location || q.source_location)}</p>
              <blockquote className="quote">
                <p>{a.source_quote}</p>
              </blockquote>
            </div>
          )}
        </div>
        <Err error={err} />
      </form>

      <nav className="card" aria-label="Questions">
        <Btn icon="back" onClick={() => goTo(idx - 1)} disabled={idx === 0 || !!busy} title={idx === 0 ? 'This is the first question' : undefined}>Prev</Btn>
        <Btn icon="next" onClick={() => goTo(idx + 1)} disabled={idx === total - 1 || !!busy} title={idx === total - 1 ? 'This is the last question' : undefined}>Next</Btn>
        <Btn
          variant={answered === total ? 'primary' : undefined}
          icon="flag"
          disabled={!!busy}
          onClick={() => {
            if (answered < total && !window.confirm(`${total - answered} unanswered questions will count as wrong. Finish now?`)) return;
            finish();
          }}
        >
          {busy === 'finish' ? 'Finishing...' : answered === total ? 'Results' : 'Finish'}
        </Btn>
        <Btn variant="ghost" onClick={onLeave} disabled={!!busy} title="Leave and resume later">Leave</Btn>
      </nav>
    </section>
  );
}
