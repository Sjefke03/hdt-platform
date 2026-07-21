import React, { useEffect, useState } from 'react';
import { PageHeader, SectionCard, StateMessage } from './ui/UserUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function Profile({ userId = 'user-001' }) {
  const [profile, setProfile] = useState(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState(null);

  const [form, setForm] = useState({
    display_name: '',
    date_of_birth: '',
    biological_sex: '',
  });

  useEffect(() => { loadProfile(); }, [userId]);

  async function loadProfile() {
    setLoading(true);
    setStatus(null);
    try {
      const res = await fetch(`${API_BASE}/api/user/profile?user_id=${encodeURIComponent(userId)}`);
      const data = await res.json();
      if (data.status === 'not_found') {
        setNotFound(true);
      } else {
        const p = data.profile || data;
        setProfile(p);
        setNotFound(false);
        setForm({
          display_name: p.display_name || '',
          date_of_birth: p.date_of_birth || '',
          biological_sex: p.biological_sex || '',
        });
      }
    } catch {
      setStatus({ type: 'error', msg: 'Failed to load profile.' });
    } finally {
      setLoading(false);
    }
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setSaving(true);
    setStatus(null);
    try {
      const method = notFound ? 'POST' : 'PUT';
      const res = await fetch(`${API_BASE}/api/user/profile`, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, ...form }),
      });
      const data = await res.json();
      if (data.status === 'ok' || data.profile) {
        setStatus({ type: 'success', msg: notFound ? 'Profile created.' : 'Profile updated.' });
        setNotFound(false);
        loadProfile();
      } else {
        setStatus({ type: 'error', msg: data.error || 'Save failed.' });
      }
    } catch {
      setStatus({ type: 'error', msg: 'Network error.' });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Profile"
        subtitle="Manage your personal health profile."
      />
      <SectionCard title={notFound ? 'Create Profile' : 'Edit Profile'}>
        {loading && <StateMessage state="info" message="Loading profile..." />}
        {!loading && (
          <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '1rem', maxWidth: '420px' }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.9rem' }}>
              Display Name
              <input
                className="input-field"
                type="text"
                value={form.display_name}
                onChange={e => setForm(f => ({ ...f, display_name: e.target.value }))}
                placeholder="e.g. Jane Doe"
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.9rem' }}>
              Date of Birth
              <input
                className="input-field"
                type="date"
                value={form.date_of_birth}
                onChange={e => setForm(f => ({ ...f, date_of_birth: e.target.value }))}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.9rem' }}>
              Biological Sex
              <select
                className="input-field"
                value={form.biological_sex}
                onChange={e => setForm(f => ({ ...f, biological_sex: e.target.value }))}
              >
                <option value="">— select —</option>
                <option value="male">Male</option>
                <option value="female">Female</option>
                <option value="other">Other</option>
              </select>
            </label>
            {status && <StateMessage state={status.type} message={status.msg} />}
            <button className="btn btn-primary" type="submit" disabled={saving}>
              {saving ? 'Saving…' : notFound ? 'Create Profile' : 'Update Profile'}
            </button>
          </form>
        )}
      </SectionCard>
    </div>
  );
}
