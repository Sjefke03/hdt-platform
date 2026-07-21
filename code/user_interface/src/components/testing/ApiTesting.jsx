import { useState } from 'react';
import { Send, Activity, CheckCircle, XCircle, Loader } from 'lucide-react';
import { PageHeader, SectionCard } from '../ui/UserUI';

const ENDPOINTS = [
  {
    label: 'API Request',
    path: '/api/api/request',
    queue: 'user.api.request',
    icon: <Send size={16} />,
  },
  {
    label: 'Executable Request',
    path: '/api/executable/request',
    queue: 'user.executable.request',
    icon: <Activity size={16} />,
  },
];

function ApiButton({ label, path, queue, icon }) {
  const [status, setStatus] = useState(null);
  const [message, setMessage] = useState('');

  const handleClick = async () => {
    setStatus('loading');
    setMessage('');
    try {
      const res = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: 'triggered from UI', payload: { source: 'user_ui' } }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setStatus('success');
      setMessage(`Queued → ${data.queued}`);
    } catch (e) {
      setStatus('error');
      setMessage(e.message);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
      <button
        className="btn btn-glass"
        onClick={handleClick}
        disabled={status === 'loading'}
        style={{ justifyContent: 'flex-start', gap: '0.75rem', width: '100%' }}
      >
        <span style={{ color: 'var(--primary-color)', display: 'flex', alignItems: 'center' }}>
          {status === 'loading'
            ? <Loader size={16} style={{ animation: 'spin 1s linear infinite' }} />
            : icon}
        </span>
        <span style={{ fontWeight: 500 }}>{label}</span>
        <code style={{ marginLeft: 'auto', fontSize: '0.72rem', color: 'var(--text-muted-light)', background: 'rgba(50, 180, 120, 0.08)', padding: '2px 6px', borderRadius: '4px' }}>
          {queue}
        </code>
      </button>

      {status && status !== 'loading' && (
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', paddingLeft: '0.5rem', fontSize: '0.8rem' }}>
          {status === 'success'
            ? <CheckCircle size={13} color="var(--primary-color)" />
            : <XCircle size={13} color="var(--warning-color)" />}
          <span style={{ color: status === 'success' ? 'var(--primary-color)' : 'var(--warning-color)' }}>
            {message}
          </span>
        </div>
      )}
    </div>
  );
}

export default function ApiTesting() {
  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title={<span className="text-gradient">API Testing</span>}
        subtitle="Test and verify API endpoints and message queues"
      />

      <SectionCard title="User API Endpoints" subtitle="Trigger requests to test service communication">
        <div className="stack-sm">
          {ENDPOINTS.map(ep => <ApiButton key={ep.path} {...ep} />)}
        </div>
      </SectionCard>
    </div>
  );
}
