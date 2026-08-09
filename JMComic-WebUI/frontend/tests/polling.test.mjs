import assert from 'node:assert/strict';
import test from 'node:test';

import { createExclusivePoller } from '../src/polling.mjs';

test('starting an exclusive poller twice keeps only one timer chain', async () => {
  const pending = new Map();
  let nextId = 0;
  const setTimer = (callback) => {
    const id = ++nextId;
    pending.set(id, callback);
    return id;
  };
  const clearTimer = (id) => pending.delete(id);
  let calls = 0;
  const poller = createExclusivePoller(async () => { calls += 1; return 25; }, { setTimer, clearTimer });

  await poller.start();
  await poller.start();

  assert.equal(calls, 2);
  assert.equal(pending.size, 1);
  poller.stop();
  assert.equal(pending.size, 0);
});

test('a stopped poller ignores completion of an in-flight request', async () => {
  const pending = new Map();
  let resolveRequest;
  const request = new Promise((resolve) => { resolveRequest = resolve; });
  const poller = createExclusivePoller(() => request, {
    setTimer: (callback) => { pending.set(1, callback); return 1; },
    clearTimer: (id) => pending.delete(id),
  });

  const running = poller.start();
  poller.stop();
  resolveRequest(25);
  await running;

  assert.equal(pending.size, 0);
});
