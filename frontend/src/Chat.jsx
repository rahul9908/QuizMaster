import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api, getToken, locationText } from './api.js';
import Ico from './icons.jsx';
import { Character } from './Quizmaster.jsx';

const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const CALM = "Let's pause for a moment. Ask me again shortly.";
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

// Local feedback from the finished attempt; the server already decided correctness.
function feedback(qs) {
  const missed = qs.filter((q) => !q.answer?.correct);
  const got = qs.length - missed.length;
  if (!missed.length) return `Perfect: ${got} of ${qs.length}. Well done.`;
  const list = missed.map((q) => `Q${q.number} "${short(q.text, 60)}" (${locationText(q.source_location)})`).join('; ');
  return `You got ${got} of ${qs.length}. You missed ${list}. Tap a question below and I'll explain it.`;
}
const short = (t, n) => (t.length > n ? t.slice(0, n - 1).trimEnd() + '…' : t);

export default function QuizChat({ attemptId, voice, onMood, name, persona }) {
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
  // Voice mode (hands-free). Loop state lives in refs: the recognition and await callbacks outlive renders.
  const [vOpen, setVOpen] = useState(false);
  const [vState, setVState] = useState('paused'); // listening | thinking | speaking | paused
  const [you, setYou] = useState('');
  const [said, setSaid] = useState('');
  const [lastMood, setLastMood] = useState('idle');
  const active = useRef(false);
  const misses = useRef(0);
  const tok = useRef(0); // bumped on interrupt/pause/close: an older turn must not continue
  const voiceRef = useRef(voice);
  voiceRef.current = voice;
  const loop = useRef({});
  const talkBtn = useRef(null);
  const dlg = useRef(null);

  useEffect(() => {
    api(`/attempts/${attemptId}`, { token: getToken(attemptId) }).then((a) => setQs(a.questions || [])).catch(() => setQs([]));
    return () => { active.current = false; rec.current?.abort(); };
  }, [attemptId]);

  useEffect(() => { // scroll the log itself, never the page
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log, busy]);

  const add = (who, msg, sources) => setLog((l) => [...l, { id: nextId.current++, who, msg, sources }]);

  // Returns what voice mode needs: the spoken line's promise and whether the loop should stop.
  async function send(message, questionId, byVoice = false) {
    const quiet = { speech: Promise.resolve(), stop: true };
    message = (message || '').trim();
    if (!message || busy || done) return { ...quiet, reply: '' };
    const say = (t, o) => (byVoice && !active.current ? Promise.resolve() : voice?.speak(t, 'neutral', o));
    setText('');
    add('me', message);
    setBusy(true);
    onMood?.('thinking');
    let mood = 'idle';
    let out = quiet;
    try {
      const r = await api(`/attempts/${attemptId}/chat`, {
        method: 'POST', token: getToken(attemptId),
        body: questionId ? { message, question_id: questionId } : { message },
      });
      add('qm', r.reply, r.sources);
      if (r.kind === 'answer') mood = 'happy';
      if (r.remaining === 0) setDone(true);
      out = { reply: r.reply, stop: r.remaining === 0, speech: say(r.reply, { replyId: r.reply_id }) };
    } catch (e) {
      const limit = e.status === 429 && e.details?.limit === 'chat_attempt';
      const line = (limit && e.details.reply) || CALM;
      add('qm', line);
      if (limit) setDone(true);
      // local: arbitrary text is refused by /speech, so these lines use the browser voice
      out = { reply: line, stop: true, speech: byVoice ? say(line, { local: true }) : Promise.resolve() };
    }
    onMood?.(mood);
    setLastMood(mood);
    setBusy(false);
    return out;
  }
  sendRef.current = send;

  function stopRec() {
    const r = rec.current;
    rec.current = null; // its onend is then ignored
    r?.abort();
  }

  function listen() {
    if (!active.current) return;
    voiceRef.current?.stop(); // never listen while the quizmaster speaks
    const r = new SR();
    r.lang = navigator.language || 'en-US';
    r.interimResults = true;
    let final = '';
    let failed = '';
    r.onresult = (ev) => {
      let fin = '';
      let all = '';
      for (const res of ev.results) {
        all += res[0].transcript;
        if (res.isFinal) fin += res[0].transcript;
      }
      final = fin;
      setYou(all.slice(0, 300));
    };
    r.onerror = (e) => { failed = e.error || 'error'; };
    r.onend = () => {
      if (rec.current !== r) return; // aborted or replaced
      rec.current = null;
      if (!active.current) return;
      if (failed && failed !== 'no-speech' && failed !== 'aborted') { setVState('paused'); return; }
      const t = final.trim();
      if (!t) {
        if (++misses.current > 2) setVState('paused');
        else loop.current.listen();
        return;
      }
      misses.current = 0;
      loop.current.turn(t);
    };
    rec.current = r;
    setYou('');
    try { r.start(); setVState('listening'); } catch { rec.current = null; setVState('paused'); }
  }

  async function turn(text) {
    const my = ++tok.current;
    setVState('thinking');
    setYou(text.slice(0, 300));
    setSaid('');
    const r = await sendRef.current(text.slice(0, 300), undefined, true);
    if (my !== tok.current || !active.current) return;
    setSaid(r.reply || '');
    setVState('speaking');
    const t0 = Date.now();
    await r.speech; // resolves when the line ends, is interrupted, or at once if nothing plays
    if (my !== tok.current || !active.current) return;
    if (r.stop) { setVState('paused'); return; }
    if (Date.now() - t0 < 400 && r.reply) await new Promise((res) => setTimeout(res, 1500)); // muted: leave time to read
    if (my !== tok.current || !active.current) return;
    loop.current.listen();
  }
  loop.current = { listen, turn };

  function openVoice() {
    voice?.stop();
    stopRec();
    active.current = true;
    misses.current = 0;
    setYou('');
    setSaid('');
    setVOpen(true);
    listen();
  }

  function closeVoice() {
    active.current = false;
    tok.current++;
    stopRec();
    voice?.stop();
    setListening(false);
    setVOpen(false);
    setTimeout(() => talkBtn.current?.focus(), 0);
  }

  function orbTap() { // the big mic: pause, resume, or interrupt the quizmaster
    if (vState === 'thinking' || done) return;
    tok.current++;
    if (vState === 'listening') { stopRec(); setVState('paused'); return; }
    misses.current = 0;
    listen(); // from speaking this also stops the voice
  }

  useEffect(() => { if (vOpen) dlg.current?.querySelector('.vm-mic')?.focus(); }, [vOpen]);

  function dlgKey(e) {
    if (e.key === 'Escape') { e.preventDefault(); closeVoice(); return; }
    if (e.key !== 'Tab') return;
    const f = [...dlg.current.querySelectorAll('button:not(:disabled)')];
    if (!f.length) return;
    const i = f.indexOf(document.activeElement);
    const to = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i === f.length - 1 ? 0 : i + 1);
    e.preventDefault();
    f[to].focus();
  }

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
  const missed = qs.filter((q) => !q.answer?.correct);
  const off = busy || done;

  return (
    <div className={`chat${busy ? ' ai-working' : ''}`}>
      <h3>Ask the quizmaster</h3>
      <div className="chat-chips">
        <button type="button" className="ghost" disabled={off} onClick={() => add('qm', feedback(qs))}>How did I do?</button>
      </div>
      {missed.length > 0 && (
        <ul className="chat-missed" aria-label="Questions you missed">
          {missed.map((q) => (
            <li key={q.id}>
              <button type="button" className="ghost" disabled={off} title={q.text}
                onClick={() => send(`Explain question ${q.number}: ${q.text}`.slice(0, 300), q.id)}>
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
          <button type="button" ref={talkBtn} className="ghost chat-talk" onClick={openVoice} disabled={off || listening}
            aria-label="Talk with the quizmaster" title="Talk">
            <Ico n="talk" />
          </button>
        )}
        {SR && (
          <button type="button" className={`ghost chat-mic${listening ? ' on' : ''}`} onClick={toggleMic} disabled={done || (busy && !listening)}
            aria-pressed={listening} aria-label={listening ? 'Stop listening' : 'Ask by voice'}>
            <Ico n="mic" />
          </button>
        )}
        <button type="submit" className="primary" disabled={off || !text.trim()} aria-label="Send"><Ico n="send" /></button>
      </form>
      {vOpen && createPortal(
        <div className="vm" role="dialog" aria-modal="true" aria-labelledby="vm-title" ref={dlg} onKeyDown={dlgKey}>
          <h3 id="vm-title" className="vm-title">Talking with {name || 'the quizmaster'}</h3>
          <div className={`vm-orb ${vState}`}>
            <Character persona={persona} mood={vState === 'thinking' ? 'thinking' : vState === 'speaking' ? lastMood : 'idle'}
              level={vState === 'speaking' ? voice?.level || 0 : 0} size={200} />
          </div>
          <p className="vm-status" role="status">
            {vState === 'listening' ? 'Listening…' : vState === 'thinking' ? 'Thinking…' : vState === 'speaking' ? 'Speaking…'
              : done ? 'No questions left for this attempt.' : 'Paused, tap to talk'}
          </p>
          <div className="vm-caps">
            <p className="vm-you">{you}</p>
            <p className="vm-said" aria-live="polite">{said}</p>
          </div>
          <div className="vm-actions">
            <button type="button" className={`vm-mic${vState === 'listening' ? ' on' : ''}`} onClick={orbTap}
              disabled={done || vState === 'thinking'} aria-pressed={vState === 'listening'}
              aria-label={vState === 'listening' ? 'Pause listening' : vState === 'speaking' ? 'Interrupt and talk' : 'Talk'}>
              <Ico n="mic" size={32} />
            </button>
            <button type="button" className="ghost" onClick={closeVoice}>End</button>
          </div>
        </div>, document.body)}
    </div>
  );
}
