import React, { useCallback, useState } from 'react';
import { Upload } from 'lucide-react';
import { PageHeader } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';
import UploadModal from './UploadModal';
import { ontologyUploadConfig } from './uploadConfigs';
import OntologyGraphBrowser from './OntologyGraphBrowser';
import OntologySystemBrowser from './OntologySystemBrowser';
import OntologyRelationsBrowser from './OntologyRelationsBrowser';

export default function OntologyManagement() {
  const [uploadOpen, setUploadOpen] = useState(false);
  // Bumping the key remounts the explorer children, reloading from scratch —
  // used by the header Reload button and after a successful upload.
  const [refreshKey, setRefreshKey] = useState(0);

  // Shared filter/highlight state driving the graph from the two browsers.
  const [activeSystems, setActiveSystems] = useState(null);   // Set<name> | null = all
  const [activeRelTypes, setActiveRelTypes] = useState(null); // Set<type> | null = all
  const [showEdgeLabels, setShowEdgeLabels] = useState(false);
  const [focused, setFocused] = useState(null);               // {id,code,name,system} | null
  const [systemColors, setSystemColors] = useState({});       // name -> color (from graph)
  const [relTypes, setRelTypes] = useState([]);               // relation types present in graph
  // Bumping this reloads ONLY the graph (preserving filters/focus/expanded state) —
  // used after manually adding a term so the new node appears.
  const [graphReloadKey, setGraphReloadKey] = useState(0);
  const reloadGraph = useCallback(() => setGraphReloadKey(k => k + 1), []);

  const refresh = () => {
    setFocused(null);
    setActiveSystems(null);
    setActiveRelTypes(null);
    setRefreshKey(k => k + 1);
  };

  const onMetaLoaded = useCallback(({ colors, relTypes: rts }) => {
    setSystemColors(colors);
    setRelTypes(rts);
  }, []);

  // Generic toggle over a "null = all" filter set, collapsing back to null when
  // everything is selected again.
  function makeToggle(setter, allValues) {
    return name => setter(cur => {
      const all = allValues();
      const base = cur ? new Set(cur) : new Set(all);
      if (base.has(name)) base.delete(name); else base.add(name);
      return all.length && base.size === all.length ? null : base;
    });
  }
  const toggleSystem = useCallback(makeToggle(setActiveSystems, () => Object.keys(systemColors)), [systemColors]);
  const toggleRelType = useCallback(makeToggle(setActiveRelTypes, () => relTypes), [relTypes]);

  // Bulk filter controls. null = all selected; empty Set = none selected.
  const selectAllSystems = useCallback(() => setActiveSystems(null), []);
  const deselectAllSystems = useCallback(() => setActiveSystems(new Set()), []);
  const selectAllRelTypes = useCallback(() => setActiveRelTypes(null), []);
  const deselectAllRelTypes = useCallback(() => setActiveRelTypes(new Set()), []);

  // Focusing a term also makes sure its system is visible in the graph.
  const focusTerm = useCallback(term => {
    setFocused(term);
    if (term) {
      setActiveSystems(cur => {
        if (!cur || cur.has(term.system)) return cur;
        const next = new Set(cur);
        next.add(term.system);
        return next;
      });
    }
  }, []);

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Ontology Management"
        subtitle="Upload ontology systems, explore the term graph, and filter or highlight terms"
        actions={(
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button className="btn btn-primary" onClick={() => setUploadOpen(true)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Upload size={16} /> Upload Ontology
            </button>
            <ReloadButton onClick={refresh}>Reload Ontologies</ReloadButton>
          </div>
        )}
      />

      <UploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        config={ontologyUploadConfig}
        onSuccess={refresh}
      />

      <div className="ontology-explorer-layout" key={refreshKey}>
        <OntologyGraphBrowser
          activeSystems={activeSystems}
          focusedId={focused?.id || null}
          onFocusChange={focusTerm}
          activeRelTypes={activeRelTypes}
          showEdgeLabels={showEdgeLabels}
          onMetaLoaded={onMetaLoaded}
          reloadSignal={graphReloadKey}
        />
        <div className="ontology-side">
          <OntologySystemBrowser
            activeSystems={activeSystems}
            onToggleSystem={toggleSystem}
            onSelectAll={selectAllSystems}
            onDeselectAll={deselectAllSystems}
            focused={focused}
            onFocusTerm={focusTerm}
            systemColors={systemColors}
            onChanged={reloadGraph}
          />
          <OntologyRelationsBrowser
            relTypes={relTypes}
            activeRelTypes={activeRelTypes}
            onToggleRelType={toggleRelType}
            onSelectAllRelTypes={selectAllRelTypes}
            onDeselectAllRelTypes={deselectAllRelTypes}
            showEdgeLabels={showEdgeLabels}
            onToggleEdgeLabels={() => setShowEdgeLabels(v => !v)}
            focused={focused}
            systemColors={systemColors}
          />
        </div>
      </div>
    </div>
  );
}
