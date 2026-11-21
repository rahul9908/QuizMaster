import { useEffect, useRef, useState } from 'react';
import { api, getToken, locationText } from './api.js';
import Ico from './icons.jsx';

const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const CALM = "Let's pause for a moment. Ask me again shortly.";
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

// Local feedback from the finished attempt; the server already decided correctness.
function feedback(qs) {
  const missed = qs.filter((q) => !q.answer?.correct);
  const got = qs.length - missed.length;
  if (!missed.length) return `Perfect: ${got} of ${qs.length}. Well done.`;
  const list = missed.map((q) => `Q${q.number} "${short(q.text, 60)}" (${locationText(q.source_location)})`).join('; ');
  return `You got ${got} of ${qs.length}. You missed ${list}. Tap any question below and I'll explain it.`;
}
const short = (t, n) => (t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t);

export default function QuizChat({ attemptId, voice, onMood, name }) {
  const [qs, setQs] = useState(null);
  const [log, setLog] = useState([]);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false); // no questions left
  const [listening, setListening] = useState(false);
  const logRef = useRef(null);
  const rec = useRef(null);
  const sendRef = useRef(null);
  const nextId = useRef(0);

  useEffect(() => {
    api(`/attempts/${attemptId}`, { token: getToken(attemptId) }).then((a) => setQs(a.questions || [])).catch(() => setQs([]));
    return () => rec.current?.abort();
  }, [attemptId]);

  useEffect(() => { // scroll the log itself, never the page
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log, busy]);

  const add = (who, msg, sources) => setLog((l) => [...l, { id: nextId.current++, who, msg, sources }]);

  async function send(message, questionId) {
    message = (message || '').trim();
    if (!message || busy || done) return;
    setText('');
    add('me', message);
    setBusy(true);
    onMood?.('thinking');
    let mood = 'idle';
    try {
      const r = await api(`/attempts/${attemptId}/chat`, {
        method: 'POST', token: getToken(attemptId),
        body: questionId ? { message, question_id: questionId } : { message },
      });
      add('qm', r.reply, r.sources);
      if (r.kind === 'answer') mood = 'happy';
      if (r.remaining === 0) setDone(true);
      voice?.speak(r.reply, 'neutral', { replyId: r.reply_id });
    } catch (e) {
      if (e.status === 429 && e.details?.limit === 'chat_attempt') {
        add('qm', e.details.reply || CALM);
        setDone(true);
      } else add('qm', CALM);
    }
    onMood?.(mood);
    setBusy(false);
  }
  sendRef.current = send;

  function toggleMic() {
    if (listening) { rec.current?.stop(); return; }
    voice?.stop();
    const r = new SR();
    r.lang = navigator.language || 'en-US';
    r.interimResults = true;
    let final = '';
    let failed = false;
    r.onresult = (ev) => {
      let fin = '';
      let all = '';
      for (const res of ev.results) {
        all += res[0].transcript;
        if (res.isFinal) fin += res[0].transcript;
      }
      final = fin;
      setText(all.slice(0, 300));
    };
    r.onerror = () => { failed = true; };
    r.onend = () => {
      setListening(false);
      rec.current = null;
      if (failed || !final.trim()) return;
      sendRef.current(final.slice(0, 300));
    };
    rec.current = r;
    try { r.start(); setListening(true); } catch { rec.current = null; }
  }

  if (!qs) return <div className="chat" aria-busy="true"><p className="meta">Loading chat...</p></div>;
  const off = busy || done;

  return (
    <div className={`chat${busy ? ' ai-working' : ''}`}>
      <h3>Ask the quizmaster</h3>
      <div className="chat-chips">
        <button type="button" className="ghost" disabled={off} onClick={() => add('qm', feedback(qs))}>How did I do?</button>
      </div>
      {qs.length > 0 && (
        <ul className="chat-missed" aria-label="Your questions">
          {qs.map((q) => (
            <li key={q.id} className={q.answer?.correct ? 'right' : 'wrong'}>
              <button type="button" className="ghost" disabled={off} title={q.text}
                aria-label={`Question ${q.number}, ${q.answer?.correct ? 'correct' : 'wrong'}: explain`}
                onClick={() => send(`Explain question ${q.number}: ${q.text}`.slice(0, 300), q.id)}>
                <span className="chat-mark" aria-hidden="true">{q.answer?.correct ? <Ico n="check" size={16} /> : '✕'}</span>
                <span className="chat-qn">Q{q.number}</span>
                <span className="chat-qt">{short(q.text, 110)}</span>
                <span className="chat-qx">Explain</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="chat-log" ref={logRef} aria-live="polite" tabIndex={0} aria-label="Chat with the quizmaster">
        {log.map((m) => (
          <div key={m.id} className={`chat-msg ${m.who}`}>
            {m.who === 'qm' && <span className="chat-who">{name || 'Quizmaster'}</span>}
            <p>{m.msg}</p>
            {m.sources?.length > 0 && (
              <small className="chat-src">{m.sources.map((s) => cap(locationText(s))).filter(Boolean).join(', ')}</small>
            )}
          </div>
        ))}
        {busy && <div className="chat-msg qm"><p className="meta">Thinking...</p></div>}
      </div>
      {done && <small className="chat-note">No questions left for this attempt.</small>}
      <form className="chat-form" onSubmit={(e) => { e.preventDefault(); send(text); }}>
        <input type="text" value={text} maxLength={300} placeholder="Ask about the document" disabled={done}
          aria-label="Your question" onChange={(e) => setText(e.target.value)} />
        {SR && (
          <button type="button" className={`ghost chat-mic${listening ? ' on' : ''}`} onClick={toggleMic} disabled={done || (busy && !listening)}
            aria-pressed={listening} aria-label={listening ? 'Stop listening' : 'Ask by voice'}>
            <Ico n="mic" />
          </button>
        )}
        <button type="submit" className="primary" disabled={off || !text.trim()} aria-label="Send" title={!text.trim() ? 'Type a question first' : 'Send'}><Ico n="send" /></button>
      </form>
    </div>
  );
}
