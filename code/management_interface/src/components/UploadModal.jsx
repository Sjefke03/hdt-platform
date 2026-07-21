import React, { useEffect, useRef, useState } from 'react';
import { UploadCloud, FileJson } from 'lucide-react';
import { Modal, StateMessage, JsonBlock } from './ui/AdminUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

// One shared upload dialog driving all three management upload types
// (ontology / model / service). The per-type differences — validation, preview,
// endpoint, request body, result parsing and labels — come in via `config`
// (see uploadConfigs.jsx). `onSuccess` reloads the page's list after a successful
// upload.
export default function UploadModal({ open, onClose, config, onSuccess }) {
  const [fileName, setFileName] = useState('');
  const [parsed, setParsed] = useState(null);
  const [parseError, setParseError] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState(null);   // 'success' | 'error'
  const [uploadResult, setUploadResult] = useState(null);
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef(null);

  // Reset everything each time the modal is (re)opened.
  useEffect(() => {
    if (open) {
      setFileName(''); setParsed(null); setParseError(null);
      setUploading(false); setUploadStatus(null); setUploadResult(null); setDragOver(false);
    }
  }, [open]);

  if (!config) return null;

  async function processFile(f) {
    if (!f) return;
    setFileName(f.name);
    setUploadResult(null);
    setUploadStatus(null);
    try {
      const json = JSON.parse(await f.text());
      config.validate(json);          // throws with a human-readable message
      setParsed(json);
      setParseError(null);
    } catch (err) {
      setParsed(null);
      setParseError(err.message);
    }
  }

  async function handleUpload(e) {
    e.preventDefault();
    if (!parsed) return;
    setUploading(true);
    setUploadResult(null);
    setUploadStatus(null);
    try {
      const res = await fetch(`${API_BASE}${config.endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config.buildBody(parsed)),
      });
      const data = await res.json();
      const { status, result } = config.parseResult(res, data);
      setUploadStatus(status);
      setUploadResult(result);
      if (status === 'success') {
        if (config.settleMs) await new Promise(r => setTimeout(r, config.settleMs));
        await onSuccess?.();
      }
    } catch (err) {
      setUploadStatus('error');
      setUploadResult({ error: err.message });
    } finally {
      setUploading(false);
    }
  }

  const labels = config.labels || {};

  return (
    <Modal open={open} onClose={onClose} title={config.title} subtitle={config.subtitle} width={600}>
      {config.hint && <div className="hint-box" style={{ marginBottom: '1rem' }}>{config.hint}</div>}

      <form onSubmit={handleUpload} className="form-stack">
        <label
          className={`upload-dropzone${dragOver ? ' is-dragover' : ''}`}
          onDragOver={e => { e.preventDefault(); setDragOver(true); }}
          onDragLeave={() => setDragOver(false)}
          onDrop={e => { e.preventDefault(); setDragOver(false); processFile(e.dataTransfer.files[0]); }}
        >
          <input
            ref={inputRef}
            type="file"
            accept=".json,application/json"
            onChange={e => processFile(e.target.files[0])}
            style={{ display: 'none' }}
          />
          {fileName ? <FileJson size={26} /> : <UploadCloud size={26} />}
          <div className="upload-dropzone-text">
            {fileName ? (
              <strong>{fileName}</strong>
            ) : (
              <>Drag <code>{config.fileLabel}</code> here, or <span className="upload-dropzone-link">browse</span></>
            )}
          </div>
          {fileName && <span className="text-muted" style={{ fontSize: '0.78rem' }}>Click to choose a different file</span>}
        </label>

        {parseError && <StateMessage state="error" message={parseError} />}

        {parsed && (
          <div className="glass-panel" style={{ padding: '0.75rem 1rem', fontSize: '0.84rem' }}>
            {config.renderPreview(parsed)}
          </div>
        )}

        <div>
          <button type="submit" className="btn btn-primary" disabled={!parsed || uploading}>
            {uploading ? (labels.busy || 'Uploading...') : (labels.submit || 'Upload')}
          </button>
        </div>

        {uploadStatus && uploadResult && (
          <div>
            <span className={`status-badge ${uploadStatus === 'success' ? 'status-active' : 'status-warning'}`}>
              {uploadStatus === 'success' ? (labels.success || 'Uploaded') : 'Error'}
            </span>
            <JsonBlock value={uploadResult} className="response-block" />
          </div>
        )}
      </form>
    </Modal>
  );
}
