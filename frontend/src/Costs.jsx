import { useState } from 'react';
import { api } from './api.js';
import { Err } from './App.jsx';
import { LiveDot, Skel, Tip, useLive } from './ui.jsx';

// What the AI cost, from the app's own ledger of every call: a summary per provider, then each quiz's
// cost to make, edit and play with the work behind it (calls, tokens, voice characters, model).
const usd = (n) => (n === 0 ? '$0' : `$${n.toFixed(n < 0.01 ? 4 : n < 1 ? 3 : 2)}`);
const num = (n) => (n || 0).toLocaleString();
const pct = (spent, budget) => (budget > 0 ? Math.min(100, (spent / budget) * 100) : 0);

export default function Costs({ user }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  useLive(() => api('/costs/quizzes').then((d) => { setData(d); setErr(null); },
    (e) => setData((old) => { if (!old) setErr(e); return old; })), 30000, [], 'library');

  if (err) return <section><h2>Cost</h2><Err error={err} /></section>;
  if (!data) return <section><h2>Cost</h2><Skel rows={5} label="Loading costs" /></section>;

  const { summary, quizzes } = data;
  const spent = summary.providers.reduce((s, p) => s + p.spent_usd, 0);
  const made = quizzes.filter((q) => q.make_usd > 0);
  const avgMake = made.length ? made.reduce((s, q) => s + q.make_usd, 0) / made.length : 0;
  const plays = quizzes.reduce((s, q) => s + q.play_usd, 0);
  const name = { openrouter: 'OpenRouter (text)', xai: 'xAI (voice)' };

  return (
    <section className="costs">
      <h2>Cost <LiveDot /> <Tip text="Every AI call is recorded with its real cost (as reported by the provider, or tokens × price). The app reserves the worst case before each call and stops before the budget is reached." /></h2>
      <div className="cost-cards">
        <div className="cost-card"><span>Total spent</span><strong>{usd(spent)}</strong><small>all providers</small></div>
        {summary.providers.map((p) => (
          <div className="cost-card" key={p.provider}>
            <span>{name[p.provider] || p.provider}</span>
            <strong>{usd(p.spent_usd)}</strong>
            <div className="cost-bar" role="img" aria-label={`${pct(p.spent_usd, p.budget_usd).toFixed(0)}% of the budget used`}>
              <i style={{ width: `${pct(p.spent_usd, p.budget_usd)}%` }} />
            </div>
            <small>{p.budget_usd > 0 ? `of ${usd(p.budget_usd)} budget · ${usd(p.remaining_usd)} left` : 'no budget set (off)'}{p.blocked && p.budget_usd > 0 ? ' · paused' : ''}</small>
          </div>
        ))}
        <div className="cost-card"><span>Avg. cost to make</span><strong>{usd(avgMake)}</strong><small>{made.length} paid {made.length === 1 ? 'quiz' : 'quizzes'} · {quizzes.length} in total</small></div>
        <div className="cost-card"><span>Cost to play</span><strong>{usd(plays)}</strong><small>chat answers and voice, all quizzes</small></div>
      </div>

      <h3>Per quiz</h3>
      {quizzes.length === 0 ? <p className="meta">No quizzes yet.</p> : (
        <div className="scroll"><table className="cost-table">
          <thead>
            <tr>
              <th>Quiz</th><th>By</th><th>Made</th><th>Model</th>
              <th className="n">AI calls</th><th className="n">Tokens in</th><th className="n">Tokens out</th><th className="n">Voice chars</th>
              <th className="n">Make</th><th className="n">Edit</th><th className="n">Play</th><th className="n">Total</th>
            </tr>
          </thead>
          <tbody>
            {quizzes.map((q) => (
              <tr key={q.id} className={q.owner_username === user ? 'me' : undefined}>
                <td className="t">{q.title}{q.ai_mode === 'stub' && <small> (demo)</small>}{q.status === 'failed' && <small> (failed)</small>}</td>
                <td>{q.owner_username || '–'}</td>
                <td>{new Date(q.created_at).toLocaleDateString()}</td>
                <td className="m" title={q.models.join(', ')}>{q.models.length ? q.models.map((m) => m.split('/').pop()).join(', ') : '–'}</td>
                <td className="n">{num(q.calls)}{q.failed_calls > 0 && <small title="calls that failed (refused or timed out)"> ({q.failed_calls} failed)</small>}</td>
                <td className="n">{num(q.tokens_in)}</td>
                <td className="n">{num(q.tokens_out)}</td>
                <td className="n">{num(q.voice_chars)}</td>
                <td className="n">{usd(q.make_usd)}</td>
                <td className="n">{usd(q.edit_usd)}</td>
                <td className="n">{usd(q.play_usd)}</td>
                <td className="n"><strong>{usd(q.total_usd)}</strong></td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </section>
  );
}
