import React, { useEffect, useState } from 'react';
import { PageHeader, SectionCard, StateMessage, BrowserList } from './ui/UserUI';
import {
  PredictionTournamentPanel, PredictionOverlayPanel, PredictionLegend,
  MONO, serviceName, fmtDay,
} from '@ds/widgets';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Generic VVUQ explorer. The platform discovers (via ontology SAME_AS + available data)
// which predicted observables are VERIFIABLE — have a measured ground truth the user
// records and ≥1 service predicting them. Nothing is hardcoded to EDES / CGM / glucose.
// The display panels (tournament table + predicted-vs-measured overlay) are shared with
// the management cohort-accuracy page (`@ds/widgets`); this page is the user-scoped fetcher.

export default function PredictionAccuracy({ userId = 'user-001' }) {
  const [terms, setTerms] = useState([]);
  const [selTerm, setSelTerm] = useState(null);
  const [tournament, setTournament] = useState(null);
  const [method, setMethod] = useState(null);
  const [selDay, setSelDay] = useState(null);     // null = most recent day
  const [overlay, setOverlay] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => { loadTerms(); /* eslint-disable-next-line */ }, [userId]);
  useEffect(() => { if (selTerm) loadTournament(selTerm); /* eslint-disable-next-line */ }, [selTerm]);
  // A new term/method resets the day to "most recent" (its available days differ).
  useEffect(() => { setSelDay(null); }, [selTerm, method]);
  useEffect(() => { if (selTerm && method) loadOverlay(selTerm, method, selDay); /* eslint-disable-next-line */ }, [selTerm, method, selDay]);

  async function loadTerms() {
    setLoading(true); setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/user/prediction-terms?user_id=${encodeURIComponent(userId)}`);
      const list = (await res.json()).terms || [];
      setTerms(list);
      setSelTerm(list[0]?.predicted_term || null);
    } catch (e) { setError(e.message); } finally { setLoading(false); }
  }
  async function loadTournament(term) {
    try {
      const res = await fetch(`${API_BASE}/api/user/prediction-tournament?user_id=${encodeURIComponent(userId)}&term=${encodeURIComponent(term)}`);
      const t = (await res.json()).tournament || {};
      setTournament(t);
      const st = t.standings || [];
      setMethod(t.winner || st.find(s => s.rank)?.method || st[0]?.method || null);
    } catch { setTournament(null); }
  }
  async function loadOverlay(term, m, day) {
    try {
      const dayQ = day ? `&day=${encodeURIComponent(day)}` : '';
      const res = await fetch(`${API_BASE}/api/user/prediction-vs-measured?user_id=${encodeURIComponent(userId)}&term=${encodeURIComponent(term)}&method=${encodeURIComponent(m)}${dayQ}`);
      const data = await res.json();
      setOverlay(data.result && data.result.status === 'ok' ? data.result : null);
    } catch { setOverlay(null); }
  }

  const termMeta = terms.find(t => t.predicted_term === selTerm) || {};
  const standings = tournament?.standings || [];
  const unit = overlay?.unit || termMeta.unit || '';
  const days = overlay?.available_days || [];
  const termItems = terms.map(t => ({
    id: t.predicted_term, title: t.display, subtitle: `vs ${t.measured_term}`,
  }));

  if (loading) return <div className="animate-slide-in page-stack"><Header /><SectionCard><StateMessage state="info" message="Discovering verifiable terms…" /></SectionCard></div>;
  if (error) return <div className="animate-slide-in page-stack"><Header /><SectionCard><StateMessage state="error" message={`Failed to load: ${error}`} /></SectionCard></div>;
  if (terms.length === 0) return (
    <div className="animate-slide-in page-stack"><Header />
      <SectionCard title="Nothing to verify yet">
        <StateMessage state="info" message="A term becomes verifiable once a service predicts it AND you record its measured baseline — e.g. calibrate on an OGTT, log meals as Oral Glucose Dose, and stream the measured glucose (see feed_cgm.py)." />
      </SectionCard>
    </div>
  );

  return (
    <div className="animate-slide-in page-stack">
      <Header />

      {/* ── Row: observable browser (1/3) · service tournament (2/3) ───────── */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 2fr)', gap: 'var(--space-6)', alignItems: 'start' }}>
        <div style={{ minWidth: 0 }}>
          <SectionCard title="Observable" subtitle="Verifiable comparisons — a prediction with a measured ground truth.">
            <BrowserList items={termItems} selectedId={selTerm} onSelect={setSelTerm}
              ariaLabel="Verifiable observable comparisons" />
          </SectionCard>
        </div>

        <div style={{ minWidth: 0 }}>
          <SectionCard title="Service tournament"
            subtitle="Predictive accuracy per service against the measured ground truth. Select a service to inspect it below.">
            {standings.length === 0 && <StateMessage state="info" message="No scored services for this observable yet." />}
            <PredictionTournamentPanel standings={standings} selectedMethod={method}
              onSelectMethod={setMethod} unit={unit} />
          </SectionCard>
        </div>
      </div>

      {/* ── Row: predicted vs measured overlay ─────────────────────────────── */}
      {method && (
        <SectionCard
          title={`Predicted vs measured — ${termMeta.display || selTerm}`}
          subtitle={`Service ${serviceName(method)} — each meal-episode forecast for the day over the measured ground truth. Pick a day to compare; hover the chart for the nearest reading.`}
          actions={overlay && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
              {days.length > 1 && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--fg-muted)' }}>
                  Day
                  <select value={overlay.day_iso || ''} onChange={e => setSelDay(e.target.value)}
                    style={{ fontFamily: MONO, fontSize: 12, padding: '2px 6px', borderRadius: 'var(--radius-sm)',
                             border: '1px solid var(--border-strong)', background: 'var(--surface)', color: 'var(--fg)' }}>
                    {days.map(d => <option key={d} value={d}>{fmtDay(d)}</option>)}
                  </select>
                </label>
              )}
              <PredictionLegend />
            </div>
          )}>
          {!overlay && <StateMessage state="info" message="No overlapping prediction + measurement for this service yet." />}
          <PredictionOverlayPanel overlay={overlay} unit={unit} />
        </SectionCard>
      )}
    </div>
  );
}

function Header() {
  return (
    <PageHeader
      title="VVUQ — Prediction Verification"
      subtitle="Which service predicts a measured observable best, and by how much. Terms are discovered from the ontology (a prediction with a measured ground truth); only verifiable observables appear, never a hardcoded one."
    />
  );
}
