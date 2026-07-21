import React, { useEffect, useRef } from 'react';
import * as d3 from 'd3';

const D3ActivityChart = () => {
  const chartRef = useRef(null);

  useEffect(() => {
    if (!chartRef.current) return;

    // Clear previous renders (important for React strict mode / re-renders)
    d3.select(chartRef.current).selectAll('*').remove();

    // Setup Dimensions
    const container = chartRef.current;
    const margin = { top: 20, right: 30, bottom: 30, left: 40 };
    const width = container.clientWidth - margin.left - margin.right;
    const height = 300 - margin.top - margin.bottom;

    // Generate Mock Data (Smooth Spline Data)
    const data = d3.range(0, 10).map(i => ({
      day: i,
      value: 30 + Math.random() * 50 + Math.sin(i) * 20
    }));

    // Setup Scales
    const x = d3.scaleLinear()
      .domain(d3.extent(data, d => d.day))
      .range([0, width]);

    const y = d3.scaleLinear()
      .domain([0, d3.max(data, d => d.value) + 20])
      .range([height, 0]);

    // Setup SVG
    const svg = d3.select(chartRef.current)
      .append('svg')
      .attr('width', width + margin.left + margin.right)
      .attr('height', height + margin.top + margin.bottom)
      .append('g')
      .attr('transform', `translate(${margin.left},${margin.top})`);

    // Define Gradients
    const defs = svg.append("defs");
    const areaGradient = defs.append("linearGradient")
      .attr("id", "area-gradient")
      .attr("x1", "0%").attr("y1", "0%")
      .attr("x2", "0%").attr("y2", "100%");
      
    areaGradient.append("stop").attr("offset", "0%").attr("stop-color", "var(--primary-color)").attr("stop-opacity", 0.5);
    areaGradient.append("stop").attr("offset", "100%").attr("stop-color", "var(--primary-color)").attr("stop-opacity", 0.0);

    const lineGradient = defs.append("linearGradient")
      .attr("id", "line-gradient")
      .attr("x1", "0%").attr("y1", "0%")
      .attr("x2", "100%").attr("y2", "0%");

    lineGradient.append("stop").attr("offset", "0%").attr("stop-color", "var(--primary-color)");
    lineGradient.append("stop").attr("offset", "100%").attr("stop-color", "var(--accent-color)");

    // Generators
    const line = d3.line()
      .curve(d3.curveMonotoneX)
      .x(d => x(d.day))
      .y(d => y(d.value));

    const area = d3.area()
      .curve(d3.curveMonotoneX)
      .x(d => x(d.day))
      .y0(height)
      .y1(d => y(d.value));

    // Draw Axes
    const xAxis = d3.axisBottom(x).ticks(5).tickFormat(d => `Day ${d+1}`);
    const yAxis = d3.axisLeft(y).ticks(5);

    svg.append('g')
      .attr('transform', `translate(0,${height})`)
      .call(xAxis)
      .attr('color', 'var(--text-muted-dark)')
      .selectAll('text').style('font-family', 'Outfit');

    svg.append('g')
      .call(yAxis)
      .attr('color', 'var(--text-muted-dark)')
      .selectAll('text').style('font-family', 'Outfit');

    // Remove axis domains (lines) for clearer look
    svg.selectAll(".domain").remove();
    svg.selectAll(".tick line").attr("stroke", "var(--surface-border-dark)");

    // Draw Area with initial Y offset for animation
    const areaPath = svg.append("path")
      .datum(data)
      .attr("fill", "url(#area-gradient)")
      .attr("d", area.y0(height).y1(height));

    // Draw Line
    const path = svg.append('path')
      .datum(data)
      .attr('fill', 'none')
      .attr('stroke', 'url(#line-gradient)')
      .attr('stroke-width', 3)
      .attr('d', line);

    // Line Animation
    const totalLength = path.node().getTotalLength();
    path
      .attr("stroke-dasharray", totalLength + " " + totalLength)
      .attr("stroke-dashoffset", totalLength)
      .transition()
      .duration(2000)
      .ease(d3.easeCubicOut)
      .attr("stroke-dashoffset", 0);

    // Area Animation
    areaPath.transition()
      .duration(2000)
      .ease(d3.easeCubicOut)
      .attr("d", area);

    // Add Interactive Points
    const tooltip = d3.select("body").append("div")
      .attr("class", "d3-tooltip")
      .style("opacity", 0);

    svg.selectAll('.dot')
      .data(data)
      .enter().append('circle')
      .attr('class', 'dot')
      .attr('cx', d => x(d.day))
      .attr('cy', d => y(d.value))
      .attr('r', 5)
      .attr('fill', 'var(--bg-color-dark)')
      .attr('stroke', 'var(--accent-color)')
      .attr('stroke-width', 2)
      .style("opacity", 0)
      .on("mouseover", (event, d) => {
        d3.select(event.currentTarget).transition().duration(200).attr('r', 8).attr('fill', 'var(--accent-color)');
        tooltip.transition().duration(200).style("opacity", 1);
        tooltip.html(`Value: ${Math.round(d.value)}`)
          .style("left", (event.pageX + 15) + "px")
          .style("top", (event.pageY - 28) + "px");
      })
      .on("mouseout", (event) => {
        d3.select(event.currentTarget).transition().duration(200).attr('r', 5).attr('fill', 'var(--bg-color-dark)');
        tooltip.transition().duration(500).style("opacity", 0);
      })
      .transition()
      .delay((d, i) => i * (2000 / data.length))
      .duration(500)
      .style("opacity", 1);

    // Reattach tooltip to body check on unmount
    return () => {
      d3.selectAll('.d3-tooltip').remove();
    };

  }, []);

  return <div ref={chartRef} style={{ width: '100%', height: '100%' }} />;
};

export default D3ActivityChart;
