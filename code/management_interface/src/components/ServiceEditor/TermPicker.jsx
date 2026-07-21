import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Search, Layers, Activity } from 'lucide-react';

// Searchable ontology-term combobox. Lists observation terms AND panels (grouped
// observations) with their context; panels show their member analytes + completeness.
// onSelect receives the full term object (or {code} for a literal free-text code).
const CLASS_ORDER = { STRUCTURAL: 0, OBSERVABLE: 1, CONCEPT: 2 };

export default function TermPicker({ value, terms, panelIndex, onSelect, placeholder, allowFreeText = true }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDocClick = e => { if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false); };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, [open]);

  const selected = useMemo(() => (terms || []).find(t => t.code === value), [terms, value]);

  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = terms || [];
    if (q) list = list.filter(t => t.code.toLowerCase().includes(q) || (t.name || '').toLowerCase().includes(q));
    return [...list]
      .sort((a, b) => (CLASS_ORDER[a.term_class] ?? 9) - (CLASS_ORDER[b.term_class] ?? 9) || a.code.localeCompare(b.code))
      .slice(0, 60);
  }, [terms, query]);

  const exactMatch = (terms || []).some(t => t.code === query.trim());
  const commit = term => { onSelect(term); setOpen(false); setQuery(''); };

  const memberSummary = code => {
    const members = panelIndex?.[code]?.members || [];
    return members.map(m => `${m.code}${m.minPoints > 1 ? ` ×${m.minPoints}` : ''}`).join(', ');
  };

  const rowStyle = { padding: '0.3rem 0.45rem', cursor: 'pointer', borderRadius: 6 };

  return (
    <div ref={wrapRef} style={{ position: 'relative' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 4, border: '1px solid var(--border-color, rgba(255,255,255,0.15))', borderRadius: 6, padding: '0.15rem 0.4rem' }}>
        <Search size={12} style={{ opacity: 0.6, flexShrink: 0 }} />
        <input
          type="text"
          value={open ? query : (value || '')}
          placeholder={placeholder || 'search a term…'}
          onChange={e => { setQuery(e.target.value); setOpen(true); }}
          onFocus={() => setOpen(true)}
          onKeyDown={e => { if (e.key === 'Enter' && allowFreeText && query.trim()) commit({ code: query.trim() }); }}
          style={{ width: '100%', fontSize: '0.8rem', padding: '0.15rem 0', border: 'none', background: 'transparent', fontFamily: 'monospace', outline: 'none' }}
        />
      </div>
      {selected && !open && (
        <div className="text-muted" style={{ fontSize: '0.66rem', marginTop: 2 }}>
          {selected.name} · {selected.system} · {selected.data_type}
          {selected.term_class === 'STRUCTURAL' && ' · panel'}
        </div>
      )}
      {open && (
        <div style={{
          position: 'absolute', zIndex: 30, top: '100%', left: 0, right: 0, marginTop: 3,
          maxHeight: 280, overflowY: 'auto', background: 'var(--bg-elevated, #1c2230)',
          border: '1px solid var(--border-color, rgba(255,255,255,0.18))', borderRadius: 8,
          boxShadow: '0 8px 24px rgba(0,0,0,0.35)', padding: 4,
        }}>
          {results.length === 0 && (
            <div className="text-muted" style={{ fontSize: '0.72rem', padding: '0.3rem 0.45rem' }}>no matching term</div>
          )}
          {results.map(t => {
            const isPanel = t.term_class === 'STRUCTURAL';
            return (
              <div
                key={t.code}
                onClick={() => commit(t)}
                onMouseEnter={e => { e.currentTarget.style.background = 'rgba(120,160,255,0.14)'; }}
                onMouseLeave={e => { e.currentTarget.style.background = 'transparent'; }}
                style={rowStyle}
                title={t.name}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.76rem' }}>
                  {isPanel ? <Layers size={12} style={{ color: '#ffc850' }} /> : <Activity size={12} style={{ opacity: 0.65 }} />}
                  <code style={{ fontWeight: 600 }}>{t.code}</code>
                  <span style={{ opacity: 0.85, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{t.name}</span>
                </div>
                <div className="text-muted" style={{ fontSize: '0.64rem', marginLeft: 18 }}>
                  {isPanel
                    ? `panel · ${memberSummary(t.code) || 'members in ontology'}`
                    : `${t.system} · ${t.data_type}`}
                </div>
              </div>
            );
          })}
          {allowFreeText && query.trim() && !exactMatch && (
            <div onClick={() => commit({ code: query.trim() })} style={{ ...rowStyle, fontSize: '0.72rem', borderTop: '1px solid rgba(255,255,255,0.08)', marginTop: 2 }}>
              Use “<code>{query.trim()}</code>” as a literal code
            </div>
          )}
        </div>
      )}
    </div>
  );
}
