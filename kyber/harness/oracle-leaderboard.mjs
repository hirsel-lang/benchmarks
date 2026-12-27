// Adapted from kybersql/bench/rooms/race.mjs at 57afb854. See LICENSE-kyber.
// 1,000 players split into two 500-player pools:
// - Pool A (0..499): steady ladder, promoted on steps 3c-1 to score 10c.
// - Pool B (500..999): challengers promoted to #1 on steps 3c-2 (score 10c-5),
//   then demoted off the board on steps 3c (score -10000), forcing #11 back into #10.
const POOL = 500;
const DEMOTED = -10000;
const slotA = (t) => ((t % POOL) + POOL) % POOL;
const slotB = (c) => POOL + (((c % POOL) + POOL) % POOL);

export function initialScores() {
  const rows = [];
  for (let t = -(POOL - 1); t <= 0; t++) rows.push({ id: slotA(t), score: 10 * t });
  for (let id = POOL; id < POOL * 2; id++) rows.push({ id, score: DEMOTED });
  rows.sort((a, b) => a.id - b.id);
  return rows;
}

export function writeForVersion(v) {
  const c = Math.ceil(v / 3);
  const phase = v % 3;
  if (phase === 1) return { id: slotB(c), score: 10 * c - 5 }; // promote challenger to #1
  if (phase === 2) return { id: slotA(c), score: 10 * c };     // promote ladder player to #1
  return { id: slotB(c), score: DEMOTED };                     // demote #2 off the board
}

export function expectedBoard(v) {
  if (v === 0) return Array.from({ length: 10 }, (_, i) => ({ id: slotA(-i), score: -10 * i }));
  const c = Math.ceil(v / 3);
  const phase = v % 3;
  if (phase === 1) {
    return [
      { id: slotB(c), score: 10 * c - 5 },
      ...Array.from({ length: 9 }, (_, i) => ({ id: slotA(c - 1 - i), score: 10 * (c - 1 - i) })),
    ];
  }
  if (phase === 2) {
    return [
      { id: slotA(c), score: 10 * c },
      { id: slotB(c), score: 10 * c - 5 },
      ...Array.from({ length: 8 }, (_, i) => ({ id: slotA(c - 1 - i), score: 10 * (c - 1 - i) })),
    ];
  }
  return Array.from({ length: 10 }, (_, i) => ({ id: slotA(c - i), score: 10 * (c - i) }));
}

export function verifyBoard(rows) {
  if (rows.length !== 10) return null;
  const s0 = rows[0]?.score;
  const s1 = rows[1]?.score;
  if (!Number.isInteger(s0) || !Number.isInteger(s1)) return null;
  let v;
  if (s0 === 0 && s1 === -10) {
    v = 0;
  } else if (((s0 % 10) + 10) % 10 === 5) {
    const c = (s0 + 5) / 10;
    if (c < 1) return null;
    v = 3 * c - 2;
  } else if (((s0 % 10) + 10) % 10 === 0) {
    const c = s0 / 10;
    if (c < 1) return null;
    if (s1 === s0 - 5) v = 3 * c - 1;
    else if (s1 === s0 - 10) v = 3 * c;
    else return null;
  } else {
    return null;
  }
  const want = expectedBoard(v);
  for (let i = 0; i < 10; i++) {
    if (rows[i].id !== want[i].id || rows[i].score !== want[i].score) return null;
  }
  return v;
}

export function createConcurrentVerifier() {
  const scores = new Int32Array(POOL * 2);
  for (const { id, score } of initialScores()) scores[id] = score;
  let settled = 0;
  let trackedUpTo = 0;
  const touched = new Map();
  let prevWindow = null;
  const credited = new Set([0]);
  let reorderedCount = 0;

  function syncTouched(sent) {
    while (trackedUpTo < sent) {
      const w = ++trackedUpTo;
      const { id, score } = writeForVersion(w);
      let list = touched.get(id);
      if (!list) {
        list = [];
        touched.set(id, list);
      }
      list.push({ w, score });
    }
  }

  function isValidInWindow(rows, baseScores, winTouched) {
    if (rows.length !== 10) return null;
    const inBoard = new Uint8Array(POOL * 2);
    for (let i = 0; i < 10; i++) {
      const { id, score } = rows[i] ?? {};
      if (!Number.isInteger(id) || id < 0 || id >= POOL * 2 || !Number.isInteger(score)) return null;
      if (inBoard[id]) return null;
      inBoard[id] = 1;
      if (i > 0) {
        const prev = rows[i - 1];
        if (score > prev.score || (score === prev.score && id <= prev.id)) return null;
      }
    }

    // Every displayed row must match its settled score or a write in the window.
    for (let i = 0; i < 10; i++) {
      const { id, score } = rows[i];
      if (score === baseScores[id]) continue;
      const list = winTouched.get(id);
      if (!list || !list.some((x) => x.score === score)) return null;
    }

    // Every player omitted from the top 10 must have a valid score that loses to rows[9].
    const cutScore = rows[9].score;
    const cutId = rows[9].id;
    for (let id = 0; id < POOL * 2; id++) {
      if (inBoard[id]) continue;
      const base = baseScores[id];
      if (base < cutScore || (base === cutScore && id > cutId)) continue;
      const list = winTouched.get(id);
      if (!list || !list.some((x) => x.score < cutScore || (x.score === cutScore && id > cutId))) {
        return null;
      }
    }
    return inBoard;
  }

  return {
    get reorderedCount() { return reorderedCount; },
    get settled() { return settled; },
    verify(rows, sent, ackedPrefix = sent, draining = true) {
      if (sent > settled) prevWindow = null;
      syncTouched(sent);
      const exact = verifyBoard(rows);
      // Only advance settled at quiet boundaries (initial state, single-write
      // isolated step where only one write occurred since settled, or end-of-burst
      // drain where every write 1..sent has been acknowledged and no new writes
      // are being issued). Never settle mid-burst so lagging reader snapshots
      // can never collide with a cleared touched map.
      const canSettle = exact !== null && exact === sent && (
        exact === 0 ||
        (exact === settled && ackedPrefix === sent) ||
        (exact === settled + 1 && ackedPrefix === sent) ||
        (draining && ackedPrefix === sent)
      );
      if (canSettle) {
        const prev = settled;
        if (exact > prev + 1) {
          prevWindow = { scores: new Int32Array(scores), touched: new Map(touched) };
        } else if (exact > prev) {
          prevWindow = null;
        }
        for (let w = prev + 1; w <= exact; w++) {
          const { id, score } = writeForVersion(w);
          scores[id] = score;
        }
        settled = exact;
        touched.clear();
        trackedUpTo = settled;
        if (exact === 0) return { v: 0, settled: 0 };
        let pick = null;
        for (let w = exact; w > prev; w--) {
          if (!credited.has(w)) {
            pick = w;
            break;
          }
        }
        if (pick !== null) credited.add(pick);
        return { v: pick, settled: exact };
      }

      // A lagging reader socket can deliver a valid intermediate snapshot from
      // the just-settled concurrent burst during the post-drain quiet pause when
      // an earlier board happened to equal expectedBoard(sent) before a slow
      // writer's promote+demote pair arrived. Validate it strictly against that
      // just-settled burst without crediting it or advancing settled.
      if (sent <= settled) {
        if (sent === settled && prevWindow && isValidInWindow(rows, prevWindow.scores, prevWindow.touched)) {
          return { v: null, settled: null };
        }
        return null;
      }

      // Verify any in-flight board against (settled, sent].
      const inBoard = isValidInWindow(rows, scores, touched);
      if (!inBoard) return null;

      // Credit at most one newly-visible write for this verified intermediate board.
      if (exact === null) reorderedCount++;
      let pick = null;
      for (let w = sent; w > settled; w--) {
        if (credited.has(w)) continue;
        const { id, score } = writeForVersion(w);
        if (score === DEMOTED) {
          if (!inBoard[id] && credited.has(w - 2)) {
            pick = w;
            break;
          }
        } else if (inBoard[id] && rows.some((r) => r.id === id && r.score === score)) {
          pick = w;
          break;
        }
      }
      if (pick !== null) credited.add(pick);
      return { v: pick, settled: null };
    },
  };
}
