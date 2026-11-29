// AI-assisted operations (Phase 13). Every output shows its method, evidence and data quality;
// nothing with an effect happens without an explicit human decision.
import { useState } from 'react';
import { api, errorMessage, orgPath } from '../api';
import { useAuth } from '../auth';
import { Badge, Button, Card, DataTable, Empty, Notice, PageHeader, Tabs } from '../components/ui';
import { fmtDateTime, label } from '../components/ops';
import { Loadable, useResource } from '../components/wave2';
import { useToast } from '../toast';

interface RiskItem { dispatch_reference: string; stop_id: string; sequence: number; stop_type: string; tracking_number: string | null;
  planned_arrival_at: string | null; score: number; category: string; factors: { factor: string; points: number; evidence: string }[];
  estimated_delay_minutes: [number, number] | null; confidence: string }
interface RiskView { method_label: string; generated_at: string; summary: Record<string, number>; items: RiskItem[];
  data_quality: { historical_completed_stops: number; min_history_for_range: number; runs_assessed: number } }
interface Answer { supported: boolean; message?: string; label?: string; definition?: string; answer?: Record<string, unknown>;
  range?: { start: string; end: string; timezone: string }; data_completeness?: string[]; matched_by?: string;
  supported_questions?: { id: string; label: string }[]; provider_note?: string | null; audit_id: string }
interface AuditRow { id: string; feature: string; created_at: string; provider: string; model_version: string; approval_status: string;
  recommended_action: string | null; final_action: string | null; output: Record<string, unknown>; input_refs: Record<string, unknown> }

const TONE: Record<string, 'bad' | 'warn' | 'good' | 'neutral'> = { high: 'bad', medium: 'warn', low: 'good', insufficient_data: 'neutral' };
const EXAMPLES = ['How many shipments were delivered this month?', 'Which routes had the most delays last week?',
  'Which customers generated the highest shipment volume?', 'What is our outstanding receivables balance?'];

export function InsightsPage() {
  const [tab, setTab] = useState<'risk' | 'ask' | 'forecast' | 'audit'>('risk');
  return (
    <>
      <PageHeader title="AI insights" subtitle="Assistive, explainable analysis of your own operational data. Suggestions never change shipments or finances without a person deciding." />
      <div className="mb-4"><Tabs label="Insight views" idBase="insights" value={tab} onChange={setTab}
        tabs={[{ id: 'risk', label: 'ETA risk' }, { id: 'ask', label: 'Ask a question' }, { id: 'forecast', label: 'Volume forecast' }, { id: 'audit', label: 'Audit trail' }]} /></div>
      <div role="tabpanel" id={`insights-panel-${tab}`} aria-labelledby={`insights-tab-${tab}`}>
        {tab === 'risk' && <RiskPanel />}
        {tab === 'ask' && <AskPanel />}
        {tab === 'forecast' && <ForecastPanel />}
        {tab === 'audit' && <AuditPanel />}
      </div>
    </>
  );
}

function RiskPanel() {
  const risk = useResource<RiskView>(orgPath('/insights/eta-risk'));
  return (
    <Loadable state={risk} label="Assessing active runs">{(r) => (
      <div className="space-y-4">
        <Notice tone="info" title={r.method_label}>
          Based on {r.data_quality.historical_completed_stops} completed stop(s) of history across {r.data_quality.runs_assessed} active run(s).
          {r.data_quality.historical_completed_stops < r.data_quality.min_history_for_range && ` Delay ranges appear once ${r.data_quality.min_history_for_range} completed stops are recorded.`}
        </Notice>
        <div className="flex flex-wrap gap-2">{Object.entries(r.summary).map(([k, v]) => <Badge key={k} tone={TONE[k]}>{label(k)}: {v}</Badge>)}</div>
        <Card title="Open stops by risk" pad={false}>
          <DataTable caption="Open stops ranked by delay risk" captionHidden rows={r.items} rowKey={(i) => i.stop_id}
            empty={<Empty icon="gauge" title="No open stops on active runs">Risk is assessed for stops of assigned, ready or in-progress runs.</Empty>}
            columns={[
              { key: 'run', header: 'Run / stop', render: (i) => <span className="font-mono">{i.dispatch_reference} #{i.sequence}</span> },
              { key: 'tn', header: 'Shipment', render: (i) => <span className="font-mono">{i.tracking_number ?? '-'}</span> },
              { key: 'eta', header: 'Planned', render: (i) => fmtDateTime(i.planned_arrival_at) },
              { key: 'risk', header: 'Risk', render: (i) => <Badge tone={TONE[i.category]}>{label(i.category)} · {i.score}</Badge> },
              { key: 'delay', header: 'Est. delay', render: (i) => i.estimated_delay_minutes ? `${i.estimated_delay_minutes[0]}-${i.estimated_delay_minutes[1]} min` : 'Not enough history' },
              { key: 'why', header: 'Main factors', render: (i) => <span className="whitespace-normal text-xs text-fg2">{i.factors.slice(0, 3).map((f) => f.evidence).join('; ') || 'No risk factors'}</span> },
            ]} />
        </Card>
      </div>)}
    </Loadable>
  );
}

function AskPanel() {
  const toast = useToast();
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const ask = async (q: string) => {
    setBusy(true);
    try { setAnswer(await api.post<Answer>(orgPath('/insights/questions'), { question: q })); }
    catch (e) { toast(errorMessage(e), 'bad'); } finally { setBusy(false); }
  };
  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
      <Card title="Ask about your operations" subtitle="Answers come only from approved metric definitions over your organization's data. Free-form SQL is never run.">
        <form className="flex flex-col gap-2 sm:flex-row" onSubmit={(e) => { e.preventDefault(); if (question.trim()) void ask(question); }}>
          <label className="sr-only" htmlFor="insight-question">Question</label>
          <input id="insight-question" className="input" maxLength={300} placeholder="e.g. How many shipments were delivered this month?" value={question} onChange={(e) => setQuestion(e.target.value)} />
          <Button type="submit" variant="primary" icon="sparkles" busy={busy} disabled={!question.trim()}>Ask</Button>
        </form>
        <div className="mt-3 flex flex-wrap gap-2">{EXAMPLES.map((q) => <button key={q} className="badge badge-neutral cursor-pointer" onClick={() => { setQuestion(q); void ask(q); }}>{q}</button>)}</div>
        {answer && <div className="mt-5" aria-live="polite"><AnswerView a={answer} /></div>}
      </Card>
      <Card title="How answers are produced">
        <ul className="list-disc space-y-1 pl-4 text-[13px] text-fg2">
          <li>Your question is matched to one approved metric and a time period.</li>
          <li>The metric runs as a fixed, organization-scoped query.</li>
          <li>The definition, time range and any data gaps are shown with the result.</li>
          <li>Unrecognised questions are declined rather than guessed.</li>
        </ul>
      </Card>
    </div>
  );
}

function AnswerView({ a }: { a: Answer }) {
  if (!a.supported) return (
    <Notice tone="warn" title={a.message ?? 'Not supported'}>
      Try one of: {a.supported_questions?.map((q) => q.label).join(', ')}.{a.provider_note ? ` ${a.provider_note}` : ''}
    </Notice>);
  const ans = a.answer ?? {};
  const items = (ans.items as Record<string, unknown>[] | undefined) ?? (ans.by_currency as Record<string, unknown>[] | undefined);
  return (
    <div className="space-y-3">
      <div className="text-[13px] text-fg3">{a.label} · {fmtDateTime(a.range?.start)} to {fmtDateTime(a.range?.end)} ({a.range?.timezone})</div>
      {'value' in ans && <div className="text-3xl font-semibold tabular-nums">{ans.value === null ? 'No data' : typeof ans.value === 'number' && ans.value <= 1 && a.label?.includes('rate') ? `${((ans.value as number) * 100).toFixed(1)} %` : String(ans.value)}</div>}
      {items && items.length > 0 && (
        <table className="tbl"><caption className="sr-only">{a.label}</caption>
          <thead><tr>{Object.keys(items[0]).filter((k) => !k.endsWith('_id')).map((k) => <th key={k} scope="col">{label(k)}</th>)}</tr></thead>
          <tbody>{items.map((row, i) => <tr key={i}>{Object.entries(row).filter(([k]) => !k.endsWith('_id')).map(([k, v]) => <td key={k}>{String(v ?? '-')}</td>)}</tr>)}</tbody>
        </table>)}
      {items && items.length === 0 && <p className="text-sm text-fg3">No matching records in this period.</p>}
      <p className="text-xs text-fg3"><b>Definition:</b> {a.definition}</p>
      {a.data_completeness?.map((n) => <p key={n} className="text-xs text-warn">{n}</p>)}
    </div>
  );
}

function ForecastPanel() {
  const f = useResource<{ status: string; history_days: number; minimum_days: number; method: string | null; note: string;
    points: { date: string; forecast: number; range: [number, number] }[] | null; backtest: { mae: Record<string, number> } | null }>(orgPath('/insights/forecast'));
  return (
    <Loadable state={f} label="Building forecast">{(d) => d.status !== 'ok' ? (
      <Empty icon="clock" title="Not enough history to forecast yet">{d.note} ({d.history_days}/{d.minimum_days} days.)</Empty>
    ) : (
      <Card title="Shipments per day - next 7 days" subtitle={d.note}>
        <DataTable caption="Daily shipment volume forecast" captionHidden rows={d.points ?? []} rowKey={(p) => p.date} columns={[
          { key: 'd', header: 'Date', render: (p) => p.date },
          { key: 'f', header: 'Forecast', numeric: true, render: (p) => p.forecast },
          { key: 'r', header: 'Range', numeric: true, render: (p) => `${p.range[0]}-${p.range[1]}` },
        ]} />
        {d.backtest && <p className="mt-3 text-xs text-fg3">Backtest MAE over the last 7 days: {Object.entries(d.backtest.mae).map(([k, v]) => `${label(k)} ${v}`).join(' · ')}. Method: {label(d.method)}.</p>}
      </Card>)}
    </Loadable>
  );
}

function AuditPanel() {
  const { can } = useAuth();
  const toast = useToast();
  const trail = useResource<{ items: AuditRow[] }>(orgPath('/insights/audit?limit=50'));
  const decide = async (id: string, decision: 'approve' | 'reject') => {
    try { await api.post(orgPath(`/insights/recommendations/${id}/decision`), { decision }); toast(`Recommendation ${decision}d`, 'good'); trail.reload(); }
    catch (e) { toast(errorMessage(e), 'bad'); }
  };
  return (
    <Loadable state={trail} label="Loading audit trail">{(t) => (
      <Card title="AI activity" subtitle="Every assisted output, the method used and the human decision." pad={false}>
        <DataTable caption="AI audit trail" captionHidden rows={t.items} rowKey={(r) => r.id}
          empty={<Empty icon="shield" title="No AI activity yet" />}
          columns={[
            { key: 'when', header: 'When', render: (r) => fmtDateTime(r.created_at) },
            { key: 'f', header: 'Feature', render: (r) => label(r.feature) },
            { key: 'm', header: 'Method', render: (r) => <span className="text-xs">{r.provider} / {r.model_version}</span> },
            { key: 'rec', header: 'Suggested', render: (r) => label(r.recommended_action) },
            { key: 's', header: 'Decision', render: (r) => r.approval_status === 'pending' && can('dispatch.manage')
              ? <span className="flex gap-1"><Button variant="primary" onClick={() => void decide(r.id, 'approve')}>Approve</Button><Button variant="ghost" onClick={() => void decide(r.id, 'reject')}>Reject</Button></span>
              : <Badge tone={r.approval_status === 'approved' ? 'good' : r.approval_status === 'rejected' ? 'bad' : 'neutral'}>{label(r.approval_status)}</Badge> },
            { key: 'a', header: 'Outcome', render: (r) => label(r.final_action) },
          ]} />
      </Card>)}
    </Loadable>
  );
}
