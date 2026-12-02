'use strict';

/**
 * Graph view (FR-12).
 *
 * A force-directed layout on <canvas>, no dependencies. Repulsion is
 * approximated with a uniform grid (only nodes in neighbouring cells push on
 * each other), so a 2,000-note vault costs O(n) per tick rather than O(n^2)
 * and still settles in about a second.
 *
 * Local mode shows the open note plus everything within two links; global
 * mode shows the whole vault.
 */

const Graph = (() => {
  const CELL = 90;
  const SPRING = 60;

  function css(name, fallback) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function neighbourhood(data, focusId, depth) {
    const adj = new Map();
    for (const n of data.nodes) adj.set(n.id, new Set());
    for (const e of data.edges) {
      if (adj.has(e.source) && adj.has(e.target)) {
        adj.get(e.source).add(e.target);
        adj.get(e.target).add(e.source);
      }
    }
    if (focusId == null || !adj.has(focusId)) return data;
    const keep = new Set([focusId]);
    let frontier = [focusId];
    for (let d = 0; d < depth; d++) {
      const next = [];
      for (const id of frontier) {
        for (const nb of adj.get(id)) {
          if (!keep.has(nb)) { keep.add(nb); next.push(nb); }
        }
      }
      frontier = next;
    }
    return {
      nodes: data.nodes.filter((n) => keep.has(n.id)),
      edges: data.edges.filter((e) => keep.has(e.source) && keep.has(e.target)),
    };
  }

  function simulate(nodes, links, tick) {
    let alpha = 1;
    const step = () => {
      const grid = new Map();
      for (const n of nodes) {
        const key = `${Math.floor(n.x / CELL)},${Math.floor(n.y / CELL)}`;
        if (!grid.has(key)) grid.set(key, []);
        grid.get(key).push(n);
      }
      for (const n of nodes) {
        const cx = Math.floor(n.x / CELL);
        const cy = Math.floor(n.y / CELL);
        for (let dx = -1; dx <= 1; dx++) {
          for (let dy = -1; dy <= 1; dy++) {
            const cell = grid.get(`${cx + dx},${cy + dy}`);
            if (!cell) continue;
            for (const m of cell) {
              if (m === n) continue;
              let ddx = n.x - m.x;
              let ddy = n.y - m.y;
              let d2 = ddx * ddx + ddy * ddy;
              if (d2 < 0.01) { ddx = Math.random() - 0.5; ddy = Math.random() - 0.5; d2 = 0.25; }
              if (d2 > CELL * CELL) continue;
              const f = (900 / d2) * alpha;
              n.vx += ddx * f * 0.05;
              n.vy += ddy * f * 0.05;
            }
          }
        }
      }
      for (const l of links) {
        const dx = l.t.x - l.s.x;
        const dy = l.t.y - l.s.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = ((d - SPRING) / d) * 0.04 * alpha;
        l.s.vx += dx * f; l.s.vy += dy * f;
        l.t.vx -= dx * f; l.t.vy -= dy * f;
      }
      for (const n of nodes) {
        if (n.fixed) { n.vx = 0; n.vy = 0; continue; }
        n.vx -= n.x * 0.004 * alpha;
        n.vy -= n.y * 0.004 * alpha;
        n.vx *= 0.82; n.vy *= 0.82;
        n.x += Math.max(-30, Math.min(30, n.vx));
        n.y += Math.max(-30, Math.min(30, n.vy));
      }
      alpha *= 0.985;
      tick(alpha);
      return alpha > 0.02;
    };
    return {
      step,
      reheat: () => { alpha = Math.max(alpha, 0.4); },
    };
  }

  function open({ data, focusId = null, onOpen = () => {} }) {
    const dlg = document.createElement('dialog');
    dlg.className = 'modal modal-graph';
    dlg.innerHTML = `
      <div class="graph-head">
        <h3>Graph</h3>
        <div class="seg" role="group" aria-label="Scope">
          <button type="button" data-mode="local">Local</button>
          <button type="button" data-mode="global">Whole vault</button>
        </div>
        <input type="search" class="graph-filter" placeholder="Highlight…" spellcheck="false">
        <span class="graph-count"></span>
        <button type="button" class="ghost graph-close">Close</button>
      </div>
      <canvas class="graph-canvas"></canvas>
      <p class="hint graph-hint">Drag to pan, scroll to zoom, drag a node to pin it, click to open.</p>`;
    document.body.appendChild(dlg);
    const canvas = dlg.querySelector('canvas');
    const ctx = canvas.getContext('2d');
    const countEl = dlg.querySelector('.graph-count');
    const filterEl = dlg.querySelector('.graph-filter');

    let mode = focusId != null ? 'local' : 'global';
    let nodes = [];
    let links = [];
    let sim = null;
    let raf = 0;
    let view = { x: 0, y: 0, k: 1 };
    let hover = null;
    let drag = null;
    let filter = '';

    const colors = {
      bg: css('--bg', '#14161a'),
      edge: css('--line', '#2a2f38'),
      node: css('--text-dim', '#8d95a3'),
      focus: css('--accent', '#7cc5ff'),
      text: css('--text', '#dfe3ea'),
      faint: css('--text-faint', '#646c7a'),
    };

    function build() {
      const subset = mode === 'local' ? neighbourhood(data, focusId, 2) : data;
      const byId = new Map();
      const r0 = Math.sqrt(subset.nodes.length) * 18 + 40;
      nodes = subset.nodes.map((n, i) => {
        const a = (i / Math.max(1, subset.nodes.length)) * Math.PI * 2;
        const node = {
          ...n, x: Math.cos(a) * r0 * Math.random(), y: Math.sin(a) * r0 * Math.random(),
          vx: 0, vy: 0, deg: 0, fixed: false,
        };
        byId.set(n.id, node);
        return node;
      });
      links = [];
      for (const e of subset.edges) {
        const s = byId.get(e.source);
        const t = byId.get(e.target);
        if (s && t) { links.push({ s, t }); s.deg++; t.deg++; }
      }
      const f = byId.get(focusId);
      if (f) { f.x = 0; f.y = 0; }
      countEl.textContent = `${nodes.length} notes · ${links.length} links`;
      view = { x: 0, y: 0, k: nodes.length > 400 ? 0.45 : 1 };
      sim = simulate(nodes, links, () => {});
      dlg.querySelectorAll('.seg button').forEach((b) => {
        b.classList.toggle('active', b.dataset.mode === mode);
        b.disabled = b.dataset.mode === 'local' && focusId == null;
      });
      loop();
    }

    function resize() {
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, rect.width * dpr);
      canvas.height = Math.max(1, rect.height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      draw();
    }

    const radius = (n) => 3 + Math.min(9, Math.sqrt(n.deg) * 1.6);
    const toScreen = (n) => {
      const r = canvas.getBoundingClientRect();
      return [r.width / 2 + (n.x + view.x) * view.k, r.height / 2 + (n.y + view.y) * view.k];
    };
    const toWorld = (sx, sy) => {
      const r = canvas.getBoundingClientRect();
      return [(sx - r.width / 2) / view.k - view.x, (sy - r.height / 2) / view.k - view.y];
    };

    function draw() {
      const r = canvas.getBoundingClientRect();
      ctx.fillStyle = colors.bg;
      ctx.fillRect(0, 0, r.width, r.height);
      const hi = filter ? filter.toLowerCase() : '';
      const near = new Set();
      if (hover) {
        near.add(hover);
        for (const l of links) {
          if (l.s === hover) near.add(l.t);
          if (l.t === hover) near.add(l.s);
        }
      }
      ctx.lineWidth = 1;
      for (const l of links) {
        const [x1, y1] = toScreen(l.s);
        const [x2, y2] = toScreen(l.t);
        const lit = hover && (l.s === hover || l.t === hover);
        ctx.strokeStyle = lit ? colors.focus : colors.edge;
        ctx.globalAlpha = hover && !lit ? 0.35 : 1;
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      }
      ctx.globalAlpha = 1;
      ctx.font = '11px Inter, system-ui, sans-serif';
      for (const n of nodes) {
        const [x, y] = toScreen(n);
        const matched = hi && n.title.toLowerCase().includes(hi);
        const dim = (hover && !near.has(n)) || (hi && !matched);
        ctx.globalAlpha = dim ? 0.3 : 1;
        ctx.fillStyle = n.id === focusId || matched ? colors.focus : colors.node;
        ctx.beginPath(); ctx.arc(x, y, radius(n) * Math.max(0.6, view.k), 0, Math.PI * 2);
        ctx.fill();
        const showLabel = near.has(n) || matched || n.id === focusId
          || nodes.length <= 60 || view.k > 1.3 || (view.k > 0.8 && n.deg >= 4);
        if (showLabel && !dim) {
          ctx.fillStyle = n === hover ? colors.text : colors.faint;
          ctx.fillText(n.title, x + radius(n) + 4, y + 4);
        }
      }
      ctx.globalAlpha = 1;
    }

    function loop() {
      cancelAnimationFrame(raf);
      const frame = () => {
        let more = false;
        for (let i = 0; i < 2; i++) more = sim.step();
        draw();
        if (more || drag) raf = requestAnimationFrame(frame);
      };
      raf = requestAnimationFrame(frame);
    }

    function pick(sx, sy) {
      let best = null;
      let bestD = 14 * 14;
      for (const n of nodes) {
        const [x, y] = toScreen(n);
        const d = (x - sx) ** 2 + (y - sy) ** 2;
        if (d < bestD) { bestD = d; best = n; }
      }
      return best;
    }

    const local = (e) => {
      const r = canvas.getBoundingClientRect();
      return [e.clientX - r.left, e.clientY - r.top];
    };

    canvas.addEventListener('mousedown', (e) => {
      const [sx, sy] = local(e);
      const n = pick(sx, sy);
      drag = n
        ? { node: n, moved: false }
        : { pan: true, sx, sy, vx: view.x, vy: view.y, moved: false };
      if (n) { n.fixed = true; sim.reheat(); loop(); }
    });
    canvas.addEventListener('mousemove', (e) => {
      const [sx, sy] = local(e);
      if (drag && drag.node) {
        const [wx, wy] = toWorld(sx, sy);
        drag.node.x = wx; drag.node.y = wy; drag.moved = true;
      } else if (drag && drag.pan) {
        view.x = drag.vx + (sx - drag.sx) / view.k;
        view.y = drag.vy + (sy - drag.sy) / view.k;
        drag.moved = true;
        draw();
      } else {
        const h = pick(sx, sy);
        if (h !== hover) { hover = h; canvas.style.cursor = h ? 'pointer' : 'grab'; draw(); }
      }
    });
    window.addEventListener('mouseup', function up() {
      if (!dlg.isConnected) { window.removeEventListener('mouseup', up); return; }
      if (drag && drag.node && !drag.moved) {
        drag.node.fixed = false;
        const target = drag.node;
        drag = null;
        dlg.close();
        onOpen(target.path);
        return;
      }
      drag = null;
    });
    canvas.addEventListener('wheel', (e) => {
      e.preventDefault();
      const [sx, sy] = local(e);
      const [wx, wy] = toWorld(sx, sy);
      view.k = Math.max(0.1, Math.min(4, view.k * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
      const [nx, ny] = toWorld(sx, sy);
      view.x += nx - wx; view.y += ny - wy;
      draw();
    }, { passive: false });

    dlg.querySelectorAll('.seg button').forEach((b) => {
      b.onclick = () => { mode = b.dataset.mode; build(); };
    });
    filterEl.oninput = () => { filter = filterEl.value.trim(); draw(); };
    dlg.querySelector('.graph-close').onclick = () => dlg.close();
    const ro = new ResizeObserver(resize);
    dlg.addEventListener('close', () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      setTimeout(() => dlg.remove(), 0);
    });

    dlg.showModal();
    ro.observe(canvas);
    resize();
    build();
    return dlg;
  }

  return { open, _neighbourhood: neighbourhood };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = Graph;
