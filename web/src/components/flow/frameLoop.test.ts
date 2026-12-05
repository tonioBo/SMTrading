import { describe, expect, it } from "vitest";
import { fakeDisplay } from "@/test/fakeDisplay";
import { FrameLoop, type FrameReport } from "./frameLoop";

function loopWith(report: () => FrameReport, fps = 30, hz = 60) {
  const f = fakeDisplay(hz);
  const loop = new FrameLoop(() => report(), { fps, slowFps: 8 }, f.env);
  return { loop, ...f };
}

describe("FrameLoop", () => {
  it("draws at most 30 frames a second on a 60 Hz display, 20 on the TV", () => {
    const pc = loopWith(() => ({ motion: "active" }));
    pc.loop.wake();
    pc.run(1000);
    expect(pc.loop.frames).toBeGreaterThanOrEqual(29);
    expect(pc.loop.frames).toBeLessThanOrEqual(31);
    const tv = loopWith(() => ({ motion: "active" }), 20);
    tv.loop.wake();
    tv.run(1000);
    expect(tv.loop.frames).toBeGreaterThanOrEqual(19);
    expect(tv.loop.frames).toBeLessThanOrEqual(21);
  });

  it("never draws faster than the display", () => {
    const slowTv = loopWith(() => ({ motion: "active" }), 20, 50);
    slowTv.loop.wake();
    slowTv.run(1000);
    expect(slowTv.loop.frames).toBeLessThanOrEqual(20);
    expect(slowTv.loop.frames).toBeGreaterThanOrEqual(16);
  });

  it("stops when nothing moves and starts again on the next change", () => {
    let motion: FrameReport["motion"] = "active";
    const l = loopWith(() => ({ motion }));
    l.loop.wake();
    l.run(200);
    motion = "still";
    l.run(100);
    const stopped = l.loop.frames;
    expect(l.loop.isRunning()).toBe(false);
    l.run(5000);
    expect(l.loop.frames).toBe(stopped); // no frame at all while idle
    expect(l.pending()).toBe(0);
    motion = "active";
    l.loop.wake();
    l.run(1000);
    expect(l.loop.frames - stopped).toBeGreaterThanOrEqual(29);
  });

  it("runs a slow animation at the slow rate", () => {
    const l = loopWith(() => ({ motion: "slow" }));
    l.loop.wake();
    l.run(2000);
    expect(l.loop.frames).toBeGreaterThanOrEqual(13);
    expect(l.loop.frames).toBeLessThanOrEqual(17);
  });

  it("wakes by itself when a queued event is due", () => {
    let calls = 0;
    const l = loopWith(() => (++calls === 1 ? { motion: "still", dueInMs: 500 } : { motion: "still" }));
    l.loop.wake();
    l.run(400);
    expect(l.loop.frames).toBe(1);
    l.run(200);
    expect(l.loop.frames).toBe(2);
    l.run(2000);
    expect(l.loop.frames).toBe(2);
  });

  it("pauses while hidden and resumes cleanly when shown", () => {
    const l = loopWith(() => ({ motion: "active" }));
    l.loop.wake();
    l.run(500);
    l.loop.setHidden(true);
    const at = l.loop.frames;
    l.loop.wake(); // a change while hidden draws nothing
    l.run(3000);
    expect(l.loop.frames).toBe(at);
    expect(l.pending()).toBe(0);
    l.loop.setHidden(false);
    l.run(1000);
    expect(l.loop.frames - at).toBeGreaterThanOrEqual(29);
    l.loop.destroy();
    const end = l.loop.frames;
    l.loop.wake();
    l.run(1000);
    expect(l.loop.frames).toBe(end);
  });
});
