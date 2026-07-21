import React, { useEffect, useState } from 'react';
import { Trophy } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, BrowserList } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';
import {
  PredictionTournamentPanel, PredictionOverlayPanel, ErrorBar, serviceName, num, MONO,
} from '@ds/widgets';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Admin cohort-wide VVUQ accuracy. For each comparable output term (predicted ↔ measured
// SAME_AS), the combined performance of every model/service ACROSS ALL patients — ranked by
// win-rate, with the per-patient RMSE distribution and a pooled residual figure — then a
// per-patient drill-down reusing the same tournament + overlay panels as the user view.

export default function VVUQAccuracy() {
  const [terms, setTerms] = useState(null);
  const [selTerm, setSelTerm] = useState(null);
  const [board, setBoard] = useState(null);
  const [selUser, setSelUser] = useState(null);
  const [detail, setDetail] = useState(null);
  const [method, setMethod] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function loadTerms() {
    setLoading(true); setError('');
    try {
      const res = await fetch(`${API_BASE}/api/vvuq/cohort/terms`);
      const list = (await res.json()).terms || [];
      setTerms(list);
      setSelTerm((prev) => prev || list[0]?.predicted_term || null);
      if (list.length === 0) setError('No comparable terms scored across the cohort yet. Feed the cohort (feed_cgm.py --cohort) so predictions are scored.');
    } catch (e) {
      setError(e.message || 'Unable to load VVUQ terms'); setTerms([]);
    } finally { setLoading(false); }
  }
  async function loadBoard(term) {
    setBoard(null); setSelUser(null); setDetail(null); setMethod(null);
    try {
      const res = await fetch(`${API_BASE}/api/vvuq/cohort/leaderboard?term=${encodeURIComponent(term)}`);
      const result = (await res.json()).result || null;
      setBoard(result);
      setSelUser(result?.patients?.[0]?.user_id || null);
    } catch { setBoard(null); }
  }
  async function loadPatient(term, userId) {
    setDetail(null); setMethod(null);
    try {
      const res = await fetch(`${API_BASE}/api/vvuq/cohort/patient?term=${encodeURIComponent(term)}&user_id=${encodeURIComponent(userId)}`);
      const result = (await res.json()).result || null;
      setDetail(result);
      const st = result?.standings || [];
      setMethod(result?.winner || st.find(s => s.rank)?.method || st[0]?.method || null);
    } catch { setDetail(null); }
  }

  useEffect(() => { loadTerms(); /* eslint-disable-next-line */ }, []);
  useEffect(() => { if (selTerm) loadBoard(selTerm); /* eslint-disable-next-line */ }, [selTerm]);
  useEffect(() => { if (selTerm && selUser) loadPatient(selTerm, selUser); /* eslint-disable-next-line */ }, [selTerm, selUser]);

  const leaderboard = board?.leaderboard || [];
  const unit = board?.unit || '';
  const maxMean = Math.max(...leaderboard.map(r => r.rmse_mean ?? 0), 1e-9);
  const termItems = (terms || []).map(t => ({
    id: t.predicted_term, title: t.display, subtitle: `vs ${t.measured_term} · ${t.n_patients} patients`,
  }));
  const patientItems = (board?.patients || []).map(p => ({
    id: p.user_id, title: p.display_name || p.user_id,
    subtitle: p.winner ? `best: ${serviceName(p.winner)}` : 'no winner',
  }));

  // Drill-down overlay: build the shared panel's `overlay` object from the patient's frozen
  // series for the selected method (pooled across days → xMode="index").
  const sbm = detail?.series_by_method?.[method];
  const overlay = sbm ? {
    measured: sbm.measured, predicted: sbm.predicted, score: sbm.score,
    measured_term: detail.measured_term,
  } : null;

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="VVUQ Accuracy"
        subtitle="Combined predictor-tournament performance across the whole patient cohort, per comparable output term. Reads the scored predictions; feed + score the cohort first."
        actions={<ReloadButton onClick={loadTerms} loading={loading}>Refresh</ReloadButton>}
      />

      {error && <StateMessage state={terms && terms.length ? 'warning' : 'info'} message={error} />}

      {terms && terms.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 2fr)', gap: 'var(--space-6)', alignItems: 'start' }}>
          <div style={{ minWidth: 0 }}>
            <SectionCard title="Output term" subtitle="Comparable predicted ↔ measured observables with ≥2 competing services.">
              <BrowserList items={termItems} selectedId={selTerm} onSelect={setSelTerm}
                ariaLabel="Comparable output terms" />
            </SectionCard>
          </div>

          <div style={{ minWidth: 0 }}>
            <SectionCard title="Cohort leaderboard"
              subtitle={board ? `Across ${board.n_patients} patient(s). Win-rate = patients where the service ranked #1; pooled = one residual cloud over all patients.` : 'Loading…'}>
              {board && leaderboard.length === 0 && <StateMessage state="info" message="No scored services for this term across the cohort yet." />}
              {leaderboard.length > 0 && (
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        <th>Service</th>
                        <th style={{ textAlign: 'right' }}>Win rate</th>
                        <th style={{ width: '30%' }}>Mean RMSE ± SD</th>
                        <th style={{ textAlign: 'right' }}>Pooled RMSE</th>
                        <th style={{ textAlign: 'right' }}>Patients</th>
                      </tr>
                    </thead>
                    <tbody>
                      {leaderboard.map((r, i) => (
                        <tr key={r.method}>
                          <td style={{ fontWeight: i === 0 ? 700 : 500, color: i === 0 ? 'var(--accent)' : undefined }}>
                            {serviceName(r.method)}
                          </td>
                          <td style={{ textAlign: 'right', fontFamily: MONO, fontWeight: 700,
                                       color: i === 0 ? 'var(--accent)' : undefined }}>
                            {r.win_rate == null ? '—' : `${Math.round(r.win_rate * 100)}%`}
                            <span style={{ color: 'var(--fg-faint)', fontSize: 11, marginLeft: 4 }}>
                              {r.wins}/{r.ranked_patients}
                            </span>
                          </td>
                          <td>
                            {r.rmse_mean == null
                              ? <span className="text-muted" style={{ fontFamily: MONO }}>—</span>
                              : (
                                <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)' }}>
                                  <div style={{ flex: 1, minWidth: 50 }}>
                                    <ErrorBar value={r.rmse_mean} max={maxMean} unit={unit} best={i === 0} />
                                  </div>
                                  <span style={{ fontFamily: MONO, fontSize: 12, color: 'var(--fg-faint)' }}>
                                    ±{num(r.rmse_sd, 2)}
                                  </span>
                                </div>
                              )}
                          </td>
                          <td style={{ textAlign: 'right', fontFamily: MONO }}>
                            {num(r.pooled_rmse, 3)}<span style={{ color: 'var(--fg-faint)', fontSize: 11, marginLeft: 3 }}>{unit}</span>
                          </td>
                          <td style={{ textAlign: 'right', fontFamily: MONO }}>{r.n_patients}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="text-muted" style={{ fontSize: 12, margin: '0.4rem 0 0' }}>
                    <strong>Win rate</strong> ranks services by how many patients each wins (#1 in that
                    patient's tournament); ties broken by mean RMSE. <strong>Mean RMSE ± SD</strong> is the
                    per-patient spread (preserves each patient's own basal/window). <strong>Pooled RMSE</strong>
                    concatenates every patient's frozen residuals into one cloud (volume-weighted). Select a
                    patient to inspect their tournament + curves.
                  </p>
                </div>
              )}
            </SectionCard>
          </div>
        </div>
      )}

      {/* ── Per-patient drill-down (reuses the user-view panels) ───────────── */}
      {board && patientItems.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 2fr)', gap: 'var(--space-6)', alignItems: 'start' }}>
          <div style={{ minWidth: 0 }}>
            <SectionCard title="Patient" subtitle="Inspect one patient's tournament + predicted-vs-measured curves.">
              <BrowserList items={patientItems} selectedId={selUser} onSelect={setSelUser}
                ariaLabel="Cohort patients" />
            </SectionCard>
          </div>
          <div style={{ minWidth: 0, display: 'flex', flexDirection: 'column', gap: 'var(--space-6)' }}>
            <SectionCard title={`Tournament — ${detail?.display_name || selUser || ''}`}
              subtitle="This patient's per-service standings (select a service to inspect its curve).">
              {!detail && <StateMessage state="info" message="Loading patient…" />}
              {detail && (detail.standings || []).length === 0 && <StateMessage state="info" message="No scored services for this patient." />}
              {detail && <PredictionTournamentPanel standings={detail.standings} selectedMethod={method}
                onSelectMethod={setMethod} unit={detail.unit} />}
            </SectionCard>
            {method && (
              <SectionCard
                title={`Predicted vs measured — ${serviceName(method)}`}
                subtitle="The patient's measured ground truth vs the service's prediction, over all scored measurements.">
                {!overlay && <StateMessage state="info" message="No frozen series for this service." />}
                <PredictionOverlayPanel overlay={overlay} unit={detail?.unit} xMode="index" />
              </SectionCard>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
