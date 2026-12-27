// Records the WebSocket handshakes this process completed: endpoint, negotiated subprotocol,
// extensions and query flags (without tokens or connection ids), and close codes.
// When SB_R4_STAGE_TRACE=1, also tracks WebSocket send timestamps and frame/byte counters
// for symmetric R4 dispatch->socket telemetry and transport overlay inspection.
import { subscribe } from 'node:diagnostics_channel';
import { writeSync } from 'node:fs';
import { performance } from 'node:perf_hooks';

const volatile = new Set(['token', 'connection_id', 'session_id']);
const opens = new Map();
const closes = {};
const stageTrace = process.env.SB_R4_STAGE_TRACE === '1';

const wsStats = {
  frames_sent: 0,
  bytes_sent: 0,
  frames_recv: 0,
  bytes_recv: 0,
};
let sendSeq = 0;
let lastSendMs = 0;
let pendingSendStamps = [];

function payloadBytes(data) {
  if (typeof data === 'string') return Buffer.byteLength(data);
  if (data && typeof data.byteLength === 'number') return data.byteLength;
  if (data && typeof data.size === 'number') return data.size;
  return 0;
}

if (stageTrace && typeof globalThis.WebSocket === 'function') {
  const origSend = globalThis.WebSocket.prototype.send;
  globalThis.WebSocket.prototype.send = function (data) {
    const t = performance.now();
    wsStats.frames_sent++;
    wsStats.bytes_sent += payloadBytes(data);
    sendSeq++;
    lastSendMs = t;
    if (pendingSendStamps.length) {
      const callbacks = pendingSendStamps;
      pendingSendStamps = [];
      for (let i = 0; i < callbacks.length; i++) callbacks[i](t);
    }
    return origSend.call(this, data);
  };
  globalThis.__k2WsProbe = {
    seq: () => sendSeq,
    lastSendMs: () => lastSendMs,
    onNextSend(cb) {
      pendingSendStamps.push(cb);
    },
    snapshot() {
      return {
        frames_sent: wsStats.frames_sent,
        bytes_sent: wsStats.bytes_sent,
        frames_recv: wsStats.frames_recv,
        bytes_recv: wsStats.bytes_recv,
      };
    },
    resetWindow() {
      wsStats.frames_sent = 0;
      wsStats.bytes_sent = 0;
      wsStats.frames_recv = 0;
      wsStats.bytes_recv = 0;
    },
  };
}

subscribe('undici:websocket:open', ({ websocket, protocol, extensions }) => {
  const url = new URL(websocket.url);
  const query = Object.fromEntries([...url.searchParams].filter(([k]) => !volatile.has(k)).sort());
  const entry = { path: url.host + url.pathname, protocol: protocol ?? websocket.protocol,
                  extensions: extensions ?? websocket.extensions, query };
  const key = JSON.stringify(entry);
  opens.set(key, (opens.get(key) ?? 0) + 1);
  if (stageTrace && typeof websocket.addEventListener === 'function') {
    websocket.addEventListener('message', (ev) => {
      wsStats.frames_recv++;
      wsStats.bytes_recv += payloadBytes(ev?.data);
    });
  }
});
subscribe('undici:websocket:close', ({ code }) => {
  closes[code] = (closes[code] ?? 0) + 1;
});
process.once('exit', () => {
  if (opens.size || Object.keys(closes).length) {
    const list = [...opens].map(([key, count]) => ({ ...JSON.parse(key), count }));
    writeSync(2, 'k2-ws-audit ' + JSON.stringify({ opens: list, closes }) + '\n');
  }
});
