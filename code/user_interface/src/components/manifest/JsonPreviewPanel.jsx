import React from 'react';
import { SectionCard, JsonBlock } from '../ui/UserUI';

export default function JsonPreviewPanel({ json }) {
  const jsonString = JSON.stringify(json, null, 2);

  function handleCopy() {
    navigator.clipboard.writeText(jsonString).catch(() => {});
  }

  function handleDownload() {
    const blob = new Blob([jsonString], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'manifest.json';
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <SectionCard
      title="JSON Preview"
      subtitle="Live manifest"
      actions={
        <div style={{ display: 'flex', gap: '0.4rem' }}>
          <button
            className="btn btn-glass"
            style={{ fontSize: '0.75rem', padding: '0.25rem 0.6rem' }}
            onClick={handleCopy}
          >
            Copy
          </button>
          <button
            className="btn btn-glass"
            style={{ fontSize: '0.75rem', padding: '0.25rem 0.6rem' }}
            onClick={handleDownload}
          >
            Download
          </button>
        </div>
      }
    >
      <JsonBlock value={json} />
    </SectionCard>
  );
}
