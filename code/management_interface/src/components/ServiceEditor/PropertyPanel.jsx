import React from 'react';
import { Trash2, ArrowUp, ArrowDown, Plus } from 'lucide-react';
import { refsForHandle } from './lib/flowToCwl';
import TermPicker from './TermPicker';
import { panelInputData } from './lib/panels';

function Field({ label, children }) {
  return (
    <div style={{ marginBottom: '0.6rem' }}>
      <label className="field-label" style={{ display: 'block', marginBottom: '0.2rem' }}>{label}</label>
      {children}
    </div>
  );
}

function TextInput({ value, onChange, placeholder, mono }) {
  return (
    <input
      type="text" value={value ?? ''} placeholder={placeholder || ''}
      onChange={e => onChange(e.target.value)}
      style={{ width: '100%', fontSize: '0.8rem', padding: '0.3rem 0.45rem', fontFamily: mono ? 'monospace' : 'inherit' }}
    />
  );
}

// Ordered source list for one handle, with coalesce reordering.
function SourceList({ node, handle, nodes, edges, onReorder }) {
  const nodeById = Object.fromEntries(nodes.map(n => [n.id, n]));
  const refs = refsForHandle(node, handle, edges, nodeById);
  if (refs.length === 0) return <span className="text-muted" style={{ fontSize: '0.74rem' }}>not connected</span>;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      {refs.length > 1 && (
        <span className="text-muted" style={{ fontSize: '0.68rem' }}>coalesce — first non-null wins</span>
      )}
      {refs.map((ref, i) => (
        <div key={`${ref}-${i}`} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: '0.74rem' }}>
          <code style={{ flex: 1 }}>{ref}</code>
          {refs.length > 1 && (
            <>
              <button className="btn btn-glass" style={{ padding: '0 4px' }} disabled={i === 0}
                onClick={() => onReorder(node.id, handle, i, i - 1)} title="Move up"><ArrowUp size={12} /></button>
              <button className="btn btn-glass" style={{ padding: '0 4px' }} disabled={i === refs.length - 1}
                onClick={() => onReorder(node.id, handle, i, i + 1)} title="Move down"><ArrowDown size={12} /></button>
            </>
          )}
        </div>
      ))}
    </div>
  );
}

// Editable string-list (in keys / out names)
function NameList({ items, onRename, onRemove, onAdd, addLabel }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
      {items.map((item, i) => (
        <div key={i} style={{ display: 'flex', gap: 4 }}>
          <input
            type="text" value={item}
            onChange={e => onRename(i, e.target.value)}
            style={{ flex: 1, fontSize: '0.76rem', padding: '0.2rem 0.4rem', fontFamily: 'monospace' }}
          />
          <button className="btn btn-glass" style={{ padding: '0 6px' }} onClick={() => onRemove(i)} title="Remove">
            <Trash2 size={12} />
          </button>
        </div>
      ))}
      <button className="btn btn-glass" style={{ fontSize: '0.72rem', padding: '0.15rem 0.4rem', alignSelf: 'flex-start' }} onClick={onAdd}>
        <Plus size={12} /> {addLabel}
      </button>
    </div>
  );
}

// A trigger is either `true` (single observation) or
// {type:'group_complete', panel:'HDT-LAB-…'} (panel/group completeness).
const isGroupTrigger = trig => !!trig && typeof trig === 'object' && trig.type === 'group_complete';

export default function PropertyPanel({
  selection, meta, setMeta, models, panels, ontologyTerms, panelIndex, nodes, edges,
  updateNodeData, renameInKey, renameOutName, removeInKey, removeOutName,
  addInKey, addOutName, selectModel, fillStepIO, reorderRefs, deleteNode,
}) {
  const node = selection ? nodes.find(n => n.id === selection) : null;
  const panelList = panels || [];

  const triggerInputs = nodes.filter(
    n => n.type === 'wfInput' && n.data.def?.trigger && n.data.def?.ontologyTermCode,
  );

  if (!node) {
    return (
      <div>
        <h4 style={{ margin: '0 0 0.6rem' }}>Service</h4>
        <Field label="service_id (slug)">
          <TextInput value={meta.service_id} onChange={v => setMeta({ ...meta, service_id: v })} mono placeholder="my-assessment" />
        </Field>
        <Field label="Display name">
          <TextInput value={meta.name} onChange={v => setMeta({ ...meta, name: v })} placeholder="My Assessment" />
        </Field>
        <Field label="Description">
          <textarea
            value={meta.description} rows={3}
            onChange={e => setMeta({ ...meta, description: e.target.value })}
            style={{ width: '100%', fontSize: '0.8rem', padding: '0.3rem 0.45rem' }}
          />
        </Field>
        <Field label="Auto-run triggers">
          {triggerInputs.length === 0 ? (
            <span className="text-muted" style={{ fontSize: '0.72rem' }}>
              No triggers declared — this service only runs on demand. Select a workflow input and tick
              “⚡ Trigger” to auto-run it when that observation arrives.
            </span>
          ) : (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
              {triggerInputs.map(n => {
                const grp = isGroupTrigger(n.data.def.trigger);
                const label = grp ? n.data.def.trigger.panel : n.data.def.ontologyTermCode;
                return (
                  <span key={n.id} title={label} style={{
                    fontSize: '0.7rem', padding: '0.1rem 0.4rem', borderRadius: 6,
                    background: 'rgba(255,200,80,0.18)', border: '1px solid rgba(255,200,80,0.4)',
                  }}>
                    ⚡ {n.data.name} <code style={{ opacity: 0.7 }}>{label}</code>
                    {grp && <span style={{ opacity: 0.7 }}> · complete</span>}
                  </span>
                );
              })}
            </div>
          )}
        </Field>
        <p className="text-muted" style={{ fontSize: '0.72rem' }}>
          Select a node on the canvas to edit it. Drag from an output handle to an input handle to wire data flow;
          a second connection onto the same input creates a <code>coalesce</code>.
        </p>
      </div>
    );
  }

  const header = (title) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.6rem' }}>
      <h4 style={{ margin: 0 }}>{title}</h4>
      <button className="btn btn-glass" style={{ padding: '0.15rem 0.4rem' }} onClick={() => deleteNode(node.id)} title="Delete node">
        <Trash2 size={14} />
      </button>
    </div>
  );

  if (node.type === 'wfInput' || node.type === 'wfOutput') {
    const isInput = node.type === 'wfInput';
    const isPanel = isInput && !!node.data.panel;
    const code = node.data.def?.ontologyTermCode || '';

    const selectTerm = (term) => {
      const picked = term?.code || '';
      if (isInput && picked && panelIndex && panelIndex[picked]) {
        // a panel term → first-class panel input (auto group-complete trigger + members)
        updateNodeData(node.id, panelInputData(node, { code: picked }, panelIndex));
        return;
      }
      const def = { ...node.data.def };
      if (picked) def.ontologyTermCode = picked; else delete def.ontologyTermCode;
      // leaving a panel (or clearing the code) drops its implicit group trigger
      if (!picked || node.data.panel) delete def.trigger;
      updateNodeData(node.id, { panel: false, members: undefined, def });
    };

    const reqMin = isPanel
      ? Object.fromEntries(((panelIndex?.[code]?.attributes?.completeness?.required_members) || []).map(m => [m.code, m.min_points]))
      : {};

    return (
      <div>
        {header(isInput ? (isPanel ? 'Panel input (grouped observation)' : 'Workflow input') : 'Workflow output')}
        <Field label="Name">
          <TextInput value={node.data.name} onChange={v => updateNodeData(node.id, { name: v })} mono />
        </Field>
        {!isPanel && (
          <Field label="Type">
            <TextInput value={node.data.def?.type || ''} mono placeholder="float | object | string (append ? for optional)"
              onChange={v => updateNodeData(node.id, { def: { ...node.data.def, type: v } })} />
          </Field>
        )}
        <Field label={isInput ? 'Ontology term / panel' : 'Ontology term code'}>
          <TermPicker
            value={code}
            terms={isInput ? ontologyTerms : (ontologyTerms || []).filter(t => t.term_class !== 'STRUCTURAL')}
            panelIndex={panelIndex}
            onSelect={selectTerm}
            placeholder={isInput ? 'search a term or OGTT panel…' : 'search a term…'}
          />
        </Field>

        {isPanel && (
          <Field label="Expands to (members)">
            <div style={{
              fontSize: '0.72rem', border: '1px solid rgba(255,200,80,0.35)',
              background: 'rgba(255,200,80,0.08)', borderRadius: 8, padding: '0.4rem 0.5rem',
            }}>
              <div style={{ marginBottom: 5 }}>
                ⚡ Fires once when this panel’s observation group is complete (per the ontology’s
                completeness rule). Addressable as one term; the platform reconstructs each member’s
                series from the grouped draws and hands them to the model.
              </div>
              {(node.data.members || []).map(m => (
                <div key={m.code} style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                  <code>{m.code}</code>
                  <span className="text-muted">{m.type}{reqMin[m.code] ? ` · min ${reqMin[m.code]}` : ''}</span>
                </div>
              ))}
              {(node.data.members || []).length === 0 && (
                <span className="text-muted">no members found in the ontology for this panel.</span>
              )}
            </div>
          </Field>
        )}

        {isInput && !isPanel && (() => {
          const trig = node.data.def?.trigger;
          const mode = isGroupTrigger(trig) ? 'group' : (trig ? 'single' : 'none');
          const hasCode = !!node.data.def?.ontologyTermCode;
          const setTrigger = next => {
            const def = { ...node.data.def };
            if (next === undefined) delete def.trigger; else def.trigger = next;
            updateNodeData(node.id, { def });
          };
          return (
            <Field label="Auto-run trigger">
              <select
                value={mode} disabled={!hasCode}
                onChange={e => {
                  if (e.target.value === 'none') setTrigger(undefined);
                  else if (e.target.value === 'single') setTrigger(true);
                  else setTrigger({ type: 'group_complete', panel: trig?.panel || '' });
                }}
                style={{ width: '100%', fontSize: '0.78rem', padding: '0.3rem 0.45rem',
                         opacity: hasCode ? 1 : 0.55 }}
              >
                <option value="none">No trigger — run on demand only</option>
                <option value="single">⚡ On this observation (single)</option>
                <option value="group">⚡ On observation-group completeness (panel)</option>
              </select>

              {mode === 'group' && (
                <div style={{ marginTop: 6 }}>
                  <select
                    value={trig?.panel || ''}
                    onChange={e => setTrigger({ type: 'group_complete', panel: e.target.value })}
                    style={{ width: '100%', fontSize: '0.78rem', padding: '0.3rem 0.45rem' }}
                  >
                    <option value="">— select a panel (STRUCTURAL) term —</option>
                    {panelList.map(p => (
                      <option key={p.code} value={p.code}>{p.name} ({p.code})</option>
                    ))}
                  </select>
                  <span className="text-muted" style={{ fontSize: '0.68rem', display: 'block', marginTop: 3 }}>
                    Tip: pick the panel term directly in the term selector above to make it a
                    first-class panel input that auto-expands to its members.
                  </span>
                </div>
              )}
              {!hasCode && (
                <span className="text-muted" style={{ fontSize: '0.68rem' }}>
                  Set an ontology term code first — the trigger matches incoming observations by code.
                </span>
              )}
            </Field>
          );
        })()}

        {!isInput && (
          <Field label="Source(s)">
            <SourceList node={node} handle="value" nodes={nodes} edges={edges} onReorder={reorderRefs} />
          </Field>
        )}

        {!isInput && (() => {
          // Notifications are declared on an output and materialised into a service-scoped
          // notifiable on upload. A user opts in/out per service in their app.
          const notif = node.data.def?.notification;
          const hasCode = !!code;
          const setNotif = next => {
            const def = { ...node.data.def };
            if (next === undefined) delete def.notification; else def.notification = next;
            updateNodeData(node.id, { def });
          };
          const patch = (changes) => setNotif({ condition_type: 'PRESENT', message: '', enabled_by_default: false, ...notif, ...changes });
          const cond = notif?.condition_type || 'PRESENT';
          return (
            <Field label="Notification (nudge)">
              {!hasCode ? (
                <span className="text-muted" style={{ fontSize: '0.68rem' }}>
                  Set an ontology term code first — a nudge fires on this output’s term.
                </span>
              ) : (
                <>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.76rem' }}>
                    <input type="checkbox" checked={!!notif}
                      onChange={e => setNotif(e.target.checked ? { condition_type: 'PRESENT', message: '', enabled_by_default: false } : undefined)} />
                    Emit a nudge from this output
                  </label>
                  {notif && (
                    <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <select
                        value={cond}
                        onChange={e => patch({ condition_type: e.target.value, ...(e.target.value === 'PRESENT' ? { threshold: undefined } : {}) })}
                        style={{ width: '100%', fontSize: '0.78rem', padding: '0.3rem 0.45rem' }}
                      >
                        <option value="PRESENT">When the term is present</option>
                        <option value="THRESHOLD_GT">When value &gt; threshold</option>
                        <option value="THRESHOLD_LT">When value &lt; threshold</option>
                      </select>
                      {cond !== 'PRESENT' && (
                        <input type="number" value={notif.threshold ?? ''} placeholder="threshold"
                          onChange={e => patch({ threshold: e.target.value === '' ? null : parseFloat(e.target.value) })}
                          style={{ width: '100%', fontSize: '0.78rem', padding: '0.3rem 0.45rem' }} />
                      )}
                      <TextInput value={notif.display_name} placeholder="Short label (shown in user settings)"
                        onChange={v => patch({ display_name: v })} />
                      <textarea value={notif.message ?? ''} rows={2} placeholder="Nudge message shown to the user"
                        onChange={e => patch({ message: e.target.value })}
                        style={{ width: '100%', fontSize: '0.8rem', padding: '0.3rem 0.45rem' }} />
                      <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.76rem' }}>
                        <input type="checkbox" checked={!!notif.enabled_by_default}
                          onChange={e => patch({ enabled_by_default: e.target.checked })} />
                        On by default for new users
                      </label>
                    </div>
                  )}
                </>
              )}
            </Field>
          );
        })()}
      </div>
    );
  }

  // step node
  const currentSlug = String(node.data.run || '').split(':')[0];
  return (
    <div>
      {header('Step')}
      <Field label="Step name">
        <TextInput value={node.data.stepName} onChange={v => updateNodeData(node.id, { stepName: v })} mono />
      </Field>
      <Field label="Executable">
        <select
          value={currentSlug}
          onChange={e => { if (e.target.value) selectModel(node.id, e.target.value); }}
          style={{ width: '100%', fontSize: '0.8rem', padding: '0.3rem 0.45rem' }}
        >
          <option value="">— select a registered executable —</option>
          {(models || []).map(m => (
            <option key={m.executable_id} value={m.executable_id}>{m.executable_id} ({m.version || '?'})</option>
          ))}
        </select>
        {node.data.run && <div className="text-muted" style={{ fontSize: '0.7rem', marginTop: 2 }}>run: <code>{node.data.run}</code></div>}
        {currentSlug && (
          <div style={{ display: 'flex', gap: 4, marginTop: 4, flexWrap: 'wrap' }}>
            <button className="btn btn-glass" style={{ fontSize: '0.7rem', padding: '0.15rem 0.4rem' }}
              onClick={() => fillStepIO(node.id)} title="Add any inputs/outputs the executable declares that aren't on this step yet (keeps your wiring)">
              Re-sync IO from executable
            </button>
            <button className="btn btn-glass" style={{ fontSize: '0.7rem', padding: '0.15rem 0.4rem' }}
              onClick={() => { if (window.confirm('Reset this step’s inputs/outputs to the executable defaults? Connections to removed handles are dropped.')) fillStepIO(node.id, { replace: true }); }}
              title="Reset handles to exactly the executable's IO (drops edges on removed handles)">
              Reset to defaults
            </button>
          </div>
        )}
      </Field>
      <Field label="Condition (when) — leave empty to always run">
        <TextInput value={node.data.when} mono placeholder="inputs.patient_weight < 75"
          onChange={v => updateNodeData(node.id, { when: v })} />
      </Field>
      <Field label="Inputs (in keys — term codes or param names)">
        <NameList
          items={node.data.inKeys}
          onRename={(i, v) => renameInKey(node.id, i, v)}
          onRemove={i => removeInKey(node.id, i)}
          onAdd={() => addInKey(node.id)}
          addLabel="Add input"
        />
      </Field>
      <Field label="Outputs (out names)">
        <NameList
          items={node.data.outNames}
          onRename={(i, v) => renameOutName(node.id, i, v)}
          onRemove={i => removeOutName(node.id, i)}
          onAdd={() => addOutName(node.id)}
          addLabel="Add output"
        />
      </Field>
      {node.data.inKeys.map(key => (
        <Field key={key} label={`Source for '${key}'`}>
          <SourceList node={node} handle={key} nodes={nodes} edges={edges} onReorder={reorderRefs} />
        </Field>
      ))}
    </div>
  );
}
