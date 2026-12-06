import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { request } from 'node:http';

const root = '/api/v1/dialogues';
const frameTimeout = 30_000;

function uuid7() {
  const bytes = randomBytes(16);
  bytes.writeUIntBE(Date.now(), 0, 6);
  bytes[6] = 0x70 | (bytes[6] & 0x0f);
  bytes[8] = 0x80 | (bytes[8] & 0x3f);
  const id = bytes.toString('hex');
  return [id.slice(0, 8), id.slice(8, 12), id.slice(12, 16), id.slice(16, 20), id.slice(20)].join('-');
}

function cookieHeader(cookies) {
  return Object.entries(cookies).map(([name, value]) => `${name}=${value}`).join('; ');
}

class RealtimeConnection {
  #frames = [];
  #changed = new EventEmitter();
  #socket;

  constructor(origin, cookies) {
    this.#socket = new WebSocket(origin.replace(/^http:/, 'ws:') + '/ws', {
      headers: { origin, cookie: cookieHeader(cookies) },
    });
    this.#socket.addEventListener('message', ({ data }) => {
      this.#frames.push(JSON.parse(data));
      this.#changed.emit('change');
    });
    this.#socket.addEventListener('close', () => this.#changed.emit('change'));
  }

  async receive(label, condition) {
    const timer = AbortSignal.timeout(frameTimeout);
    for (;;) {
      const index = this.#frames.findIndex(condition);
      if (index >= 0) return this.#frames.splice(index, 1)[0];
      assert.notEqual(this.#socket.readyState, WebSocket.CLOSED, `closed waiting for ${label}`);
      try {
        await once(this.#changed, 'change', { signal: timer });
      } catch (error) {
        if (error.name !== 'AbortError') throw error;
        assert.fail(`timed out waiting for ${label}`);
      }
    }
  }

  async command(type, payload, expected = 'command.accepted.v1') {
    const requestId = uuid7();
    this.#socket.send(JSON.stringify({ type, requestId, payload }));
    const response = await this.receive(type, (frame) => frame.requestId === requestId && (
      frame.type === 'command.accepted.v1' || frame.type === 'error.v1'
    ));
    assert.equal(response.type, expected, `${type}: ${response.payload.code ?? ''}`);
    if (expected === 'error.v1') return response;
    assert.equal(response.payload.commandType, type);
    assert.ok(response.payload.commandId);
    if (payload.clientMessageId) assert.equal(response.payload.clientMessageId, payload.clientMessageId);
    return response;
  }

  close() {
    if (this.#socket.readyState < WebSocket.CLOSING) this.#socket.close();
  }

  async disconnect() {
    if (this.#socket.readyState === WebSocket.CLOSED) return;
    const closed = once(this.#socket, 'close', { signal: AbortSignal.timeout(frameTimeout) });
    this.close();
    await closed;
  }
}

function rejectedUpgrade(edge, origin, cookies, expected) {
  const clientRequestId = randomBytes(16).toString('hex');
  return new Promise((resolve, reject) => {
    const req = request(new URL('/ws', edge), {
      signal: AbortSignal.timeout(frameTimeout),
      headers: {
        Connection: 'Upgrade', Upgrade: 'websocket', Origin: origin,
        'Sec-WebSocket-Key': randomBytes(16).toString('base64'),
        'Sec-WebSocket-Version': '13', Cookie: cookieHeader(cookies), 'X-Request-Id': clientRequestId,
      },
    });
    req.once('response', (res) => {
      res.resume();
      resolve({ status: res.statusCode, requestId: res.headers['x-request-id'] });
    });
    req.once('upgrade', (_res, socket) => {
      socket.destroy();
      reject(new Error(`unexpected upgrade, expected HTTP ${expected}`));
    });
    req.once('error', reject);
    req.end();
  }).then(({ status, requestId }) => {
    assert.equal(status, expected);
    assert.match(requestId, /^[0-9a-f]{32}$/);
    assert.notEqual(requestId, clientRequestId);
  });
}

async function reconcile(read, session, cursor) {
  const items = [];
  for (let page = 0; page < 50; page += 1) {
    const params = new URLSearchParams({
      view: 'groups-v1', receiptView: 'watermarks-v1', messageView: 'tombstones-v1', limit: '2',
    });
    if (cursor) params.set('cursor', cursor);
    const result = await read(session, '/sync?' + params);
    items.push(...result.items);
    if (!result.hasMore) return { items, cursor: result.cursor };
    assert.ok(result.cursor && result.cursor !== cursor, 'nonterminal sync must advance its cursor');
    cursor = result.cursor;
  }
  assert.fail('sync exceeded the expected number of pages');
}

async function run({ origins, sessions, users }) {
  const [a, aPeer, b, bPeer, c] = sessions;
  const sockets = [];
  const read = async (session, path, { method = 'GET', body, key, ifMatch, status = 200 } = {}) => {
    const headers = { Cookie: cookieHeader(session) };
    if (body) headers['Content-Type'] = 'application/json';
    if (key) headers['Idempotency-Key'] = uuid7();
    if (ifMatch) headers['If-Match'] = `"${ifMatch}"`;
    const response = await fetch(origins[0] + root + path, {
      method, headers, body: body && JSON.stringify(body), signal: AbortSignal.timeout(frameTimeout),
    });
    assert.equal(response.status, status, `${method} ${path}`);
    return status < 400 && status !== 204 ? await response.json() : null;
  };
  const connect = async (node, session) => {
    const socket = new RealtimeConnection(origins[node], session);
    sockets.push(socket);
    const ready = await socket.receive('connection.ready.v1', (frame) => frame.type === 'connection.ready.v1');
    assert.ok(ready.payload.connectionId);
    assert.notEqual(ready.payload.sendAvailable, false);
    return socket;
  };
  const send = async (socket, dialogId, text, clientMessageId = uuid7()) => {
    const accepted = await socket.command('message.send.v1', { dialogId, clientMessageId, text, attachmentIds: [] });
    return { clientMessageId, commandId: accepted.payload.commandId };
  };
  const persisted = (socket, clientMessageId) => socket.receive('message.persisted.v1', (frame) => (
    frame.type === 'message.persisted.v1' && frame.payload.clientMessageId === clientMessageId
  ));
  const signal = (socket, eventId) => socket.receive('sync.required.v1', (frame) => (
    frame.type === 'sync.required.v1' && (!eventId || eventId === frame.eventId)
  ));

  try {
    await rejectedUpgrade(origins[0], origins[0], {}, 401);
    await rejectedUpgrade(origins[0], 'http://other.invalid', a, 403);
    const { dialog: { dialogId } } = await read(a, '/direct', {
      method: 'POST', body: { peerId: users.b }, status: 201,
    });
    const historyUrl = `${origins[0]}${root}/${dialogId}/messages`;
    const bearerOnly = await fetch(historyUrl, {
      headers: { Authorization: `Bearer ${a.access_token}` }, signal: AbortSignal.timeout(frameTimeout),
    });
    assert.equal(bearerOnly.status, 401, 'Edge must derive HTTP authorization from the session cookie');
    const serviceRoute = await fetch(`${origins[0]}/internal/v1/accounts/lookup`, {
      method: 'POST', headers: { Cookie: cookieHeader(a), 'Content-Type': 'application/json' },
      body: JSON.stringify({ userIds: [users.b] }), signal: AbortSignal.timeout(frameTimeout),
    });
    assert.equal(serviceRoute.status, 404, 'Edge must keep internal service routes private');
    const [a1, a2, b1, b2, c1] = await Promise.all([
      connect(0, a), connect(1, aPeer), connect(0, b), connect(1, bPeer), connect(1, c),
    ]);
    const checkpoint = (await reconcile(read, b)).cursor;
    const { clientMessageId, commandId } = await send(a1, dialogId, 'M4 live Direct');
    const [first, second] = await Promise.all([persisted(a1, clientMessageId), persisted(a2, clientMessageId)]);
    const messageId = first.payload.messageId;
    assert.equal(second.payload.messageId, messageId);
    assert.equal(second.eventId, first.eventId);
    const hint = await signal(b1);
    await signal(b2, hint.eventId);
    assert.ok(hint.eventId);
    assert.equal(hint.payload?.text, undefined);
    const received = await reconcile(read, b, checkpoint);
    assert.ok(received.items.some((item) => item.eventId === hint.eventId && item.message?.messageId === messageId));
    await read(c, `/${dialogId}/messages`, { status: 404 });

    const readersPath = `/${dialogId}/messages/${messageId}/readers`;
    assert.deepEqual((await read(a, readersPath)).items, []);
    const authorCheckpoint = (await reconcile(read, a)).cursor;
    await b1.command('receipt.advance.v1', { dialogId, throughMessageId: messageId, kind: 'READ' });
    const receiptHint = await signal(a1);
    await signal(a2, receiptHint.eventId);
    const receipts = (await reconcile(read, a, authorCheckpoint)).items;
    const receipt = receipts.find((item) => item.receipt?.readerId === users.b)?.receipt;
    assert.equal(receipt?.readThrough?.messageId, messageId);
    assert.deepEqual(receipt.readThrough, receipt.deliveredThrough);
    assert.equal((await read(a, readersPath)).items[0]?.readerId, users.b);

    await b2.disconnect();
    const offline = await send(a2, dialogId, 'M4 missed by one device');
    const missed = await persisted(a2, offline.clientMessageId);
    await signal(b1);
    await connect(1, bPeer);
    const recovered = (await reconcile(read, bPeer, received.cursor)).items;
    assert.ok(recovered.some((item) => item.message?.messageId === missed.payload.messageId));
    const history = (await read(bPeer, `/${dialogId}/messages`)).items;
    assert.deepEqual(new Set(history.map((message) => message.messageId)), new Set([messageId, missed.payload.messageId]));

    await send(a2, dialogId, 'M4 missed by one device', offline.clientMessageId);
    const replayCheckpoint = (await reconcile(read, a)).cursor;
    await b1.command('receipt.advance.v1', { dialogId, throughMessageId: missed.payload.messageId, kind: 'READ' });
    const messageStatus = await signal(a1);
    const replayChanges = (await reconcile(read, a, replayCheckpoint)).items;
    assert.ok(replayChanges.some((item) => item.eventId === messageStatus.eventId
      && item.receipt?.readThrough?.messageId === missed.payload.messageId));
    assert.equal((await read(b, `/${dialogId}/messages`)).items.length, 2);

    const { dialog: saved } = await read(a, '/saved', { method: 'POST', status: 201 });
    const own = await send(a1, saved.dialogId, 'M4 Saved');
    await Promise.all([persisted(a1, own.clientMessageId), persisted(a2, own.clientMessageId)]);
    assert.equal((await read(a, `/${saved.dialogId}/messages`)).items.length, 1);
    await read(b, `/${saved.dialogId}/messages`, { status: 404 });

    const group = await read(a, '/groups', {
      method: 'POST', body: { title: 'M4 Group', initialMemberIds: [users.b, users.c] }, key: true,
    });
    const beforeGroupSend = (await reconcile(read, c)).cursor;
    const grouped = await send(a1, group.dialogId, 'M4 Group');
    const groupResult = await persisted(a1, grouped.clientMessageId);
    const groupMessage = groupResult.payload.messageId;
    await signal(c1);
    assert.ok((await reconcile(read, c)).items.some((item) => item.message?.messageId === groupMessage));

    await c1.disconnect();
    const point = `/${group.dialogId}/messages/${groupMessage}`;
    await read(a, point, { method: 'PATCH', body: { text: 'M4 edited Group' }, key: true, ifMatch: 1 });
    await read(a, point, { method: 'DELETE', key: true });
    await read(a, `/${group.dialogId}/members/${users.c}`, { method: 'DELETE', key: true, status: 204 });
    const resumedC = await connect(1, c);
    const excluded = (await reconcile(read, c, beforeGroupSend)).items;
    assert.ok(excluded.some((item) => item.dialogId === group.dialogId && item.type === 'group.member_removed'));
    assert.ok(excluded.every((item) => item.dialogId !== group.dialogId || item.message === null));
    await read(c, `/${group.dialogId}/messages`, { status: 404 });
    const tombstone = await read(b, point + '?messageView=tombstones-v1');
    assert.equal(tombstone.isDeleted, true);
    assert.equal(tombstone.text, undefined);

    const rejectedCheckpoint = (await reconcile(read, c)).cursor;
    const observer = await connect(0, c);
    const rejected = await send(resumedC, dialogId, 'M4 sender-only outcome');
    await resumedC.disconnect();
    const refusal = await observer.receive('message.rejected.v1', (frame) => (
      frame.type === 'message.rejected.v1' && frame.payload.clientMessageId === rejected.clientMessageId
    ));
    assert.equal(refusal.payload.retryable, false);
    assert.equal(refusal.payload.text, undefined);
    await connect(1, c);
    const results = (await reconcile(read, c, rejectedCheckpoint)).items;
    const outcome = results.find((item) => item.eventId === refusal.eventId);
    assert.equal(outcome?.type, 'message.rejected.v1');
    assert.equal(outcome.message, null);
    assert.deepEqual(outcome.sendRejection, { clientMessageId: rejected.clientMessageId, code: refusal.payload.code });

    return { dialogId, commandId, messageId, eventId: first.eventId, receiverEventId: hint.eventId };
  } finally {
    for (const socket of sockets) socket.close();
  }
}

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const input = JSON.parse(Buffer.concat(chunks).toString('utf-8'));

if (input.mode === 'queued' || input.mode === 'unavailable') {
  const socket = new RealtimeConnection(input.origins[0], input.sessions[0]);
  try {
    await socket.receive('connection.ready.v1', (frame) => frame.type === 'connection.ready.v1');
    const clientMessageId = uuid7();
    const accepted = input.mode === 'queued';
    const result = await socket.command('message.send.v1', {
      dialogId: input.dialogId, clientMessageId, text: 'M4 worker or broker outage', attachmentIds: [],
    }, accepted ? 'command.accepted.v1' : 'error.v1');
    if (!accepted) {
      assert.equal(result.payload.code, 'transport.unavailable');
      assert.equal(result.payload.retryable, true);
    }
    console.log(JSON.stringify({ clientMessageId, commandId: result.payload.commandId }));
  } finally {
    socket.close();
  }
} else {
  console.log(JSON.stringify(await run(input)));
}
