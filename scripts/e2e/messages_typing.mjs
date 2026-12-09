import assert from "node:assert/strict";
import { EventEmitter, once } from "node:events";
import { readFileSync } from "node:fs";

const { origins, tokens, dialogId, senderId } = JSON.parse(
  readFileSync(0, "utf8"),
);

function connection(origin, token) {
  const url = new URL("/ws", origin);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url, {
    headers: { origin, cookie: `access_token=${token}` },
  });
  const frames = [];
  const changes = new EventEmitter();
  socket.addEventListener("message", (event) => {
    frames.push(JSON.parse(event.data));
    changes.emit("change");
  });
  socket.addEventListener("close", () => changes.emit("change"));

  return {
    send(type, id = dialogId) {
      socket.send(JSON.stringify({ type, payload: { dialogId: id } }));
    },
    async receive(type, milliseconds = 5_000) {
      const signal = AbortSignal.timeout(milliseconds);
      for (;;) {
        const index = frames.findIndex((frame) => frame.type === type);
        if (index >= 0) return frames.splice(index, 1)[0].payload;
        assert.notEqual(
          socket.readyState,
          WebSocket.CLOSED,
          `closed waiting for ${type}`,
        );
        try {
          await once(changes, "change", { signal });
        } catch (error) {
          if (error.name !== "AbortError") throw error;
          assert.fail(`timed out waiting for ${type}`);
        }
      }
    },
    async close() {
      if (socket.readyState === WebSocket.CLOSED) return;
      const closed = once(socket, "close", {
        signal: AbortSignal.timeout(5_000),
      });
      socket.close();
      await closed;
    },
  };
}

const sender = connection(origins[0], tokens.sender);
const viewer = connection(origins[1], tokens.viewer);
const otherTab = connection(origins[1], tokens.viewer);
try {
  const ready = await Promise.all(
    [sender, viewer, otherTab].map((socket) =>
      socket.receive("connection.ready.v1"),
    ),
  );
  assert.equal(
    ready[0].typingAvailable,
    true,
    "gateway must advertise typing support",
  );

  for (const socket of [sender, viewer]) {
    socket.send("typing.watch.v1");
    const watch = await socket.receive("typing.watched.v1");
    assert.equal(watch.dialogId, dialogId);
  }

  sender.send("typing.started.v1");
  const started = await viewer.receive("typing.changed.v1");
  assert.equal(started.dialogId, dialogId);
  assert.equal(started.userId, senderId);
  assert.equal(started.state, "STARTED");
  assert.ok(
    started.expiresAt > Date.now(),
    "typing must carry a live deadline",
  );
  await assert.rejects(otherTab.receive("typing.changed.v1", 250), /timed out/);

  sender.send("typing.stopped.v1");
  const stopped = await viewer.receive("typing.changed.v1");
  assert.equal(stopped.state, "STOPPED");
  assert.equal(stopped.leaseId, started.leaseId);
  console.log(
    "PASS typing reaches only a watching socket on the other gateway",
  );
} finally {
  await Promise.all([sender, viewer, otherTab].map((socket) => socket.close()));
}
