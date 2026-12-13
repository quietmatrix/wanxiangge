/* 关系网 3D 视图：每群一个球 + 跨群球，聚在一起，可拖动旋转/滚轮缩放。
 *
 * 这个文件在 app.js 之后加载，覆盖下面几个函数：
 *   startRelationsAnimation / stopRelationsAnimation / resizeRelationsCanvas / updateRelMeta
 * 数据结构由后端 relations_state 提供：
 *   { cross: graph, groups: [{group_id, group_name, nodes, edges}, ...] }
 */

let r3Frame = 0;
let r3Scene = [];
let r3Clock = 0;
let r3Last = 0;
let r3Size = { w: 0, h: 0, dpr: 1 };
let r3View = { yaw: -0.55, pitch: 0.26, zoom: 1 };
let r3Focus = '';
let r3Drag = null;
let r3Mouse = { x: 0, y: 0, inside: false };
let r3Hover = null;
let r3Pan = { x: 0, y: 0 };
let r3PanTarget = { x: 0, y: 0 };
let r3PointerDown = null;

function r3Graphs() {
  const out = [];
  const cross = relData && (relData.cross || {
    center: relData.center, nodes: relData.nodes,
    edges: relData.edges, message_count: relData.message_count,
  });
  if (cross && cross.nodes && cross.nodes.length) {
    out.push({ key: 'cross', title: '跨群关系', kind: 'cross',
               graph: cross, color: '#ffd37a' });
  }
  ((relData && relData.groups) || []).forEach(g => {
    if (g && g.nodes && g.nodes.length) {
      out.push({
        key: 'group:' + (g.group_id || g.group_name || out.length),
        title: g.group_name || g.group_id || '群关系',
        kind: 'group', graph: g, color: '#ff9f43',
      });
    }
  });
  if (!out.length && relData && relData.nodes && relData.nodes.length) {
    out.push({ key: 'cross', title: '跨群关系', kind: 'cross',
               graph: relData, color: '#ffd37a' });
  }
  return out;
}

function r3Build() {
  r3CodeLinesCache = null;
  const list = r3Graphs();
  const crossExists = list.some(x => x.kind === 'cross');
  const groupCount = list.filter(x => x.kind === 'group').length;
  let gi = 0;
  r3Scene = list.map(g => {
    let cx = 0, cy = 0, cz = 0, radius = 1.45;
    if (g.kind === 'cross') {
      radius = crossExists ? 1.02 : 1.45;
    } else {
      const i = gi++;
      radius = crossExists ? 0.5 : 0.82;
      if (groupCount === 1) {
        cx = crossExists ? 1.45 : 0;
        cy = crossExists ? 0.62 : 0;
        cz = crossExists ? -0.32 : 0;
      } else {
        const a = -Math.PI / 2 + (Math.PI * 2 * i) / groupCount;
        cx = Math.cos(a) * 1.5;
        cy = Math.sin(a) * 0.92;
        cz = i % 2 ? 0.55 : -0.55;
      }
    }
    const raw = g.graph.nodes || [];
    const nodes = raw.map((node, i) => {
      let x = 0, y = 0, z = 0;
      if (!node.center && raw.length > 1) {
        const idx = i - 1;
        const total = raw.length - 1;
        const y0 = 1 - 2 * (idx + .5) / total;
        const r = Math.sqrt(Math.max(0, 1 - y0 * y0));
        const theta = idx * Math.PI * (3 - Math.sqrt(5));
        x = Math.cos(theta) * r * radius * .92;
        y = y0 * radius * .92;
        z = Math.sin(theta) * r * radius * .92;
      }
      return { ...node, lx: x, ly: y, lz: z, ox: 0, oy: 0 };
    });
    return { ...g, cx, cy, cz, radius, nodes };
  });
}

function resizeRelationsCanvas() {
  const canvas = $('relCanvas');
  if (!canvas) return;
  const stage = canvas.parentElement.getBoundingClientRect();
  const w = Math.max(320, stage.width), h = Math.max(320, stage.height);
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  canvas.style.width = w + 'px';
  canvas.style.height = h + 'px';
  r3Size = { w, h, dpr };
}

function r3Rot(x, y, z) {
  const cy = Math.cos(r3View.yaw), sy = Math.sin(r3View.yaw);
  const cp = Math.cos(r3View.pitch), sp = Math.sin(r3View.pitch);
  const x1 = x * cy + z * sy;
  const z1 = -x * sy + z * cy;
  const y1 = y * cp - z1 * sp;
  const z2 = y * sp + z1 * cp;
  return { x: x1, y: y1, z: z2 };
}

function r3ProjRaw(x, y, z) {
  const p = r3Rot(x, y, z);
  const dist = 5.2;
  const persp = dist / (dist + p.z);
  const scale = Math.min(r3Size.w, r3Size.h) * .21 * r3View.zoom * persp;
  return {
    x: r3Size.w / 2 + p.x * scale,
    y: r3Size.h / 2 + p.y * scale,
    z: p.z, s: scale, persp,
  };
}

function r3Proj(x, y, z) {
  const p = r3ProjRaw(x, y, z);
  p.x += r3Pan.x;
  p.y += r3Pan.y;
  return p;
}

function startRelationsAnimation() {
  stopRelationsAnimation();
  r3Build();
  resizeRelationsCanvas();
  r3Last = 0;
  r3Frame = requestAnimationFrame(r3Tick);
}

function stopRelationsAnimation() {
  if (r3Frame) cancelAnimationFrame(r3Frame);
  r3Frame = 0;
}

function r3Tick(ts) {
  if (!relData || currentView !== 'relations') return;
  if (!r3Last) r3Last = ts;
  const dt = Math.min(.05, (ts - r3Last) / 1000);
  r3Last = ts;
  r3Clock += dt;
  // 聚焦/点击某个群时，用缓动把它的球心平移到屏幕中心。
  // 每帧从当前投影反推目标，拖动旋转时也会始终跟住中心。
  if (r3Focus) {
    const g = r3Scene.find(x => x.key === r3Focus);
    if (g) {
      const raw = r3ProjRaw(g.cx, g.cy, g.cz);
      r3PanTarget = { x: r3Size.w / 2 - raw.x, y: r3Size.h / 2 - raw.y };
    } else {
      r3PanTarget = { x: 0, y: 0 };
    }
  } else {
    r3PanTarget = { x: 0, y: 0 };
  }
  const step = Math.min(1, dt * 8);
  const k = 1 - Math.pow(1 - step, 3);
  r3Pan.x += (r3PanTarget.x - r3Pan.x) * k;
  r3Pan.y += (r3PanTarget.y - r3Pan.y) * k;
  r3Draw();
  r3Frame = requestAnimationFrame(r3Tick);
}

let r3CodeLinesCache = null;

function r3RealCodeLines() {
  if (r3CodeLinesCache) return r3CodeLinesCache;
  const out = ['// relation stream (live data)'];
  if (!relData) return (r3CodeLinesCache = out);
  const groups = relData.groups || [];
  const cross = relData.cross || {
    nodes: relData.nodes || [], edges: relData.edges || [],
    message_count: relData.message_count || 0,
  };
  out.push(`const groups = ${groups.length};`);
  groups.forEach(g => {
    out.push(`g['${g.group_id || ''}'] = { nodes: ${(g.nodes || []).length}, edges: ${(g.edges || []).length} };`);
  });
  out.push(`cross = { nodes: ${(cross.nodes || []).length}, edges: ${(cross.edges || []).length}, msgs: ${cross.message_count || 0} };`);
  (cross.edges || []).slice(0, 14).forEach(e => {
    const label = String(e.label || '').replace(/['\n]/g, '').slice(0, 22);
    out.push(`link('${e.a}', '${e.b}', '${label}');`);
  });
  const admin = (cross.nodes || []).find(n => n.admin);
  if (admin) out.push(`admin = '${admin.id}'; // ${admin.name || ''}`);
  return (r3CodeLinesCache = out);
}

function r3DrawDataStream(ctx, w, h, t) {
  const lines = r3RealCodeLines();
  if (!lines.length) return;
  const pw = Math.min(390, Math.max(300, w * .29));
  const ph = Math.min(184, Math.max(130, h * .22));
  const x = w - pw - 18;
  const y = h - ph - 18;
  ctx.save();
  ctx.beginPath();
  ctx.rect(x, y, pw, ph);
  ctx.clip();

  ctx.fillStyle = 'rgba(10, 7, 3, .78)';
  ctx.fillRect(x, y, pw, ph);
  ctx.strokeStyle = 'rgba(255, 185, 85, .34)';
  ctx.lineWidth = 1;
  ctx.strokeRect(x + .5, y + .5, pw - 1, ph - 1);
  // 角标
  ctx.strokeStyle = 'rgba(255, 210, 130, .55)';
  ctx.beginPath();
  ctx.moveTo(x, y + 12); ctx.lineTo(x, y); ctx.lineTo(x + 12, y);
  ctx.moveTo(x + pw - 12, y + ph); ctx.lineTo(x + pw, y + ph); ctx.lineTo(x + pw, y + ph - 12);
  ctx.stroke();

  const blink = .45 + .55 * (.5 + .5 * Math.sin(t * 3));
  ctx.fillStyle = `rgba(255, 205, 120, ${blink})`;
  ctx.beginPath();
  ctx.arc(x + 10, y + 11, 2.2, 0, Math.PI * 2);
  ctx.fill();
  ctx.font = '10px Consolas, "Microsoft YaHei UI", monospace';
  ctx.textAlign = 'left'; ctx.textBaseline = 'top';
  ctx.fillStyle = 'rgba(255, 215, 150, .8)';
  ctx.fillText('RELATION.CODE // LIVE', x + 18, y + 5);
  ctx.strokeStyle = 'rgba(255, 190, 100, .18)';
  ctx.beginPath(); ctx.moveTo(x + 8, y + 20.5); ctx.lineTo(x + pw - 8, y + 20.5); ctx.stroke();

  const rowH = 13;
  const rows = Math.max(4, Math.floor((ph - 28) / rowH));
  const prog = t * .55;
  const idx = Math.floor(prog);
  const frac = prog - idx;
  ctx.font = '9px Consolas, "Microsoft YaHei UI", monospace';
  for (let r = 0; r <= rows; r++) {
    const line = lines[(idx + r) % lines.length];
    const yy = y + 27 + r * rowH - frac * rowH;
    if (yy < y + 22 || yy > y + ph - 3) continue;
    const topFade = Math.max(0, Math.min(1, (yy - y - 22) / 18));
    ctx.fillStyle = `rgba(245, 200, 130, ${.20 + .45 * topFade})`;
    ctx.fillText(line.slice(0, 46), x + 10, yy);
  }
  // 扫描线
  const scan = y + 24 + ((t * 26) % (ph - 28));
  const grad = ctx.createLinearGradient(0, scan - 8, 0, scan + 8);
  grad.addColorStop(0, 'rgba(255, 180, 80, 0)');
  grad.addColorStop(.5, 'rgba(255, 190, 100, .07)');
  grad.addColorStop(1, 'rgba(255, 180, 80, 0)');
  ctx.fillStyle = grad;
  ctx.fillRect(x + 6, scan - 8, pw - 12, 16);
  ctx.restore();
}


function r3OverviewDecor(ctx, w, h, t) {
  const cx = w / 2, cy = h / 2;
  const base = Math.min(w, h);
  ctx.save();

  // 外层轨道环 + 刻度
  for (let k = 0; k < 3; k++) {
    const rr = base * (.295 + k * .058) * (1 + .012 * Math.sin(t * .7 + k));
    const rot = t * (.035 + k * .018);
    ctx.beginPath();
    ctx.arc(cx, cy, rr, rot, rot + Math.PI * 1.55);
    ctx.strokeStyle = `rgba(255, 190, 100, ${.13 - k * .025})`;
    ctx.lineWidth = 1;
    ctx.stroke();
    // 间断刻度
    const ticks = 36;
    for (let i = 0; i < ticks; i++) {
      const a = rot + (Math.PI * 2 * i) / ticks;
      const r1 = rr - (i % 3 === 0 ? 6 : 3);
      const r2 = rr + (i % 6 === 0 ? 7 : 3);
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
      ctx.lineTo(cx + Math.cos(a) * r2, cy + Math.sin(a) * r2);
      ctx.strokeStyle = `rgba(255, 200, 115, ${i % 6 === 0 ? .22 : .09})`;
      ctx.stroke();
    }
  }

  // 雷达扫描扇区
  const sweep = t * .22;
  const wedge = ctx.createRadialGradient(cx, cy, 10, cx, cy, base * .36);
  wedge.addColorStop(0, 'rgba(255, 190, 100, .055)');
  wedge.addColorStop(1, 'rgba(255, 190, 100, 0)');
  ctx.beginPath();
  ctx.moveTo(cx, cy);
  ctx.arc(cx, cy, base * .36, sweep - .30, sweep);
  ctx.closePath();
  ctx.fillStyle = wedge;
  ctx.fill();

  // 中心准星
  const cr = base * .018;
  ctx.strokeStyle = 'rgba(255, 210, 140, .28)';
  ctx.beginPath();
  ctx.moveTo(cx - cr * 2.2, cy); ctx.lineTo(cx + cr * 2.2, cy);
  ctx.moveTo(cx, cy - cr * 2.2); ctx.lineTo(cx, cy + cr * 2.2);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(cx, cy, cr, 0, Math.PI * 2);
  ctx.stroke();
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(t * .4);
  ctx.strokeStyle = 'rgba(255, 200, 120, .20)';
  ctx.strokeRect(-cr * 1.3, -cr * 1.3, cr * 2.6, cr * 2.6);
  ctx.restore();

  // 沿跨群连线跑动的光点
  const cross = r3Scene.find(x => x.kind === 'cross');
  if (cross) {
    const cp = r3Proj(cross.cx, cross.cy, cross.cz);
    r3Scene.filter(x => x.kind === 'group').forEach((g, i) => {
      const gp = r3Proj(g.cx, g.cy, g.cz);
      for (let j = 0; j < 2; j++) {
        const p = (t * .28 + i * .19 + j * .5) % 1;
        const x = cp.x + (gp.x - cp.x) * p;
        const y = cp.y + (gp.y - cp.y) * p;
        const glow = ctx.createRadialGradient(x, y, 0, x, y, 7);
        glow.addColorStop(0, 'rgba(255, 230, 160, .7)');
        glow.addColorStop(1, 'rgba(255, 190, 90, 0)');
        ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2);
        ctx.fillStyle = glow; ctx.fill();
        ctx.beginPath(); ctx.arc(x, y, 1.8, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(255, 240, 190, .85)'; ctx.fill();
      }
    });
  }

  // 顶部总览标注（真实数量）
  ctx.font = '10px Consolas, "Microsoft YaHei UI", monospace';
  ctx.textAlign = 'left'; ctx.textBaseline = 'top';
  ctx.fillStyle = 'rgba(255, 205, 130, .40)';
  ctx.fillText(`MATRIX // ${r3Scene.length} GRAPHS // LIVE`, 52, 48);
  ctx.restore();
}

function r3Draw() {
  const canvas = $('relCanvas');
  if (!canvas) return;
  const { w, h, dpr } = r3Size;
  if (!w || !h) return;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const bg = ctx.createRadialGradient(w * .5, h * .46, 20, w * .5, h * .46,
    Math.max(w, h) * .75);
  bg.addColorStop(0, 'rgba(82, 48, 14, .42)');
  bg.addColorStop(.45, 'rgba(20, 12, 6, .72)');
  bg.addColorStop(1, 'rgba(4, 4, 5, .97)');
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, w, h);

  const t = r3Clock;
  for (let i = 0; i < 120; i++) {
    const a = i * 2.399963 + t * .015;
    const rr = Math.min(w, h) * (.08 + ((i * 41) % 110) / 280);
    const x = w / 2 + Math.cos(a) * rr;
    const y = h / 2 + Math.sin(a) * rr;
    const alpha = .10 + .30 * (.5 + .5 * Math.sin(t * 1.1 + i));
    ctx.beginPath();
    ctx.arc(x, y, i % 11 === 0 ? 1.6 : .7, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(255, 205, 130, ${alpha})`;
    ctx.fill();
  }

  // HUD 角标
  ctx.strokeStyle = 'rgba(255, 185, 85, .38)';
  ctx.lineWidth = 1.2;
  const m = 18, l = 28;
  [[m, m, 1, 1], [w - m, m, -1, 1], [m, h - m, 1, -1], [w - m, h - m, -1, -1]]
    .forEach(([x, y, sx, sy]) => {
      ctx.beginPath();
      ctx.moveTo(x, y + sy * l); ctx.lineTo(x, y); ctx.lineTo(x + sx * l, y);
      ctx.stroke();
    });

  if (!r3Scene.length) {
    ctx.fillStyle = 'rgba(255, 215, 160, .8)';
    ctx.font = '14px "Microsoft YaHei UI", sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText('还没有可用的本地聊天记录', w / 2, h / 2);
    return;
  }

  const crossScene = r3Scene.find(x => x.kind === 'cross');
  if (crossScene) {
    const cp = r3Proj(crossScene.cx, crossScene.cy, crossScene.cz);
    r3Scene.filter(x => x.kind === 'group').forEach(g => {
      const gp = r3Proj(g.cx, g.cy, g.cz);
      ctx.beginPath();
      ctx.moveTo(cp.x, cp.y);
      ctx.lineTo(gp.x, gp.y);
      ctx.strokeStyle = 'rgba(255, 175, 70, .10)';
      ctx.setLineDash([3, 8]);
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.setLineDash([]);
    });
  }
  if (!r3Focus) r3OverviewDecor(ctx, w, h, t);

  r3UpdateHover();
  const relCanvasEl = $('relCanvas');
  if (relCanvasEl && !r3Drag) {
    relCanvasEl.style.cursor = r3Hover ? 'pointer' : 'grab';
  }
  const ordered = [...r3Scene].sort((a, b) => {
    if (r3Focus) {
      if (a.key === r3Focus) return 1;
      if (b.key === r3Focus) return -1;
    }
    return r3Rot(a.cx, a.cy, a.cz).z - r3Rot(b.cx, b.cy, b.cz).z;
  });
  ordered.forEach(g => {
    const dim = r3Focus && g.key !== r3Focus;
    ctx.save();
    ctx.globalAlpha = dim ? .16 : 1;
    r3DrawGraph(ctx, g);
    ctx.restore();
  });
  if (r3Hover) r3HoverCard(ctx);

  // 漂浮火星
  for (let i = 0; i < 28; i++) {
    const x = (i * 137 + r3Clock * (8 + i % 4)) % (w + 40) - 20;
    const y = h - ((r3Clock * (12 + i % 5) + i * 71) % (h + 80));
    const a = .12 + .22 * (.5 + .5 * Math.sin(r3Clock * 1.4 + i));
    ctx.beginPath();
    ctx.arc(x, y, i % 7 === 0 ? 1.8 : .9, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(255, 170, 70, ${a})`;
    ctx.fill();
  }

  // 聚焦脉冲环
  if (r3Focus) {
    const g = r3Scene.find(x => x.key === r3Focus);
    if (g) {
      const p = r3Proj(g.cx, g.cy, g.cz);
      const scale = Math.min(r3Size.w, r3Size.h) * .21 * r3View.zoom;
      const baseR = g.radius * scale * p.persp;
      for (let i = 0; i < 3; i++) {
        const phase = (r3Clock * .35 + i / 3) % 1;
        const rr = baseR * (1.0 + phase * .9);
        ctx.beginPath();
        ctx.arc(p.x, p.y, rr, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(255, 200, 110, ${(1 - phase) * .22})`;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      // 环绕小卫星
      for (let i = 0; i < 6; i++) {
        const a = r3Clock * .5 + (Math.PI * 2 * i) / 6;
        const rr = baseR * 1.16;
        const x = p.x + Math.cos(a) * rr;
        const y = p.y + Math.sin(a) * rr * .42;
        ctx.beginPath(); ctx.arc(x, y, 1.8, 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(255, 225, 170, .55)'; ctx.fill();
      }
    }
  }

  if (r3Focus) {
    const g = r3Scene.find(x => x.key === r3Focus);
    if (g) {
      const p = r3Proj(g.cx, g.cy + g.radius + .58, g.cz);
      ctx.fillStyle = 'rgba(255, 210, 140, .85)';
      ctx.font = '12px Consolas, "Microsoft YaHei UI", monospace';
      ctx.textAlign = 'center';
      ctx.fillText('FOCUS // ' + g.title, p.x, p.y);
    }
  }
  r3DrawDataStream(ctx, w, h, t);
}

function r3UpdateHover() {
  r3Hover = null;
  if (!r3Mouse.inside || r3Drag) return;
  let best = null, bestD = 22;
  r3Scene.forEach(g => {
    g.nodes.forEach(n => {
      const p = r3Proj(g.cx + n.lx, g.cy + n.ly, g.cz + n.lz);
      const d = Math.hypot(r3Mouse.x - p.x, r3Mouse.y - p.y);
      if (d < bestD) { bestD = d; best = { g, n }; }
    });
  });
  r3Hover = best;
}

function r3HoverCard(ctx) {
  if (!r3Hover) return;
  const { g, n } = r3Hover;
  const edges = (g.graph.edges || []).filter(e => e.a === n.id || e.b === n.id);
  const lines = edges.map(e => e.label).filter(Boolean).slice(0, 4);
  if (!lines.length) lines.push(`${n.count || 0} 条发言`);
  const role = n.role === 'owner' ? '群主'
    : (n.role === 'admin' ? '管理员' : (n.admin ? '管理员' : ''));
  const title = `${n.name || n.id}${role ? ' · ' + role : ''}`;
  const sub = `${g.title}${n.center ? ' · 主体账号' : ''}`;
  ctx.save();
  ctx.font = '12px "Microsoft YaHei UI", sans-serif';
  let width = Math.max(ctx.measureText(title).width, ctx.measureText(sub).width);
  ctx.font = '11px "Microsoft YaHei UI", sans-serif';
  lines.forEach(l => { width = Math.max(width, ctx.measureText(l).width); });
  width = Math.min(340, width + 24);
  const bh = 40 + lines.length * 18;
  let bx = r3Mouse.x + 18, by = r3Mouse.y + 18;
  if (bx + width > r3Size.w - 12) bx = r3Mouse.x - width - 18;
  if (by + bh > r3Size.h - 12) by = r3Mouse.y - bh - 18;
  bx = Math.max(12, bx); by = Math.max(12, by);
  ctx.fillStyle = 'rgba(18, 12, 6, .95)';
  ctx.fillRect(bx, by, width, bh);
  ctx.strokeStyle = 'rgba(255, 195, 95, .7)';
  ctx.lineWidth = 1;
  ctx.strokeRect(bx, by, width, bh);
  ctx.textAlign = 'left'; ctx.textBaseline = 'top';
  ctx.fillStyle = 'rgba(255, 230, 175, .98)';
  ctx.font = '12px "Microsoft YaHei UI", sans-serif';
  ctx.fillText(title, bx + 12, by + 8);
  ctx.fillStyle = 'rgba(255, 180, 95, .8)';
  ctx.font = '10px Consolas, "Microsoft YaHei UI", monospace';
  ctx.fillText(sub, bx + 12, by + 24);
  ctx.fillStyle = 'rgba(240, 205, 155, .9)';
  ctx.font = '11px "Microsoft YaHei UI", sans-serif';
  lines.forEach((l, i) => ctx.fillText('· ' + l, bx + 12, by + 41 + i * 18));
  ctx.restore();
}

function r3DrawGraph(ctx, g) {
  const center = r3Proj(g.cx, g.cy, g.cz);
  const scale = Math.min(r3Size.w, r3Size.h) * .21 * r3View.zoom;
  const depth = r3Rot(g.cx, g.cy, g.cz).z;
  const alpha = Math.max(.28, Math.min(1, 1 - (depth + 2) / 5));

  const haloR = Math.max(50, g.radius * scale * 2.6);
  const halo = ctx.createRadialGradient(center.x, center.y, 5,
    center.x, center.y, haloR);
  halo.addColorStop(0, g.kind === 'cross'
    ? 'rgba(255, 200, 110, .18)' : 'rgba(255, 155, 60, .13)');
  halo.addColorStop(1, 'rgba(255, 150, 40, 0)');
  ctx.fillStyle = halo;
  ctx.beginPath(); ctx.arc(center.x, center.y, haloR, 0, Math.PI * 2); ctx.fill();

  const r = g.radius * scale * center.persp;
  ctx.strokeStyle = `rgba(255, 190, 105, ${alpha * .22})`;
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.arc(center.x, center.y, r, 0, Math.PI * 2); ctx.stroke();
  ctx.setLineDash([2, 8]);
  ctx.beginPath(); ctx.ellipse(center.x, center.y, r, r * .34, 0, 0, Math.PI * 2); ctx.stroke();
  ctx.beginPath(); ctx.ellipse(center.x, center.y, r * .34, r, 0, 0, Math.PI * 2); ctx.stroke();
  ctx.setLineDash([]);

  const titleP = r3Proj(g.cx, g.cy + g.radius + .45, g.cz);
  ctx.fillStyle = `rgba(255, 215, 160, ${.45 + .45 * alpha})`;
  ctx.font = '11px Consolas, "Microsoft YaHei UI", monospace';
  ctx.textAlign = 'center';
  ctx.fillText(g.title, titleP.x, titleP.y);

  const hoverId = r3Hover && r3Hover.g.key === g.key ? r3Hover.n.id : '';
  const nodes = g.nodes.map(n => {
    const p = r3Proj(g.cx + n.lx, g.cy + n.ly, g.cz + n.lz);
    const hoverNode = n.id === hoverId;
    let tox = 0, toy = 0;
    if (r3Mouse.inside && !r3Drag) {
      const pull = hoverNode ? .22 : .055;
      tox = (r3Mouse.x - p.x) * pull;
      toy = (r3Mouse.y - p.y) * pull;
      const max = hoverNode ? 26 : 12;
      const len = Math.hypot(tox, toy) || 1;
      if (len > max) { tox = tox / len * max; toy = toy / len * max; }
    }
    n.ox += (tox - n.ox) * .15;
    n.oy += (toy - n.oy) * .15;
    return { ...n, sx: p.x + n.ox, sy: p.y + n.oy,
             depth: p.z, persp: p.persp };
  });
  const byId = new Map(nodes.map(n => [n.id, n]));
  // 聚焦时只给权重最高的 6 条边画文字，避免线一多字叠在一起
  const labelEdges = new Set(
    [...(g.graph.edges || [])]
      .sort((a, b) => (b.weight || 0) - (a.weight || 0))
      .slice(0, 6));

  (g.graph.edges || []).forEach(e => {
    const a = byId.get(e.a), b = byId.get(e.b);
    if (!a || !b) return;
    const hoverEdge = hoverId && (e.a === hoverId || e.b === hoverId);
    const highlighted = r3Focus === g.key || hoverEdge;
    const cross = e.kind === 'cross';
    ctx.beginPath();
    ctx.moveTo(a.sx, a.sy);
    if (cross) {
      ctx.quadraticCurveTo((a.sx + b.sx) / 2, Math.min(a.sy, b.sy) - 18, b.sx, b.sy);
    } else {
      ctx.lineTo(b.sx, b.sy);
    }
    ctx.strokeStyle = cross
      ? `rgba(255, 140, 80, ${highlighted ? .7 : .22 * alpha})`
      : `rgba(255, 190, 100, ${highlighted ? .6 : .28 * alpha})`;
    ctx.lineWidth = highlighted ? 1.4 : .9;
    ctx.setLineDash(cross ? [3, 5] : []);
    ctx.stroke();
    ctx.setLineDash([]);
    if (highlighted && e.label && (hoverEdge || labelEdges.has(e))) {
      r3Label(ctx, (a.sx + b.sx) / 2, (a.sy + b.sy) / 2 - 4,
        e.label, 'rgba(255, 220, 160, .9)', 10);
    }
  });

  nodes.sort((a, b) => a.depth - b.depth).forEach(n => {
    const isAdmin = !!n.admin;
    const isCenter = !!n.center;
    const isHover = n.id === hoverId;
    const base = Math.min(r3Size.w, r3Size.h) * .21 * r3View.zoom;
    let nr = base * (n.persp || 1) * (isCenter ? .13 : .085);
    if (isAdmin) nr *= 1.42;
    if (isHover) nr *= 1.3;
    nr = Math.max(isAdmin ? 10 : 6, Math.min(30, nr));
    const da = Math.max(.35, Math.min(1, (n.depth + 2) / 4));
    ctx.save();
    ctx.globalAlpha = da;
    const grad = ctx.createRadialGradient(n.sx - nr * .3, n.sy - nr * .3, 1,
      n.sx, n.sy, nr);
    if (isAdmin) {
      grad.addColorStop(0, '#ffe9b5'); grad.addColorStop(.55, '#ffc35a'); grad.addColorStop(1, '#b96a14');
    } else if (isCenter) {
      grad.addColorStop(0, '#ffd9a0'); grad.addColorStop(1, '#d47a20');
    } else {
      grad.addColorStop(0, '#d69a4c'); grad.addColorStop(1, '#70400f');
    }
    ctx.beginPath(); ctx.arc(n.sx, n.sy, nr, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.shadowColor = isAdmin ? 'rgba(255, 205, 90, .8)' : 'rgba(255, 170, 70, .35)';
    ctx.shadowBlur = isHover ? 30 : (isAdmin ? 22 : 8);
    ctx.fill(); ctx.shadowBlur = 0;
    ctx.strokeStyle = isHover ? 'rgba(255, 250, 220, .98)'
      : (isAdmin ? 'rgba(255, 245, 200, .95)' : 'rgba(255, 210, 140, .35)');
    ctx.lineWidth = isHover ? 2.4 : (isAdmin ? 2 : 1);
    ctx.stroke();
    if (isHover) {
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, nr + 4 + Math.sin(r3Clock * 4) * 1.5, 0, Math.PI * 2);
      ctx.strokeStyle = 'rgba(255, 225, 160, .55)';
      ctx.setLineDash([3, 5]);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    if (isAdmin) {
      const cy0 = n.sy - nr - 7 + Math.sin(r3Clock * 2 + n.sx) * 1;
      ctx.beginPath();
      ctx.moveTo(n.sx - 5, cy0 + 4); ctx.lineTo(n.sx - 4, cy0 - 4);
      ctx.lineTo(n.sx, cy0 + 1); ctx.lineTo(n.sx + 4, cy0 - 4);
      ctx.lineTo(n.sx + 5, cy0 + 4); ctx.closePath();
      ctx.fillStyle = 'rgba(255, 230, 150, .95)';
      ctx.fill();
    }
    ctx.fillStyle = '#1a1006';
    ctx.font = `${Math.max(8, Math.min(13, nr * .75))}px "Microsoft YaHei UI", sans-serif`;
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText((n.name || '?').slice(0, 1), n.sx, n.sy + .5);
    if (r3Focus === g.key || isCenter || isAdmin || isHover) {
      ctx.fillStyle = 'rgba(245, 215, 170, .88)';
      ctx.font = '10px "Microsoft YaHei UI", sans-serif';
      ctx.textBaseline = 'top';
      ctx.fillText(n.name || n.id, n.sx, n.sy + nr + 4);
    }
    ctx.restore();
  });
}

function r3Label(ctx, x, y, text, color, size) {
  if (!text) return;
  const label = text.length > 16 ? text.slice(0, 15) + '…' : text;
  ctx.save();
  ctx.font = `${size || 10}px "Microsoft YaHei UI", sans-serif`;
  const tw = ctx.measureText(label).width;
  ctx.fillStyle = 'rgba(20, 13, 6, .82)';
  ctx.fillRect(x - tw / 2 - 5, y - size - 2, tw + 10, size + 7);
  ctx.strokeStyle = 'rgba(255, 195, 95, .22)';
  ctx.lineWidth = 1;
  ctx.strokeRect(x - tw / 2 - 5, y - size - 2, tw + 10, size + 7);
  ctx.fillStyle = color || 'rgba(255, 215, 160, .85)';
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  ctx.fillText(label, x, y - size);
  ctx.restore();
}

function updateRelMeta() {
  if (!relData) return;
  const cross = relData.cross || {};
  const nodes = (cross.nodes || relData.nodes || []).length;
  const groups = (relData.groups || []).length;
  const msgs = relData.message_count || 0;
  const src = relData.source === 'model' ? '模型生成' : '本地统计';
  $('relMeta').textContent =
    `${groups} 个群 · 跨群 ${nodes} 人 · ${msgs} 条本地消息 · ${src}`;
  $('relHint').textContent = '拖动旋转 · 滚轮缩放 · 选择关系网聚焦查看连线文字';
  r3SyncScope();
}

function r3SyncScope() {
  const sel = $('relScope');
  if (!sel) return;
  const graphs = r3Graphs();
  const wanted = ['', ...graphs.map(g => g.key)];
  const existing = [...sel.options].map(o => o.value);
  if (existing.join('|') !== wanted.join('|')) {
    sel.innerHTML = '<option value="">全部关系网</option>' +
      graphs.map(g => `<option value="${g.key}">${g.title}</option>`).join('');
  }
  if (r3Focus && !graphs.some(g => g.key === r3Focus)) r3Focus = '';
  sel.value = r3Focus;
}

function r3ResetView() {
  r3View = { yaw: -0.55, pitch: 0.26, zoom: 1 };
  r3Focus = '';
  r3Pan = { x: 0, y: 0 };
  r3PanTarget = { x: 0, y: 0 };
  const sel = $('relScope');
  if (sel) sel.value = '';
}

function r3SetFocus(key) {
  r3Focus = key || '';
  const sel = $('relScope');
  if (sel) sel.value = r3Focus;
}

function r3GraphAtPoint(clientX, clientY) {
  const canvas = $('relCanvas');
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  const x = (clientX - rect.left) * (r3Size.w / rect.width || 1);
  const y = (clientY - rect.top) * (r3Size.h / rect.height || 1);
  let best = null, bestD = 1e9;
  r3Scene.forEach(g => {
    const p = r3Proj(g.cx, g.cy, g.cz);
    const scale = Math.min(r3Size.w, r3Size.h) * .21 * r3View.zoom;
    const r = Math.max(40, g.radius * scale * p.persp * 1.45);
    const d = Math.hypot(x - p.x, y - p.y);
    if (d <= r && d < bestD) { bestD = d; best = g; }
  });
  return best;
}

function r3ClickAt(clientX, clientY) {
  const g = r3GraphAtPoint(clientX, clientY);
  r3SetFocus(g ? g.key : '');
}

function r3Bind() {
  const canvas = $('relCanvas');
  if (canvas && !canvas.dataset.r3bound) {
    canvas.dataset.r3bound = '1';
    canvas.style.cursor = 'grab';
    canvas.addEventListener('pointerdown', e => {
      const rect = canvas.getBoundingClientRect();
      r3Mouse.x = (e.clientX - rect.left) * (r3Size.w / rect.width || 1);
      r3Mouse.y = (e.clientY - rect.top) * (r3Size.h / rect.height || 1);
      r3Mouse.inside = true;
      r3PointerDown = { x: e.clientX, y: e.clientY };
      r3Drag = { x: e.clientX, y: e.clientY };
      canvas.setPointerCapture?.(e.pointerId);
      canvas.style.cursor = 'grabbing';
    });
    canvas.addEventListener('pointermove', e => {
      const rect = canvas.getBoundingClientRect();
      r3Mouse.x = (e.clientX - rect.left) * (r3Size.w / rect.width || 1);
      r3Mouse.y = (e.clientY - rect.top) * (r3Size.h / rect.height || 1);
      r3Mouse.inside = true;
      if (!r3Drag) return;
      r3View.yaw += (e.clientX - r3Drag.x) * 0.008;
      r3View.pitch = Math.max(-1.25, Math.min(1.25,
        r3View.pitch - (e.clientY - r3Drag.y) * 0.008));
      r3Drag = { x: e.clientX, y: e.clientY };
    });
    const end = () => {
      r3Drag = null;
      if (canvas) canvas.style.cursor = 'grab';
    };
    const leave = () => {
      r3Mouse.inside = false;
      r3Hover = null;
      r3PointerDown = null;
      end();
    };
    canvas.addEventListener('pointerup', e => {
      const moved = r3PointerDown
        ? Math.hypot(e.clientX - r3PointerDown.x, e.clientY - r3PointerDown.y) : 99;
      if (moved < 7) r3ClickAt(e.clientX, e.clientY);
      r3PointerDown = null;
      end();
    });
    canvas.addEventListener('pointercancel', () => {
      r3PointerDown = null;
      end();
    });
    canvas.addEventListener('pointerleave', leave);
    canvas.addEventListener('pointerenter', () => { r3Mouse.inside = true; });
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      r3View.zoom = Math.max(.45, Math.min(2.6,
        r3View.zoom * Math.exp(-e.deltaY * .0012)));
    }, { passive: false });
  }
  const sel = $('relScope');
  if (sel && !sel.dataset.r3bound) {
    sel.dataset.r3bound = '1';
    sel.onchange = () => { r3SetFocus(sel.value); };
  }
  const reset = $('btnRelReset');
  if (reset && !reset.dataset.r3bound) {
    reset.dataset.r3bound = '1';
    reset.onclick = r3ResetView;
  }
}

window.addEventListener('DOMContentLoaded', r3Bind);
if (document.readyState !== 'loading') r3Bind();
