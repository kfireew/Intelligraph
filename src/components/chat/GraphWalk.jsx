import { useEffect, useRef } from "react";

/**
 * The chat's background while an answer is being worked out.
 *
 * Until the backend has located the question in the index, a field of unnamed dots is swept by
 * a search ring. Then the backend sends the "trace" - the symbols the answer is built from, the
 * files they are in, who uses them and what they use - and that graph is walked edge by edge in
 * the order it was reached. Every name drawn comes from the trace; nothing here is invented.
 *
 * The canvas lies behind the whole conversation, but the named graph is drawn only inside the
 * "stage": the empty space the progress display keeps open below itself. Earlier answers stay
 * readable; only the faint field passes behind them.
 */

const ROLE_VAR = { origin: "--fg", subject: "--accent-text", caller: "--ok", callee: "--warn", file: "--muted", considered: "--subtle" };
const EDGE_VAR = { asks: "--accent-text", uses: "--ok", calls: "--warn", in: "--muted", considered: "--subtle" };
const LEGEND = [["subject", "asked about"], ["caller", "uses it"], ["callee", "it uses"], ["file", "file"]];
const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

function seeded(seed) {
  let s = seed >>> 0;
  return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296);
}
const clamp01 = (v) => Math.max(0, Math.min(1, v));
const easeOut = (p) => 1 - Math.pow(1 - clamp01(p), 3);
const short = (label) => (label.length > 24 ? label.slice(0, 23) + "…" : label);

/** Order the edges the way a walk from the question reaches them, then place the nodes. */
function buildModel(trace, W, H) {
  const nodes = [{ id: "__q", label: "your question", role: "origin" }, ...trace.nodes.map((n) => ({ ...n }))];
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const subjects = trace.nodes.filter((n) => n.role === "subject");
  const roots = subjects.length ? subjects : trace.nodes.filter((n) => n.role === "file");
  const edges = [
    ...roots.map((n) => ({ a: "__q", b: n.id, kind: "asks" })),
    ...trace.edges.filter((e) => byId.has(e.from) && byId.has(e.to)).map((e) => ({ a: e.from, b: e.to, kind: e.kind })),
    ...trace.nodes.filter((n) => n.role === "considered").map((n) => ({ a: "__q", b: n.id, kind: "considered" })),
  ];

  // breadth-first from the question: each edge is walked from the node already reached
  const walk = [];
  const reached = new Set(["__q"]);
  const used = new Set();
  const queue = ["__q"];
  while (queue.length) {
    const at = queue.shift();
    edges.forEach((e, i) => {
      if (used.has(i) || (e.a !== at && e.b !== at)) return;
      used.add(i);
      const to = e.a === at ? e.b : e.a;
      const fresh = !reached.has(to);
      walk.push({ from: at, to, kind: e.kind, fresh });
      if (fresh) { reached.add(to); queue.push(to); }
    });
  }

  // start on rings around the question, then let the nodes push each other apart
  const rand = seeded(nodes.length * 7919 + edges.length * 104729);
  const ring = { origin: 0, subject: 1, file: 1.7, caller: 2.1, callee: 2.1, considered: 1.5 };
  const angleOf = new Map();
  roots.forEach((n, i) => angleOf.set(n.id, -Math.PI / 2 + (i * 2 * Math.PI) / Math.max(1, roots.length)));
  walk.forEach((w) => {
    if (!angleOf.has(w.to)) angleOf.set(w.to, (angleOf.get(w.from) ?? rand() * 6.28) + (rand() - 0.5) * 1.6);
  });
  nodes.forEach((n) => {
    const a = angleOf.get(n.id) ?? rand() * 6.28;
    const r = ring[n.role] ?? 2;
    n.x = Math.cos(a) * r + (rand() - 0.5) * 0.1;
    n.y = Math.sin(a) * r + (rand() - 0.5) * 0.1;
    n.phase = rand() * 6.28;
  });
  for (let it = 0; it < 240; it++) {
    const cool = 1 - it / 240;
    const fx = new Float64Array(nodes.length);
    const fy = new Float64Array(nodes.length);
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const dx = (nodes[i].x - nodes[j].x) * 0.6;      // labels are wide: push harder sideways
        const dy = nodes[i].y - nodes[j].y;
        const d2 = dx * dx + dy * dy + 0.01;
        const f = 0.5 / d2;
        const d = Math.sqrt(d2);
        fx[i] += (f * dx) / d; fy[i] += (f * dy) / d;
        fx[j] -= (f * dx) / d; fy[j] -= (f * dy) / d;
      }
      fx[i] -= nodes[i].x * 0.02;
      fy[i] -= nodes[i].y * 0.02;
    }
    walk.forEach((w) => {
      const i = nodes.indexOf(byId.get(w.from));
      const j = nodes.indexOf(byId.get(w.to));
      const dx = nodes[j].x - nodes[i].x;
      const dy = nodes[j].y - nodes[i].y;
      const d = Math.sqrt(dx * dx + dy * dy) + 0.001;
      const f = (d - 1) * 0.12;
      fx[i] += (f * dx) / d; fy[i] += (f * dy) / d;
      fx[j] -= (f * dx) / d; fy[j] -= (f * dy) / d;
    });
    nodes.forEach((n, i) => {
      n.x += Math.max(-0.25, Math.min(0.25, fx[i])) * cool;
      n.y += Math.max(-0.25, Math.min(0.25, fy[i])) * cool;
    });
  }

  // fit the canvas, leaving room for labels and the legend
  const padX = W < 560 ? 56 : 96;
  const [top, bottom] = [36, 64];
  const xs = nodes.map((n) => n.x);
  const ys = nodes.map((n) => n.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  nodes.forEach((n) => {
    n.px = x1 - x0 < 1e-6 ? W / 2 : padX + ((n.x - x0) / (x1 - x0)) * (W - 2 * padX);
    n.py = y1 - y0 < 1e-6 ? H / 2 : top + ((n.y - y0) / (y1 - y0)) * (H - top - bottom);
  });

  // when each node appears: at the end of the edge that reaches it
  const step = Math.max(110, Math.min(320, 4500 / Math.max(1, walk.length)));
  const appear = new Map([["__q", 0]]);
  walk.forEach((w, i) => { if (w.fresh) appear.set(w.to, (i + 1) * step); });
  nodes.forEach((n) => { if (!appear.has(n.id)) appear.set(n.id, walk.length * step); });
  return { nodes, byId, walk, step, appear, total: walk.length * step };
}

function readColors() {
  const css = getComputedStyle(document.documentElement);
  const get = (name) => css.getPropertyValue(name).trim() || "#888";
  const out = { bg: get("--bg") };
  [...Object.values(ROLE_VAR), ...Object.values(EDGE_VAR)].forEach((v) => { out[v] = get(v); });
  return out;
}

function drawField(ctx, st, t, W, H, colors, still, stage) {
  const origin = st.model ? st.model.byId.get("__q") : null;
  const cx = origin ? stage.x + origin.px : stage.x + stage.w / 2;
  const cy = origin ? stage.y + origin.py : stage.y + stage.h / 2;
  const sinceTrace = st.model ? performance.now() - st.traceAt : 0;
  const dim = st.model ? 1 - 0.55 * easeOut(sinceTrace / 900) : 1;
  const reach = Math.hypot(Math.max(cx, W - cx), Math.max(cy, H - cy));
  const ringR = still ? -1e6 : ((t % 2600) / 2600) * reach;

  const pts = st.dots.map((d) => ({
    x: d.x * W + (still ? 0 : 16 * Math.sin(t / 4200 + d.p)),
    y: d.y * H + (still ? 0 : 12 * Math.cos(t / 3500 + d.p * 1.7)),
  }));
  const glow = pts.map((p) => Math.exp(-Math.pow((Math.hypot(p.x - cx, p.y - cy) - ringR) / 46, 2)));

  ctx.lineWidth = 1;
  ctx.strokeStyle = colors["--muted"];
  for (let i = 0; i < pts.length; i++) {
    for (let j = i + 1; j < pts.length; j++) {
      const d = Math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y);
      if (d > 130) continue;
      ctx.globalAlpha = (0.13 + 0.3 * Math.min(glow[i], glow[j])) * (1 - d / 130) * dim;
      ctx.beginPath(); ctx.moveTo(pts[i].x, pts[i].y); ctx.lineTo(pts[j].x, pts[j].y); ctx.stroke();
    }
  }
  pts.forEach((p, i) => {
    ctx.globalAlpha = (0.3 + 0.6 * glow[i]) * dim;
    ctx.fillStyle = glow[i] > 0.35 ? colors["--accent-text"] : colors["--muted"];
    ctx.beginPath(); ctx.arc(p.x, p.y, 1.6 + 1.6 * glow[i], 0, 6.2832); ctx.fill();
  });
  if (!still && !st.model) {
    ctx.globalAlpha = 0.22 * (1 - ringR / reach);
    ctx.strokeStyle = colors["--accent-text"];
    ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(cx, cy, Math.max(0, ringR), 0, 6.2832); ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

function drawGraph(ctx, model, tt, now, W, H, colors, still) {
  const pos = (n) => (still ? [n.px, n.py] : [n.px + 2.5 * Math.sin(now / 1700 + n.phase), n.py + 2.5 * Math.cos(now / 2100 + n.phase)]);
  const { walk, step, appear, byId, total } = model;

  walk.forEach((w, i) => {
    const p = easeOut((tt - i * step) / step);
    if (p <= 0) return;
    const [ax, ay] = pos(byId.get(w.from));
    const [bx, by] = pos(byId.get(w.to));
    const [x, y] = [ax + (bx - ax) * p, ay + (by - ay) * p];
    ctx.strokeStyle = colors[EDGE_VAR[w.kind]] || colors["--muted"];
    ctx.globalAlpha = w.kind === "considered" ? 0.22 : 0.38;
    ctx.lineWidth = w.kind === "asks" ? 1.6 : 1.1;
    ctx.setLineDash(w.kind === "considered" ? [3, 4] : []);
    ctx.beginPath(); ctx.moveTo(ax, ay); ctx.lineTo(x, y); ctx.stroke();
    ctx.setLineDash([]);
    if (p < 1) {                         // the walker at the tip of the edge being followed
      ctx.globalAlpha = 0.95;
      ctx.fillStyle = ctx.strokeStyle;
      ctx.shadowColor = ctx.strokeStyle; ctx.shadowBlur = 12;
      ctx.beginPath(); ctx.arc(x, y, 3, 0, 6.2832); ctx.fill();
      ctx.shadowBlur = 0;
    }
  });

  if (!still && tt > total && walk.length) {            // afterwards: signals keep running along the edges
    const idle = tt - total;
    for (let k = 0; k < 3; k++) {
      const slot = Math.floor((idle + k * 330) / 990);
      const p = ((idle + k * 330) % 990) / 990;
      const w = walk[(slot * 7 + k * 13) % walk.length];
      const [ax, ay] = pos(byId.get(w.from));
      const [bx, by] = pos(byId.get(w.to));
      ctx.globalAlpha = 0.9 * Math.sin(p * Math.PI);
      ctx.fillStyle = colors[EDGE_VAR[w.kind]] || colors["--muted"];
      ctx.shadowColor = ctx.fillStyle; ctx.shadowBlur = 10;
      ctx.beginPath(); ctx.arc(ax + (bx - ax) * p, ay + (by - ay) * p, 2.4, 0, 6.2832); ctx.fill();
      ctx.shadowBlur = 0;
    }
  }

  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  model.nodes.forEach((n) => {
    const since = tt - appear.get(n.id);
    if (since < 0) return;
    const grow = easeOut(since / 260);
    const [x, y] = pos(n);
    const color = colors[ROLE_VAR[n.role]] || colors["--muted"];
    const main = n.role === "subject" || n.role === "origin";
    const r = (n.role === "subject" ? 6 : n.role === "origin" ? 5 : 3.6) * grow;

    if (!still && since < 600) {                                   // arrival flash
      ctx.globalAlpha = 0.5 * (1 - since / 600);
      ctx.strokeStyle = color; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(x, y, r + 16 * (since / 600), 0, 6.2832); ctx.stroke();
    }
    if (n.role === "subject") {                                    // what the question is about stays lit
      ctx.globalAlpha = 0.16 + (still ? 0 : 0.08 * Math.sin(now / 600 + n.phase));
      ctx.fillStyle = color;
      ctx.beginPath(); ctx.arc(x, y, r + 7, 0, 6.2832); ctx.fill();
    }
    ctx.globalAlpha = main ? 0.95 : 0.8;
    ctx.fillStyle = color; ctx.strokeStyle = color; ctx.lineWidth = 1.4;
    ctx.beginPath();
    if (n.role === "file") ctx.rect(x - r, y - r, 2 * r, 2 * r); else ctx.arc(x, y, r, 0, 6.2832);
    if (n.role === "considered" || n.role === "origin") ctx.stroke(); else ctx.fill();

    ctx.globalAlpha = (main ? 0.95 : 0.7) * clamp01(since / 300);
    ctx.font = `${main ? 600 : 400} ${main ? 12 : 11}px ${MONO}`;
    ctx.lineWidth = 4; ctx.strokeStyle = colors.bg; ctx.lineJoin = "round";
    ctx.strokeText(short(n.label), x, y + r + 5);                   // a halo, so the name reads over the lines
    ctx.fillStyle = main ? colors["--fg"] : color;
    ctx.fillText(short(n.label), x, y + r + 5);
  });

  // legend
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.font = `11px ${MONO}`;
  let lx = 16;
  const show = clamp01(tt / 600);
  LEGEND.forEach(([role, text]) => {
    if (!model.nodes.some((n) => n.role === role)) return;
    ctx.globalAlpha = 0.85 * show;
    ctx.fillStyle = colors[ROLE_VAR[role]];
    ctx.beginPath();
    if (role === "file") ctx.rect(lx - 3.5, H - 21.5, 7, 7); else ctx.arc(lx, H - 18, 3.5, 0, 6.2832);
    ctx.fill();
    ctx.globalAlpha = 0.7 * show;
    ctx.fillStyle = colors["--muted"];
    ctx.fillText(text, lx + 9, H - 17.5);
    lx += 9 + ctx.measureText(text).width + 18;
  });
  ctx.globalAlpha = 1;
}

/** Where the named graph goes, in canvas coordinates: the stage element if there is one, else everything. */
function stageBox(canvas, el, W, H) {
  if (!el) return { x: 0, y: 0, w: W, h: H };
  const c = canvas.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  const y = Math.max(0, r.top - c.top);
  const h = Math.min(H, r.bottom - c.top) - y;
  return h > 160 ? { x: 0, y, w: W, h } : { x: 0, y: 0, w: W, h: H };
}

export function GraphWalk({ active, trace, stageRef }) {
  const canvasRef = useRef(null);
  const st = useRef({ start: 0, traceAt: 0, trace: null, model: null, dots: [], w: 0, h: 0 });

  useEffect(() => {
    const s = st.current;
    s.trace = trace && trace.nodes?.length ? trace : null;
    s.traceAt = performance.now();
    s.model = null;                      // laid out on the next frame, when the size is known
  }, [trace]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !active) return undefined;
    const s = st.current;
    const ctx = canvas.getContext("2d");
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    let colors = readColors();
    const themeWatch = new MutationObserver(() => { colors = readColors(); });
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

    s.start = performance.now();
    const rand = seeded(20240611);
    s.dots = Array.from({ length: 54 }, () => ({ x: rand(), y: rand(), p: rand() * 6.28 }));

    const fit = () => {
      const box = canvas.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      s.w = box.width; s.h = box.height;
      canvas.width = Math.max(1, Math.round(box.width * dpr));
      canvas.height = Math.max(1, Math.round(box.height * dpr));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      s.model = null;
    };
    fit();
    const sizeWatch = new ResizeObserver(fit);
    sizeWatch.observe(canvas);

    let raf = 0;
    const frame = (stamp) => {
      // the animation clock can hand out a time slightly before the one read at the start
      const now = Math.max(stamp, s.start, s.traceAt);
      if (s.w > 40 && s.h > 40) {
        const stage = stageBox(canvas, stageRef?.current, s.w, s.h);
        if (s.model && (Math.abs(s.model.w - stage.w) > 2 || Math.abs(s.model.h - stage.h) > 2)) s.model = null;
        if (s.trace && !s.model) {
          s.model = buildModel(s.trace, stage.w, stage.h);
          s.model.w = stage.w; s.model.h = stage.h;
          canvas.dataset.nodes = String(s.trace.nodes.length);
        } else if (!s.trace) {
          canvas.dataset.nodes = "0";
        }
        ctx.clearRect(0, 0, s.w, s.h);
        drawField(ctx, s, now - s.start, s.w, s.h, colors, still, stage);
        if (s.model) {
          ctx.save();
          ctx.translate(stage.x, stage.y);
          drawGraph(ctx, s.model, still ? 1e9 : now - s.traceAt, now, stage.w, stage.h, colors, still);
          ctx.restore();
        }
      }
      // with reduced motion: no movement, just redraw now and then to pick up a new trace or size
      raf = still ? window.setTimeout(() => frame(performance.now()), 400) : requestAnimationFrame(frame);
    };
    frame(performance.now());
    return () => {
      if (still) window.clearTimeout(raf); else cancelAnimationFrame(raf);
      sizeWatch.disconnect();
      themeWatch.disconnect();
    };
  }, [active, stageRef]);

  return (
    <canvas ref={canvasRef} aria-hidden="true" data-testid="graph-walk" data-active={active ? "true" : "false"}
      className={`absolute inset-0 w-full h-full pointer-events-none transition-opacity duration-700 ${active ? "opacity-100" : "opacity-0"}`} />
  );
}
