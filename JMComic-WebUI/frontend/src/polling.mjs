export function createExclusivePoller(callback, options = {}) {
  const setTimer = options.setTimer || ((fn, delay) => setTimeout(fn, delay));
  const clearTimer = options.clearTimer || ((id) => clearTimeout(id));
  let generation = 0;
  let timer = null;

  const stop = () => {
    generation += 1;
    if (timer !== null) clearTimer(timer);
    timer = null;
  };

  const run = async (runGeneration) => {
    const nextDelay = await callback();
    if (runGeneration !== generation || nextDelay === false) return;
    timer = setTimer(() => {
      timer = null;
      void run(runGeneration);
    }, Math.max(0, Number(nextDelay) || 0));
  };

  const start = () => {
    stop();
    const runGeneration = generation;
    return run(runGeneration);
  };

  return { start, stop };
}
