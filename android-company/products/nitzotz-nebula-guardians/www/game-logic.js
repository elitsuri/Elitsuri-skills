'use strict';
/* ניצוץ: שומרי הערפילית — pure game logic, no DOM, no network.
   Board: array of 16. 0 = empty, -1 = blocked cell, 1..11 = star tier. */
(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.NitzotzLogic = api;
})(typeof self !== 'undefined' ? self : this, function () {
  const SIZE = 4, CELLS = 16, MAX_TIER = 11, ENERGY_MAX = 100, SAVE_VERSION = 2;

  const TIER_NAMES = ['', 'ניצוץ', 'גחלילית', 'כוכב־בוקר', 'כוכב־ערב', 'כוכב־צפון',
    'כוכב־אש', 'כוכב־קרח', 'כוכב־זהב', 'כוכב־סגול', 'שמש קטנה', 'לב הערפילית'];
  const tierValue = t => Math.pow(2, t);

  const LEVELS = [
    { id: 1,  name: 'האור הראשון',   target: 5, moves: 60, blocked: [],          reward: 30 },
    { id: 2,  name: 'שביל הגחליליות', target: 5, moves: 50, blocked: [],          reward: 35 },
    { id: 3,  name: 'אבן בערפל',      target: 6, moves: 55, blocked: [5],         reward: 45 },
    { id: 4,  name: 'צומת הכוכבים',   target: 6, moves: 48, blocked: [10],        reward: 50 },
    { id: 5,  name: 'שני שערים',      target: 6, moves: 52, blocked: [5, 10],     reward: 60 },
    { id: 6,  name: 'רוח סולארית',    target: 7, moves: 60, blocked: [0],         reward: 70 },
    { id: 7,  name: 'מבוך האור',      target: 7, moves: 58, blocked: [6, 9],      reward: 80 },
    { id: 8,  name: 'לב קפוא',        target: 7, moves: 52, blocked: [5, 6, 9, 10], reward: 95 },
    { id: 9,  name: 'סופת מטאורים',   target: 8, moves: 70, blocked: [3, 12],     reward: 110 },
    { id: 10, name: 'שומרי הסף',      target: 8, moves: 64, blocked: [5, 10, 15], reward: 125 },
    { id: 11, name: 'הערפילית העמוקה', target: 9, moves: 85, blocked: [6, 9],     reward: 150 },
    { id: 12, name: 'לב הערפילית',    target: 9, moves: 78, blocked: [0, 5, 10, 15], reward: 200 },
  ];
  const levelById = id => LEVELS.find(l => l.id === id) || null;

  function emptyBoard(blocked) {
    const b = Array(CELLS).fill(0);
    (blocked || []).forEach(i => { if (i >= 0 && i < CELLS) b[i] = -1; });
    return b;
  }
  const idx = (r, c) => r * SIZE + c;
  const rowOf = i => Math.floor(i / SIZE), colOf = i => i % SIZE;

  /* Lines of cell indexes in travel order for a direction. */
  function linesFor(dir) {
    const lines = [];
    for (let k = 0; k < SIZE; k++) {
      const line = [];
      for (let s = 0; s < SIZE; s++) {
        if (dir === 'left') line.push(idx(k, s));
        else if (dir === 'right') line.push(idx(k, SIZE - 1 - s));
        else if (dir === 'up') line.push(idx(s, k));
        else if (dir === 'down') line.push(idx(SIZE - 1 - s, k));
      }
      lines.push(line);
    }
    return lines;
  }

  /* Slide+merge one segment (no blocked cells inside).
     Returns {out:[tiers...], merges:[{pos,tier}], gained, energy} */
  function slideSegment(seg) {
    const tiles = seg.filter(v => v > 0);
    const out = [], merges = [];
    let gained = 0, energy = 0;
    for (let i = 0; i < tiles.length; i++) {
      if (i + 1 < tiles.length && tiles[i] === tiles[i + 1] && tiles[i] < MAX_TIER) {
        const t = tiles[i] + 1;
        merges.push({ pos: out.length, tier: t });
        gained += tierValue(t) * 10;
        energy += 10 + t * 4;
        out.push(t); i++;
      } else out.push(tiles[i]);
    }
    while (out.length < seg.length) out.push(0);
    return { out, merges, gained, energy };
  }

  function move(board, dir) {
    const next = board.slice();
    let moved = false, gained = 0, energy = 0;
    const merges = [];
    for (const line of linesFor(dir)) {
      let segCells = [];
      const flush = () => {
        if (!segCells.length) return;
        const seg = segCells.map(i => board[i]);
        const r = slideSegment(seg);
        segCells.forEach((cell, p) => {
          if (next[cell] !== r.out[p]) moved = true;
          next[cell] = r.out[p];
        });
        r.merges.forEach(m => merges.push({ index: segCells[m.pos], tier: m.tier }));
        gained += r.gained; energy += r.energy;
        segCells = [];
      };
      for (const cell of line) {
        if (board[cell] === -1) flush(); else segCells.push(cell);
      }
      flush();
    }
    return { board: next, moved, merges, gained, energy };
  }

  /* Tile-identity move for UI animation. tiles: [{id,tier,r,c}] */
  function moveTiles(tiles, dir, blocked) {
    const board = emptyBoard(blocked);
    tiles.forEach(t => { board[idx(t.r, t.c)] = t.tier; });
    const res = move(board, dir);
    if (!res.moved) return { tiles, moved: false, merges: [], gained: 0, energy: 0, board };
    // Rebuild tile objects: walk each line segment, match sources in order.
    const byCell = {};
    tiles.forEach(t => { byCell[idx(t.r, t.c)] = t; });
    const outTiles = [], mergeEvents = [];
    for (const line of linesFor(dir)) {
      let segCells = [];
      const flush = () => {
        if (!segCells.length) return;
        const sources = segCells.map(i => byCell[i]).filter(Boolean);
        let dest = 0, si = 0;
        while (si < sources.length) {
          const a = sources[si], b = sources[si + 1];
          const cell = segCells[dest];
          if (b && a.tier === b.tier && a.tier < MAX_TIER) {
            outTiles.push({ id: a.id, tier: a.tier + 1, r: rowOf(cell), c: colOf(cell), mergedFrom: [a.id, b.id] });
            mergeEvents.push({ index: cell, tier: a.tier + 1, fromIds: [a.id, b.id] });
            si += 2;
          } else {
            outTiles.push({ id: a.id, tier: a.tier, r: rowOf(cell), c: colOf(cell) });
            si += 1;
          }
          dest++;
        }
        segCells = [];
      };
      for (const cell of line) {
        if (board[cell] === -1) flush(); else segCells.push(cell);
      }
      flush();
    }
    return { tiles: outTiles, moved: true, merges: mergeEvents, gained: res.gained, energy: res.energy, board: res.board };
  }

  function emptyCells(board) {
    const e = []; board.forEach((v, i) => { if (v === 0) e.push(i); }); return e;
  }
  function spawn(board, rng, tier) {
    rng = rng || Math.random;
    const e = emptyCells(board);
    if (!e.length) return -1;
    const cell = e[Math.floor(rng() * e.length)];
    board[cell] = tier || (rng() < 0.85 ? 1 : 2);
    return cell;
  }
  function canMove(board) {
    if (emptyCells(board).length) return true;
    for (let r = 0; r < SIZE; r++) for (let c = 0; c < SIZE; c++) {
      const v = board[idx(r, c)];
      if (v <= 0) continue;
      if (c + 1 < SIZE && board[idx(r, c + 1)] === v) return true;
      if (r + 1 < SIZE && board[idx(r + 1, c)] === v) return true;
    }
    return false;
  }
  const highestTier = board => board.reduce((m, v) => Math.max(m, v), 0);
  const addEnergy = (cur, gain) => Math.min(ENERGY_MAX, Math.max(0, cur + gain));

  /* Light pulse: move the tile at `index` into an adjacent empty cell.
     Prefers the direction given, else first free neighbour (up,right,down,left). */
  function pulseMove(board, index, preferDir) {
    const v = board[index];
    if (!v || v < 0) return null;
    const r = rowOf(index), c = colOf(index);
    const dirs = { up: [-1, 0], right: [0, 1], down: [1, 0], left: [0, -1] };
    const order = preferDir && dirs[preferDir]
      ? [preferDir, ...Object.keys(dirs).filter(d => d !== preferDir)]
      : Object.keys(dirs);
    for (const d of order) {
      const nr = r + dirs[d][0], nc = c + dirs[d][1];
      if (nr < 0 || nr >= SIZE || nc < 0 || nc >= SIZE) continue;
      const target = idx(nr, nc);
      if (board[target] === 0) {
        const next = board.slice();
        next[target] = v; next[index] = 0;
        return { board: next, from: index, to: target };
      }
    }
    return null;
  }
  function pulseTargets(board) {
    const out = [];
    board.forEach((v, i) => { if (v > 0 && pulseMove(board, i)) out.push(i); });
    return out;
  }

  const isWin = (board, level) => highestTier(board) >= level.target;
  function isLose(board, level, movesUsed) {
    if (isWin(board, level)) return false;
    return movesUsed >= level.moves || !canMove(board);
  }
  function starsFor(level, movesUsed) {
    const left = level.moves - movesUsed;
    if (left >= level.moves * 0.35) return 3;
    if (left >= level.moves * 0.15) return 2;
    return 1;
  }

  /* Deterministic RNG + daily challenge */
  function hashSeed(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }
  function seededRng(seed) {
    let s = seed >>> 0 || 1;
    return function () { s = (Math.imul(s, 1103515245) + 12345) >>> 0; return s / 4294967296; };
  }
  function dailyLevel(dateStr) {
    const rng = seededRng(hashSeed('nitzotz-daily-' + dateStr));
    const blockedPool = [[], [5], [10], [6, 9], [0, 15], [5, 10]];
    return {
      id: 'daily-' + dateStr, name: 'אתגר יומי', daily: true, date: dateStr,
      target: 6 + Math.floor(rng() * 3), moves: 45 + Math.floor(rng() * 25),
      blocked: blockedPool[Math.floor(rng() * blockedPool.length)], reward: 60,
    };
  }
  function newBoard(level, rng) {
    const b = emptyBoard(level.blocked);
    spawn(b, rng); spawn(b, rng);
    return b;
  }

  const MISSIONS = [
    { id: 'merges30', name: 'מזגו 30 כוכבים', goal: 30, metric: 'merges', reward: 40 },
    { id: 'wins2', name: 'נצחו 2 שלבים', goal: 2, metric: 'wins', reward: 60 },
    { id: 'tier6', name: 'הגיעו לכוכב־אש', goal: 6, metric: 'bestTier', reward: 50 },
    { id: 'games3', name: 'שחקו 3 משחקים', goal: 3, metric: 'games', reward: 30 },
  ];

  function defaultSave() {
    return {
      version: SAVE_VERSION, stardust: 0, unlockedLevel: 1, stars: {}, bestTier: 0,
      theme: 'violet', ownedThemes: ['violet'],
      settings: { music: 0.5, sfx: 0.8, vibration: true },
      tutorialDone: false, dailyDone: {}, missions: { date: '', progress: {}, claimed: [] },
      current: null,
    };
  }
  function serializeSave(save) { return JSON.stringify(save); }
  function deserializeSave(text) {
    try {
      const s = JSON.parse(text);
      if (!s || s.version !== SAVE_VERSION) return null;
      if (typeof s.stardust !== 'number' || s.stardust < 0) return null;
      if (!s.settings || typeof s.settings.music !== 'number') return null;
      if (!Array.isArray(s.ownedThemes) || !s.ownedThemes.length) return null;
      const d = defaultSave();
      return Object.assign(d, s, { settings: Object.assign(d.settings, s.settings) });
    } catch (e) { return null; }
  }
  /* Atomic-ish write: tmp key first, then main, then clear tmp. */
  function writeSave(storage, key, save) {
    const text = serializeSave(save);
    storage.setItem(key + '.tmp', text);
    storage.setItem(key, text);
    storage.removeItem(key + '.tmp');
  }
  function readSave(storage, key) {
    return deserializeSave(storage.getItem(key)) ||
           deserializeSave(storage.getItem(key + '.tmp')) || defaultSave();
  }

  const THEMES = [
    { id: 'violet', name: 'ערפילית סגולה', cost: 0 },
    { id: 'teal', name: 'ערפילית טורקיז', cost: 150 },
    { id: 'ember', name: 'ערפילית גחלים', cost: 300 },
    { id: 'aurora', name: 'זוהר קוטבי', cost: 500 },
  ];

  /* Monetization: isolated, disabled interface. No SDK, no keys, no network,
     nothing rendered in the UI. */
  const Monetization = Object.freeze({
    enabled: false,
    showRewardedAd: function () { return Promise.resolve(false); },
    purchase: function () { return Promise.resolve(false); },
  });

  return {
    SIZE, CELLS, MAX_TIER, ENERGY_MAX, SAVE_VERSION, TIER_NAMES, tierValue,
    LEVELS, levelById, emptyBoard, idx, rowOf, colOf, slideSegment, move, moveTiles,
    emptyCells, spawn, canMove, highestTier, addEnergy, pulseMove, pulseTargets,
    isWin, isLose, starsFor, hashSeed, seededRng, dailyLevel, newBoard,
    MISSIONS, THEMES, defaultSave, serializeSave, deserializeSave, writeSave, readSave,
    Monetization,
  };
});
