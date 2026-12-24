const assert = require('assert');
const L = require('../www/game-logic.js');
let n = 0; const t = (name, fn) => { fn(); n++; console.log('ok', n, name); };
const B = rows => rows.flat();

t('slide merges pair and gains score+energy', () => {
  const r = L.move(B([[1,1,0,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]), 'left');
  assert.strictEqual(r.board[0], 2); assert.strictEqual(r.gained, 40);
  assert.ok(r.energy > 0); assert.deepStrictEqual(r.merges, [{index:0, tier:2}]);
});
t('no triple chain merge', () => {
  assert.deepStrictEqual(L.slideSegment([1,1,1,0]).out, [2,1,0,0]);
});
t('two pairs merge in one line', () => {
  assert.deepStrictEqual(L.slideSegment([2,2,3,3]).out, [3,4,0,0]);
});
t('max tier never merges', () => {
  assert.deepStrictEqual(L.slideSegment([11,11,0,0]).out, [11,11,0,0]);
});
t('all four directions', () => {
  const b = B([[1,1,0,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.move(b,'right').board[3], 2);
  const c = B([[1,0,0,0],[1,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.move(c,'up').board[0], 2);
  assert.strictEqual(L.move(c,'down').board[12], 2);
});
t('blocked cell splits a line', () => {
  const b = B([[1,-1,1,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  const r = L.move(b, 'left');
  assert.deepStrictEqual(r.board.slice(0,4), [1,-1,1,0]);
  assert.strictEqual(r.merges.length, 0);
});
t('tiles slide up to blocked cell', () => {
  const b = B([[0,1,-1,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.deepStrictEqual(L.move(b,'left').board.slice(0,4), [1,0,-1,0]);
  const c = B([[0,0,-1,1],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.deepStrictEqual(L.move(c,'left').board.slice(0,4), [0,0,-1,1]); // segment of 1, stays
});
t('no-op move reports moved=false', () => {
  const b = B([[1,2,3,4],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.move(b,'left').moved, false);
});
t('moveTiles keeps identity and reports merge sources', () => {
  const tiles = [{id:1,tier:2,r:0,c:1},{id:2,tier:2,r:0,c:3},{id:3,tier:1,r:1,c:0}];
  const r = L.moveTiles(tiles, 'left', []);
  assert.strictEqual(r.moved, true);
  const merged = r.tiles.find(x => x.tier === 3);
  assert.ok(merged && merged.r === 0 && merged.c === 0);
  assert.deepStrictEqual(r.merges[0].fromIds, [1,2]);
  assert.strictEqual(r.tiles.length, 2);
});
t('moveTiles respects blocked cells', () => {
  const tiles = [{id:1,tier:1,r:0,c:0},{id:2,tier:1,r:0,c:2}];
  const r = L.moveTiles(tiles, 'left', [1]);
  assert.strictEqual(r.tiles.length, 2);
  assert.ok(r.tiles.every(x => x.tier === 1));
});
t('spawn only into empty, never blocked', () => {
  const b = Array(16).fill(1); b[5] = -1; b[9] = 0;
  assert.strictEqual(L.spawn(b, () => 0), 9);
  assert.strictEqual(L.spawn(Array(16).fill(1)), -1);
});
t('new board has two tiles and blocked cells', () => {
  const b = L.newBoard(L.levelById(8), L.seededRng(7));
  assert.strictEqual(b.filter(v => v > 0).length, 2);
  assert.strictEqual(b.filter(v => v === -1).length, 4);
});
t('canMove: stuck board vs pair board', () => {
  assert.strictEqual(L.canMove(B([[1,2,1,2],[2,1,2,1],[1,2,1,2],[2,1,2,1]])), false);
  assert.strictEqual(L.canMove(B([[1,1,3,4],[5,6,7,8],[9,10,9,8],[7,6,5,4]])), true);
});
t('energy clamps at max', () => {
  assert.strictEqual(L.addEnergy(95, 50), L.ENERGY_MAX);
  assert.strictEqual(L.addEnergy(10, 18), 28);
});
t('pulse moves tile into adjacent empty', () => {
  const b = B([[0,3,0,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  const r = L.pulseMove(b, 1, 'left');
  assert.strictEqual(r.to, 0); assert.strictEqual(r.board[0], 3); assert.strictEqual(r.board[1], 0);
});
t('pulse refuses blocked/full neighbours and empty source', () => {
  const b = B([[2,3,4,5],[6,7,8,9],[2,3,4,5],[6,7,8,0]]);
  assert.strictEqual(L.pulseMove(b, 5), null); // surrounded
  assert.strictEqual(L.pulseMove(b, 8), null); // empty source
  const c = B([[-1,3,-1,0],[0,-1,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.pulseMove(c, 1), null); // only blocked neighbours
});
t('pulseTargets lists only movable tiles', () => {
  const b = B([[2,3,4,5],[6,7,8,9],[0,0,0,0],[0,0,0,0]]);
  assert.deepStrictEqual(L.pulseTargets(b), [4,5,6,7]);
});
t('win / lose / stars', () => {
  const lv = L.levelById(1);
  const win = B([[5,0,0,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.isWin(win, lv), true);
  assert.strictEqual(L.isLose(win, lv, 999), false);
  const low = B([[2,0,0,0],[0,0,0,0],[0,0,0,0],[0,0,0,0]]);
  assert.strictEqual(L.isLose(low, lv, lv.moves), true);
  assert.strictEqual(L.isLose(low, lv, 3), false);
  assert.strictEqual(L.starsFor(lv, 10), 3);
  assert.strictEqual(L.starsFor(lv, lv.moves - 1), 1);
});
t('12 levels, sane targets/moves/blocked', () => {
  assert.strictEqual(L.LEVELS.length, 12);
  L.LEVELS.forEach(lv => {
    assert.ok(lv.target >= 5 && lv.target <= 9);
    assert.ok(lv.moves >= 40);
    assert.ok(lv.blocked.every(i => i >= 0 && i < 16));
    assert.strictEqual(new Set(lv.blocked).size, lv.blocked.length);
  });
});
t('daily level is deterministic per date', () => {
  assert.deepStrictEqual(L.dailyLevel('2026-12-24'), L.dailyLevel('2026-12-24'));
  const d = L.dailyLevel('2026-12-25');
  assert.ok(d.target >= 6 && d.target <= 8 && d.moves >= 45);
});
t('seeded rng deterministic', () => {
  const a = L.seededRng(42), b = L.seededRng(42);
  assert.deepStrictEqual([a(),a(),a()], [b(),b(),b()]);
});
t('save roundtrip + validation', () => {
  const s = L.defaultSave(); s.stardust = 123; s.unlockedLevel = 4;
  const back = L.deserializeSave(L.serializeSave(s));
  assert.strictEqual(back.stardust, 123); assert.strictEqual(back.unlockedLevel, 4);
  assert.strictEqual(L.deserializeSave('garbage'), null);
  assert.strictEqual(L.deserializeSave('{"version":1}'), null);
  assert.strictEqual(L.deserializeSave(JSON.stringify({version:2, stardust:-5})), null);
});
t('atomic write/read with tmp fallback', () => {
  const store = {}; const storage = {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k,v) => { store[k] = v; }, removeItem: k => { delete store[k]; } };
  const s = L.defaultSave(); s.stardust = 77;
  L.writeSave(storage, 'k', s);
  assert.strictEqual(store['k.tmp'], undefined);
  assert.strictEqual(L.readSave(storage, 'k').stardust, 77);
  store['k'] = 'corrupt'; store['k.tmp'] = L.serializeSave(s);
  assert.strictEqual(L.readSave(storage, 'k').stardust, 77);
  assert.strictEqual(L.readSave(storage, 'missing').stardust, 0);
});
t('monetization interface disabled, no-op', async () => {
  assert.strictEqual(L.Monetization.enabled, false);
  assert.strictEqual(await L.Monetization.showRewardedAd(), false);
  assert.strictEqual(await L.Monetization.purchase(), false);
});
t('missions and themes defined', () => {
  assert.strictEqual(L.MISSIONS.length, 4);
  assert.strictEqual(L.THEMES[0].cost, 0);
  assert.ok(L.THEMES.every(th => th.cost >= 0));
});
t('random play invariants, 800 moves across levels', () => {
  const rng = L.seededRng(1234);
  const dirs = ['left','right','up','down'];
  let totalMoves = 0, merges = 0;
  for (const lv of [L.levelById(1), L.levelById(5), L.levelById(8), L.levelById(12)]) {
    let board = L.newBoard(lv, rng), energy = 0;
    for (let i = 0; i < 200 && L.canMove(board); i++) {
      const r = L.move(board, dirs[Math.floor(rng()*4)]);
      if (!r.moved) continue;
      board = r.board; totalMoves++; merges += r.merges.length;
      energy = L.addEnergy(energy, r.energy);
      assert.ok(energy >= 0 && energy <= L.ENERGY_MAX);
      lv.blocked.forEach(bi => assert.strictEqual(board[bi], -1));
      assert.ok(board.every(v => v >= -1 && v <= L.MAX_TIER));
      if (energy >= L.ENERGY_MAX) {
        const targets = L.pulseTargets(board);
        if (targets.length) {
          const p = L.pulseMove(board, targets[0]);
          assert.ok(p); board = p.board; energy = 0;
        }
      }
      L.spawn(board, rng);
    }
  }
  assert.ok(totalMoves > 100, 'moves=' + totalMoves);
  assert.ok(merges > 20, 'merges=' + merges);
  console.log('  random moves:', totalMoves, 'merges:', merges);
});
console.log('\n' + n + '/' + n + ' tests passed');
