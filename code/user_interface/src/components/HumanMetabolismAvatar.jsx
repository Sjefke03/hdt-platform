import React, { useRef, useEffect, useState } from 'react';
import * as d3 from 'd3';
import Modal from './Modal';

const ORGAN_MAPPING = {
  // Digestive System
  'Stomach': ['stomach'],
  'Liver & Gallbladder': ['liver', 'gallbladder', 'hepatic'],
  'Small Intestine': ['small intestine', 'gut', 'bowel', 'digest'],
  'Large Intestine': ['large intestine', 'colon', 'bowel', 'digest'],
  'Apendix': ['apendix', 'appendix'],
  // Endocrine System
  'Kidneys': ['kidney', 'renal'],
  'Thyroid': ['thyroid'],
  'Pancreas': ['pancreas', 'insulin', 'glucose', 'diabetes', 'sugar', 'metabol'],
  'M Reproductive System': ['reproductive', 'testis', 'prostate', 'testosterone'],
  // Circulatory System
  'Heart': ['heart', 'cardiovascular', 'cardio', 'myocard', 'coronary'],
  'Veins': ['vein', 'venous', 'deoxygenated'],
  'Arteries': ['artery', 'arterial', 'oxygenated']
};

const InlineSvg = ({ url, riskLevel, diagnoses }) => {
  const containerRef = useRef(null);
  const tooltipClassId = useRef(`tooltip-${Math.random().toString(36).substr(2, 9)}`);
  const [svgContent, setSvgContent] = useState('');

  useEffect(() => {
    fetch(url)
      .then(res => res.text())
      .then(text => setSvgContent(text))
      .catch(console.error);
  }, [url]);

  useEffect(() => {
    if (!svgContent || !containerRef.current) return;

    const svgDiv = d3.select(containerRef.current);
    const svg = svgDiv.select('svg');
    if (svg.empty()) return;

    // Disable pointer events on the root SVG so we can layer them, but re-enable on the 'Organ Group' elements.
    // Explicitly override any hardcoded pixel dimensions with 100% bounds to prevent layout blowouts.
    svg.attr('width', '100%').attr('height', '100%')
      .style('width', '100%').style('height', '100%')
      .style('display', 'block')
      .style('max-width', '100%').style('max-height', '100%')
      .attr('preserveAspectRatio', 'xMidYMid meet')
      .style('pointer-events', 'none');

    let activeIds = new Set();
    let organSeverity = {};

    diagnoses.forEach(diag => {
      // If a diagnosis is explicitly absent, we don't highlight it
      if (diag.present === false || diag.present === "false") return;

      const condition = (diag.condition || diag.name || '').toLowerCase();
      // Default to green if severity is 'low' or not high/medium but present
      let severityColor = diag.severity === 'high' ? '#ef4444' :
        diag.severity === 'medium' ? '#f59e0b' : '#10b981';

      Object.entries(ORGAN_MAPPING).forEach(([organId, keywords]) => {
        if (keywords.some(kw => condition.includes(kw))) {
          activeIds.add(organId);
          // High override medium override low
          if (!organSeverity[organId] || diag.severity === 'high' || (diag.severity === 'medium' && organSeverity[organId] !== '#ef4444')) {
            organSeverity[organId] = severityColor;
          }
        }
      });
    });

    // Tooltip setup properly scoped to not collide
    d3.selectAll(`.${tooltipClassId.current}`).remove();
    const tooltip = d3.select('body').append('div')
      .attr('class', tooltipClassId.current)
      .style('opacity', 0)
      .style('position', 'absolute')
      .style('background', 'rgba(15,20,25,0.95)')
      .style('border', '1px solid var(--border)')
      .style('color', 'white')
      .style('padding', '8px 12px')
      .style('border-radius', '6px')
      .style('pointer-events', 'none')
      .style('z-index', 9999999) // Ensures tooltips are visible even over modals
      .style('font-size', '0.85rem')
      .style('box-shadow', '0 4px 6px rgba(0,0,0,0.3)');

    // Apply colors to specific ID'd groups
    Object.keys(ORGAN_MAPPING).forEach(organId => {
      const group = svg.select(`g[id="${organId}"]`);
      if (!group.empty()) {
        const isAffected = activeIds.has(organId);
        const groupNode = group.node();
        let originalNextSibling = null;
        let isRaised = false;

        // Re-enable pointer events so it can be hovered!
        group.style('pointer-events', 'auto');
        group.style('transition', 'filter 120ms ease-out');

        // Organs keep their original SVG colors; flagged status is shown via the tooltip only.
        group.style('cursor', 'pointer');

        // Flat tooltips triggered instantly without transitioning CSS brightness
        group.on('mouseover', (event) => {
          if (!isRaised && groupNode) {
            originalNextSibling = groupNode.nextSibling;
            group.raise();
            isRaised = true;
          }
          group.style('filter', 'drop-shadow(0 0 6px rgba(0, 0, 0, 0.95)) drop-shadow(0 0 12px rgba(0, 0, 0, 0.55))');
          tooltip.style('opacity', 1);
          tooltip.html(`<strong>${organId}</strong><br/>${isAffected ? `<span style="color:${organSeverity[organId]}">Status: Flagged</span>` : 'Status: Optimal'}`)
            .style('left', (event.pageX + 15) + 'px')
            .style('top', (event.pageY - 25) + 'px');
        })
          .on('mousemove', (event) => {
            tooltip.style('left', (event.pageX + 15) + 'px')
              .style('top', (event.pageY - 25) + 'px');
          })
          .on('mouseout', () => {
            if (isRaised && groupNode && groupNode.parentNode) {
              if (originalNextSibling && originalNextSibling.parentNode === groupNode.parentNode) {
                groupNode.parentNode.insertBefore(groupNode, originalNextSibling);
              } else {
                groupNode.parentNode.appendChild(groupNode);
              }
              isRaised = false;
              originalNextSibling = null;
            }
            group.style('filter', null);
            tooltip.style('opacity', 0);
          });
      }
    });

    // Extremely important: clean up ONLY this instance's DOM node
    return () => {
      d3.selectAll(`.${tooltipClassId.current}`).remove();
    };

  }, [svgContent, diagnoses]);

  return (
    <div
      ref={containerRef}
      style={{ position: 'absolute', top: 0, left: 0, width: '100%', height: '100%', display: 'flex', justifyContent: 'center' }}
      dangerouslySetInnerHTML={{ __html: svgContent }}
    />
  );
};

export default function HumanMetabolismAvatar({ riskLevel = 'optimal', diagnoses = [] }) {
  const [selectedSvg, setSelectedSvg] = useState(null);
  const [renderKey, setRenderKey] = useState(0);

  const containerStyle = { position: 'relative', width: '100%', height: '100%', minWidth: 0, minHeight: 0, cursor: 'pointer', border: '1px solid var(--surface-2)', borderRadius: '12px', overflow: 'hidden', padding: '1rem', transition: 'all 0.2s', background: 'var(--surface-2)' };
  const avatarViewportStyle = {
    width: 'min(100%, 960px)',
    aspectRatio: '16 / 9',
    margin: '0 auto',
    position: 'relative'
  };
  const avatarStageStyle = {
    width: '100%',
    height: '100%',
    display: 'grid',
    gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
    gap: '1.5rem',
    alignItems: 'stretch'
  };

  const openSvg = (svgUrl) => {
    setRenderKey((value) => value + 1);
    setSelectedSvg(svgUrl);
  };

  const closeModal = () => {
    setSelectedSvg(null);
    setRenderKey((value) => value + 1);
  };

  return (
    <>
      <div key={`avatar-${renderKey}`} style={avatarViewportStyle}>
        <div style={avatarStageStyle}>
          <div style={containerStyle} onClick={() => openSvg("/SVGs/system-endocrine-male.svg")}>
            <InlineSvg url="/SVGs/system-endocrine-male.svg" riskLevel={riskLevel} diagnoses={diagnoses} />
          </div>
          <div style={containerStyle} onClick={() => openSvg("/SVGs/system-digestive.svg")}>
            <InlineSvg url="/SVGs/system-digestive.svg" riskLevel={riskLevel} diagnoses={diagnoses} />
          </div>
          <div style={containerStyle} onClick={() => openSvg("/SVGs/system-circulatory.svg")}>
            <InlineSvg url="/SVGs/system-circulatory.svg" riskLevel={riskLevel} diagnoses={diagnoses} />
          </div>
        </div>
      </div>

      <Modal isOpen={!!selectedSvg} onClose={closeModal}>
        <div key={`modal-${renderKey}`} style={avatarViewportStyle}>
          <InlineSvg url={selectedSvg} riskLevel={riskLevel} diagnoses={diagnoses} />
        </div>
      </Modal>
    </>
  );
}

