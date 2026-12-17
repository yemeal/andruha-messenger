import assert from 'node:assert/strict';
import { once } from 'node:events';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { origin, cookies, dialogId, clientMessageId, requestId, objectId } = JSON.parse(Buffer.concat(chunks));
const cookie = Object.entries(cookies).map(([name, value]) => `${name}=${value}`).join('; ');
const socket = new WebSocket(origin.replace(/^http:/, 'ws:') + '/ws', {
  headers: { Origin: origin, Cookie: cookie },
});
const signal = AbortSignal.timeout(45_000);

const completed = new Promise((resolve, reject) => {
  let accepted = false;
  let messageId;
  socket.addEventListener('message', ({ data }) => {
    try {
      const frame = JSON.parse(data);
      if (frame.type === 'connection.ready.v1') {
        socket.send(JSON.stringify({
          type: 'message.send.v1', requestId,
          payload: { dialogId, clientMessageId, text: null, attachmentIds: [objectId] },
        }));
      } else if (frame.requestId === requestId && frame.type === 'error.v1') {
        reject(new Error(`WebSocket rejected media send: ${frame.payload.code}`));
      } else if (frame.requestId === requestId && frame.type === 'command.accepted.v1') {
        accepted = true;
      } else if (frame.payload?.clientMessageId === clientMessageId && frame.type === 'message.persisted.v1') {
        messageId = frame.payload.messageId;
      }
      if (accepted && messageId) resolve(messageId);
    } catch (error) {
      reject(error);
    }
  });
  socket.addEventListener('error', () => reject(new Error('WebSocket connection failed')));
  socket.addEventListener('close', () => reject(new Error('WebSocket closed before media confirmation')));
  signal.addEventListener('abort', () => reject(signal.reason));
});

try {
  const messageId = await completed;
  const response = await fetch(`${origin}/api/v1/dialogues/${dialogId}/messages/${messageId}`, {
    headers: { Cookie: cookie }, signal,
  });
  assert.equal(response.status, 200);
  const saved = await response.json();
  assert.equal(saved.text, null);
  assert.deepEqual(saved.attachmentIds, [objectId]);
  assert.equal(saved.attachments[0].objectId, objectId);
  process.stdout.write(JSON.stringify({ messageId }));
} finally {
  if (socket.readyState === WebSocket.OPEN) {
    const closed = once(socket, 'close');
    socket.close();
    await closed;
  } else socket.close();
}
