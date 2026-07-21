import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Maximize2, Minimize2, Settings, X } from 'lucide-react';
import * as d3 from 'd3';
import { SectionCard, StateMessage } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Default force parameters (also the slider starting points).
const DEFAULTS = { charge: -160, linkDistance: 60, linkStrength: 0.3, collide: 16, center: 0.1 };

// Compact labeled slider used in the layout-controls overlay. Module scope so it
// isn't re-created each render; takes only primitives + a setter (no closures).
function SliderRow({ label, value, min, max, step, onChange }) {
  return (
    <label style={{ display: 'block', marginBottom: '0.55rem' }}>
      <span className="flex-between" style={{ fontSize: '0.74rem' }}>
        <span>{label}</span><span className="text-muted">{value}</span>
      </span>
      <input
        type="range" min={min} max={max} step={step} value={value}
        onChange={e => onChange(Number(e.target.value))}
        style={{ width: '100%' }}
      />
    </label>
  );
}

// Visual ontology explorer (D3 force graph). It is *controlled*: the system
// filter and the focused term come in as props so the sibling term browser can
// drive it as a filter/highlighter. The graph keeps only its own view controls
// (relation-type filter, edge labels, layout physics, fullscreen) and a legend.
export default function OntologyGraphBrowser({
  activeSystems = null,        // Set<systemName> | null = all
  focusedId = null,            // term id to highlight, or null
  onFocusChange,               // (node|null) => void — clicking a node
  activeRelTypes = null,       // Set<relType> | null = all (controlled by relations browser)
  showEdgeLabels = false,      // controlled by relations browser
  onMetaLoaded,                // ({colors, relTypes}) => void — share scale + relation types
  reloadSignal = 0,            // bump to reload the graph (e.g. after adding a term)
}) {
  const svgRef = useRef(null);
  const fsRef = useRef(null);                        // fullscreen target (wraps the card)
  const simRef = useRef(null);                       // live d3 simulation
  const centerRef = useRef(null);                    // forceCenter instance (for resize recenter)
  const fxRef = useRef(null);                        // forceX (center gravity) — for resize + live tune
  const fyRef = useRef(null);                        // forceY (center gravity)
  const repaintRef = useRef(null);                   // manual position paint fn (frozen mode)
  const animRef = useRef(true);                      // mirror of animationEnabled for drag closures
  const [graph, setGraph] = useState(null);          // { nodes, edges }
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [isFullscreen, setIsFullscreen] = useState(false);

  // Layout-physics controls (overlay). Applied live to the running simulation.
  const [showControls, setShowControls] = useState(false);
  const [animationEnabled, setAnimationEnabled] = useState(true);
  const [chargeStrength, setChargeStrength] = useState(DEFAULTS.charge);
  const [linkDistance, setLinkDistance] = useState(DEFAULTS.linkDistance);
  const [linkStrength, setLinkStrength] = useState(DEFAULTS.linkStrength);
  const [collideRadius, setCollideRadius] = useState(DEFAULTS.collide);
  const [centerForce, setCenterForce] = useState(DEFAULTS.center);   // pulls nodes toward center

  // Keep the drag closures' view of the freeze state fresh (Effect 1 doesn't
  // depend on animationEnabled, so a captured value would go stale).
  useEffect(() => { animRef.current = animationEnabled; }, [animationEnabled]);

  // Sync local state with the browser's fullscreen state (covers the button, Esc,
  // and F11). The native API drives this; we never force it ourselves.
  useEffect(() => {
    const onFs = () => setIsFullscreen(
      !!(document.fullscreenElement || document.webkitFullscreenElement),
    );
    document.addEventListener('fullscreenchange', onFs);
    document.addEventListener('webkitfullscreenchange', onFs);
    return () => {
      document.removeEventListener('fullscreenchange', onFs);
      document.removeEventListener('webkitfullscreenchange', onFs);
    };
  }, []);

  function toggleFullscreen() {
    const el = fsRef.current;
    if (!el) return;
    if (!(document.fullscreenElement || document.webkitFullscreenElement)) {
      (el.requestFullscreen || el.webkitRequestFullscreen)?.call(el);
    } else {
      (document.exitFullscreen || document.webkitExitFullscreen)?.call(document);
    }
  }

  async function load() {
    setLoading(true);
    setError('');
    try {
      const res = await fetch(`${API_BASE}/api/ontology/graph`);
      const data = await res.json();
      const g = data.data || { nodes: [], edges: [] };
      setGraph({ nodes: g.nodes || [], edges: g.edges || [] });
    } catch (err) {
      setError(err.message || 'Unable to load ontology graph');
      setGraph({ nodes: [], edges: [] });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  // Reload the graph when the parent signals a change (e.g. a term was added).
  // Guarded so the initial value (0) doesn't double-load on mount.
  useEffect(() => { if (reloadSignal) load(); }, [reloadSignal]);

  const systems = useMemo(
    () => (graph ? [...new Set(graph.nodes.map(n => n.system))].sort() : []),
    [graph],
  );
  const relTypes = useMemo(
    () => (graph ? [...new Set(graph.edges.map(e => e.type))].sort() : []),
    [graph],
  );
  const color = useMemo(
    () => d3.scaleOrdinal(d3.schemeTableau10).domain(systems),
    [systems],
  );

  // Hand the colour scale + relation types up so the system browser can show
  // matching swatches and the relations browser can offer the relation filter.
  useEffect(() => {
    if (systems.length && onMetaLoaded) {
      const colors = {};
      systems.forEach(s => { colors[s] = color(s); });
      onMetaLoaded({ colors, relTypes });
    }
  }, [systems, relTypes, color, onMetaLoaded]);

  // Filtered subgraph. Copy nodes/edges because d3-force mutates them and
  // replaces edge endpoints with node object references.
  const view = useMemo(() => {
    if (!graph) return null;
    const nodes = graph.nodes
      .filter(n => !activeSystems || activeSystems.has(n.system))
      .map(n => ({ ...n }));
    const ids = new Set(nodes.map(n => n.id));
    const edges = graph.edges
      .filter(e => (!activeRelTypes || activeRelTypes.has(e.type)) && ids.has(e.source) && ids.has(e.target))
      .map(e => ({ ...e }));
    return { nodes, edges };
  }, [graph, activeSystems, activeRelTypes]);

  const selectedNode = useMemo(
    () => view?.nodes.find(n => n.id === focusedId) || null,
    [view, focusedId],
  );

  // Effect 1: (re)build the simulation whenever the filtered view changes.
  useEffect(() => {
    if (!view || !svgRef.current) return;
    const svg = d3.select(svgRef.current);
    svg.selectAll('*').remove();
    const { width, height } = svgRef.current.getBoundingClientRect();
    const root = svg.append('g');
    svg.call(
      d3.zoom().scaleExtent([0.2, 5]).on('zoom', ev => root.attr('transform', ev.transform)),
    );

    const link = root.append('g').selectAll('line')
      .data(view.edges).join('line')
      .attr('class', 'og-link')
      .attr('stroke', 'var(--surface-border-light)')
      .attr('stroke-width', 1.2);

    // Relation-type labels on edges. Created hidden; visibility is driven by the
    // highlight effect (toggle checkbox, or the focused node's neighborhood).
    const linkLabel = root.append('g').selectAll('text')
      .data(view.edges).join('text')
      .attr('class', 'og-linklabel')
      .text(d => d.type)
      .attr('font-size', 7.5)
      .attr('text-anchor', 'middle')
      .attr('fill', 'var(--primary-color)')
      .attr('opacity', 0)
      .style('pointer-events', 'none');

    const node = root.append('g').selectAll('circle')
      .data(view.nodes).join('circle')
      .attr('class', 'og-node')
      .attr('r', 7)
      .attr('fill', d => color(d.system))
      .style('cursor', 'pointer')
      .on('click', (ev, d) => { ev.stopPropagation(); onFocusChange?.(focusedId === d.id ? null : d); })
      .call(d3.drag()
        .on('start', (ev, d) => { if (!ev.active && animRef.current) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
        .on('drag', (ev, d) => { d.fx = ev.x; d.fy = ev.y; if (!animRef.current) { sim.tick(1); paint(); } })
        .on('end', (ev, d) => { if (!ev.active && animRef.current) sim.alphaTarget(0); d.fx = null; d.fy = null; }));
    node.append('title').text(d => `${d.code} — ${d.name} (${d.system})`);

    const label = root.append('g').selectAll('text')
      .data(view.nodes).join('text')
      .attr('class', 'og-label')
      .text(d => d.code)
      .attr('font-size', 9).attr('dx', 9).attr('dy', 3)
      .attr('fill', 'var(--text-muted-light)')
      .style('pointer-events', 'none');

    svg.on('click', () => onFocusChange?.(null));

    // Position painter — reused by the tick handler and by manual ticks while frozen.
    const paint = () => {
      link.attr('x1', d => d.source.x).attr('y1', d => d.source.y)
          .attr('x2', d => d.target.x).attr('y2', d => d.target.y);
      linkLabel.attr('x', d => (d.source.x + d.target.x) / 2)
               .attr('y', d => (d.source.y + d.target.y) / 2 - 2);
      node.attr('cx', d => d.x).attr('cy', d => d.y);
      label.attr('x', d => d.x).attr('y', d => d.y);
    };
    repaintRef.current = paint;

    const center = d3.forceCenter(width / 2, height / 2);
    centerRef.current = center;
    // Center gravity: pull every node toward the middle so unconnected nodes
    // (which feel only repulsion) settle near the centre instead of drifting out.
    const fx = d3.forceX(width / 2).strength(centerForce);
    const fy = d3.forceY(height / 2).strength(centerForce);
    fxRef.current = fx;
    fyRef.current = fy;

    // Build forces from the CURRENT control values so a filter-driven rebuild
    // keeps the user's chosen physics instead of snapping back to defaults.
    const sim = d3.forceSimulation(view.nodes)
      .force('link', d3.forceLink(view.edges).id(d => d.id).distance(linkDistance).strength(linkStrength))
      .force('charge', d3.forceManyBody().strength(chargeStrength))
      .force('center', center)
      .force('x', fx)
      .force('y', fy)
      .force('collide', d3.forceCollide(collideRadius))
      .on('tick', paint);
    simRef.current = sim;

    // Built while frozen: settle once synchronously, then stay stopped.
    if (!animRef.current) {
      sim.stop();
      sim.tick(30);     // tick() does NOT fire the 'tick' listener…
      paint();          // …so paint manually.
    }

    return () => {
      sim.stop();
      if (simRef.current === sim) {
        simRef.current = null; repaintRef.current = null;
        centerRef.current = null; fxRef.current = null; fyRef.current = null;
      }
    };
  // Force params are intentionally omitted: changing a slider must NOT rebuild
  // (the live-update effect mutates the running sim). focusedId is also omitted so
  // focusing doesn't rebuild (handled by the highlight effect); animationEnabled is
  // read via animRef.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, color]);

  // Effect 1b: apply control changes to the running simulation WITHOUT a rebuild.
  useEffect(() => {
    const sim = simRef.current;
    if (!sim) return;
    sim.force('charge').strength(chargeStrength);
    const lf = sim.force('link');
    if (lf) lf.distance(linkDistance).strength(linkStrength);
    sim.force('collide').radius(collideRadius);
    fxRef.current?.strength(centerForce);
    fyRef.current?.strength(centerForce);
    if (animationEnabled) {
      sim.alpha(0.3).restart();           // decaying reheat (NOT alphaTarget — that never decays)
    } else {
      sim.stop();
      sim.tick(20);
      repaintRef.current?.();
    }
  }, [chargeStrength, linkDistance, linkStrength, collideRadius, centerForce, animationEnabled]);

  // Effect 1c: recenter the layout when the SVG box changes (fires on fullscreen
  // enter/exit and any container resize) without rebuilding — positions are kept.
  useEffect(() => {
    const el = svgRef.current;
    if (!el) return undefined;
    const ro = new ResizeObserver(() => {
      const sim = simRef.current; const center = centerRef.current;
      if (!sim || !center) return;
      const { width, height } = el.getBoundingClientRect();
      if (!width || !height) return;
      center.x(width / 2).y(height / 2);
      fxRef.current?.x(width / 2);
      fyRef.current?.y(height / 2);
      if (animRef.current) sim.alpha(0.2).restart();
      else { sim.tick(10); repaintRef.current?.(); }
    });
    ro.observe(el);
    return () => ro.disconnect();
  // Re-run once the SVG exists (graph load renders it) and on reloads, so the
  // observer is actually attached to the live element.
  }, [graph]);

  // Effect 2: highlight the focused node's neighborhood (attributes only).
  useEffect(() => {
    if (!view || !svgRef.current) return;
    const svg = d3.select(svgRef.current);
    const focus = focusedId;

    let neighbors = null;
    if (focus) {
      neighbors = new Set([focus]);
      view.edges.forEach(e => {
        const s = e.source.id ?? e.source;
        const t = e.target.id ?? e.target;
        if (s === focus) neighbors.add(t);
        if (t === focus) neighbors.add(s);
      });
    }
    const nodeOn = d => (neighbors ? neighbors.has(d.id) : true);

    svg.selectAll('.og-node')
      .attr('opacity', d => (nodeOn(d) ? 1 : 0.12))
      .attr('stroke', d => (d.id === focus ? 'var(--primary-color)' : null))
      .attr('stroke-width', d => (d.id === focus ? 2.5 : 0));
    svg.selectAll('.og-label').attr('opacity', d => (nodeOn(d) ? 1 : 0.08));
    svg.selectAll('.og-link').attr('opacity', e => {
      if (!focus) return 0.6;
      const s = e.source.id ?? e.source;
      const t = e.target.id ?? e.target;
      return (s === focus || t === focus) ? 0.9 : 0.06;
    });
    // Edge labels: reveal the focused node's relations; otherwise show all of
    // them only when the checkbox is on.
    svg.selectAll('.og-linklabel').attr('opacity', e => {
      const s = e.source.id ?? e.source;
      const t = e.target.id ?? e.target;
      if (focus) return (s === focus || t === focus) ? 0.95 : 0;
      return showEdgeLabels ? 0.7 : 0;
    });
  }, [view, focusedId, showEdgeLabels]);

  const card = (
    <SectionCard
      title="Term Graph"
      subtitle="Visual explorer — colored by system. Use the browsers to filter and highlight terms."
      className={isFullscreen ? 'og-fullscreen-card' : ''}
      bodyStyle={isFullscreen ? { flex: 1, minHeight: 0 } : undefined}
      actions={(
        <div className="flex-row" style={{ gap: '0.5rem' }}>
          <button
            className="btn btn-glass"
            onClick={toggleFullscreen}
            style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}
            title={isFullscreen ? 'Exit fullscreen (Esc)' : 'View graph fullscreen'}
          >
            {isFullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            {isFullscreen ? 'Exit' : 'Fullscreen'}
          </button>
          <ReloadButton onClick={load} loading={loading}>Reload Graph</ReloadButton>
        </div>
      )}
    >
      {error && <StateMessage state="error" message={error} />}
      {!graph || graph.nodes.length === 0 ? (
        <StateMessage
          state="info"
          message={loading ? 'Loading graph…' : 'No terms found. Upload an ontology system to populate the graph.'}
        />
      ) : (
        <>
          <div
            style={{
              position: 'relative',
              ...(isFullscreen ? { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' } : {}),
            }}
          >
            <svg
              ref={svgRef}
              style={{
                width: '100%',
                height: isFullscreen ? '100%' : 'calc(100vh - 250px)',
                flex: isFullscreen ? 1 : undefined,
                minHeight: isFullscreen ? 0 : 480,
                border: '1px solid var(--surface-border-light)',
                borderRadius: 12,
                background: 'rgba(255,255,255,0.4)',
              }}
            />
            <div className="text-muted" style={{ position: 'absolute', bottom: 8, left: 12, fontSize: '0.75rem' }}>
              {view.nodes.length} terms · {view.edges.length} relations · scroll to zoom, drag to pan
            </div>
            {selectedNode && (
              <div className="glass-panel" style={{ position: 'absolute', top: 12, right: 12, maxWidth: 260, padding: '0.75rem 1rem', fontSize: '0.82rem' }}>
                <div className="flex-between">
                  <strong>{selectedNode.code}</strong>
                  <span style={{ width: 12, height: 12, borderRadius: 3, background: color(selectedNode.system), display: 'inline-block' }} />
                </div>
                <p style={{ margin: '0.3rem 0 0' }}>{selectedNode.name}</p>
                <p className="text-muted" style={{ margin: '0.3rem 0 0', fontSize: '0.75rem' }}>
                  {selectedNode.system} · {selectedNode.data_type}
                </p>
              </div>
            )}

            {/* Layout-physics controls overlay (bottom-right). Lives inside the card,
                so it travels into native fullscreen too. */}
            <div style={{ position: 'absolute', bottom: 12, right: 12, zIndex: 5 }}>
              {!showControls ? (
                <button
                  className="btn btn-glass"
                  onClick={() => setShowControls(true)}
                  style={{ padding: '0.4rem', display: 'inline-flex' }}
                  title="Layout controls"
                  aria-label="Show layout controls"
                >
                  <Settings size={16} />
                </button>
              ) : (
                <div className="glass-panel" style={{ padding: '0.7rem 0.85rem', width: 210, fontSize: '0.8rem' }}>
                  <div className="flex-between" style={{ marginBottom: '0.55rem' }}>
                    <strong>Layout</strong>
                    <button
                      className="btn btn-glass"
                      onClick={() => setShowControls(false)}
                      style={{ padding: '0.15rem', display: 'inline-flex' }}
                      title="Hide layout controls"
                      aria-label="Hide layout controls"
                    >
                      <X size={14} />
                    </button>
                  </div>
                  <label className="flex-between" style={{ marginBottom: '0.6rem', cursor: 'pointer' }}>
                    <span>Animate</span>
                    <input
                      type="checkbox"
                      checked={animationEnabled}
                      onChange={e => setAnimationEnabled(e.target.checked)}
                    />
                  </label>
                  <SliderRow label="Charge" value={chargeStrength} min={-400} max={0} step={5} onChange={setChargeStrength} />
                  <SliderRow label="Center pull" value={centerForce} min={0} max={0.5} step={0.01} onChange={setCenterForce} />
                  <SliderRow label="Link distance" value={linkDistance} min={10} max={300} step={5} onChange={setLinkDistance} />
                  <SliderRow label="Link strength" value={linkStrength} min={0} max={1} step={0.05} onChange={setLinkStrength} />
                  <SliderRow label="Collide" value={collideRadius} min={0} max={60} step={1} onChange={setCollideRadius} />
                  <button
                    className="btn btn-glass"
                    style={{ width: '100%', marginTop: '0.2rem', padding: '0.25rem', fontSize: '0.76rem' }}
                    onClick={() => {
                      setChargeStrength(DEFAULTS.charge);
                      setLinkDistance(DEFAULTS.linkDistance);
                      setLinkStrength(DEFAULTS.linkStrength);
                      setCollideRadius(DEFAULTS.collide);
                      setCenterForce(DEFAULTS.center);
                      setAnimationEnabled(true);
                    }}
                  >
                    Reset
                  </button>
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </SectionCard>
  );

  // The wrapper is the native-fullscreen target. When the browser promotes it
  // (requestFullscreen), the .og-fs-container CSS makes it fill the screen and the
  // card/body/wrapper/svg flex chain makes the graph fill that box vertically.
  return <div ref={fsRef} className="og-fs-container">{card}</div>;
}
