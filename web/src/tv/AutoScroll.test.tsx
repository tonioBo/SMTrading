import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AutoScroll, flipPages, FLIP_MS, MIN_OVERFLOW_PX, SCROLL_PAUSE_MS, SCROLL_PX_S, scrollPlan } from "@/tv/AutoScroll";

// jsdom has no layout: the box and its content get their heights from these
let boxH = 300;
let contentH = 300;
const animate = vi.fn(() => ({ cancel: vi.fn() }));
let matches = false;

beforeEach(() => {
  boxH = 300;
  contentH = 300;
  matches = false;
  animate.mockClear();
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.dataset.autoscroll ? boxH : 0;
  });
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.parentElement?.dataset.autoscroll ? contentH : 0;
  });
  (HTMLElement.prototype as unknown as { animate: unknown }).animate = animate;
  window.matchMedia = vi.fn().mockImplementation(() => ({ matches, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  delete (HTMLElement.prototype as unknown as { animate?: unknown }).animate;
});

const list = (n: number) => (
  <ul>
    {Array.from({ length: n }, (_, i) => (
      <li key={i}>riga {i}</li>
    ))}
  </ul>
);

describe("scrollPlan", () => {
  it("nothing when the content fits", () => {
    expect(scrollPlan(0)).toBeNull();
    expect(scrollPlan(MIN_OVERFLOW_PX)).toBeNull();
  });

  it("pause at the top, slow scroll, pause at the bottom", () => {
    const p = scrollPlan(240)!;
    const travel = (240 / SCROLL_PX_S) * 1000;
    expect(p.duration).toBe(2 * SCROLL_PAUSE_MS + travel);
    expect(p.keyframes.map((k) => k.transform)).toEqual(["translate3d(0,0,0)", "translate3d(0,0,0)", "translate3d(0,-240px,0)", "translate3d(0,-240px,0)"]);
    expect(p.keyframes[1].offset).toBeCloseTo(SCROLL_PAUSE_MS / p.duration);
    expect(p.keyframes[2].offset).toBeCloseTo((SCROLL_PAUSE_MS + travel) / p.duration);
    expect(SCROLL_PX_S).toBeGreaterThanOrEqual(20);
    expect(SCROLL_PX_S).toBeLessThanOrEqual(30);
  });

  it("reduced motion: pages ending at the bottom", () => {
    expect(flipPages(0, 300)).toEqual([]);
    expect(flipPages(500, 300)).toEqual([0, 255, 500]);
  });
});

describe("AutoScroll", () => {
  it("content taller than its box scrolls, slowly and forever", () => {
    contentH = 800;
    render(<AutoScroll label="lista">{list(40)}</AutoScroll>);
    const box = screen.getByLabelText("lista");
    expect(box).toHaveAttribute("data-autoscroll", "on");
    expect(animate).toHaveBeenCalledTimes(1);
    const [frames, opts] = animate.mock.calls[0] as unknown as [Keyframe[], KeyframeAnimationOptions];
    expect(frames[2].transform).toBe("translate3d(0,-500px,0)");
    expect(opts).toMatchObject({ iterations: Infinity, duration: scrollPlan(500)!.duration });
  });

  it("content that fits never moves", () => {
    contentH = 300;
    render(<AutoScroll label="lista">{list(3)}</AutoScroll>);
    expect(screen.getByLabelText("lista")).toHaveAttribute("data-autoscroll", "off");
    expect(animate).not.toHaveBeenCalled();
  });

  it("starts when the data grows, stops when it shrinks; the same overflow is not restarted", () => {
    const { rerender } = render(<AutoScroll label="lista">{list(3)}</AutoScroll>);
    expect(animate).not.toHaveBeenCalled();
    contentH = 700;
    rerender(<AutoScroll label="lista">{list(30)}</AutoScroll>);
    expect(animate).toHaveBeenCalledTimes(1);
    const anim = animate.mock.results[0].value as { cancel: ReturnType<typeof vi.fn> };
    rerender(<AutoScroll label="lista">{list(30)}</AutoScroll>);
    expect(animate).toHaveBeenCalledTimes(1);
    contentH = 280;
    rerender(<AutoScroll label="lista">{list(2)}</AutoScroll>);
    expect(anim.cancel).toHaveBeenCalled();
    expect(screen.getByLabelText("lista")).toHaveAttribute("data-autoscroll", "off");
  });

  it("prefers-reduced-motion: a page every FLIP_MS, no animation", () => {
    vi.useFakeTimers();
    matches = true;
    contentH = 800;
    render(<AutoScroll label="lista">{list(40)}</AutoScroll>);
    expect(animate).not.toHaveBeenCalled();
    const inner = screen.getByLabelText("lista").firstElementChild as HTMLElement;
    expect(inner.style.transform).toBe("");
    act(() => vi.advanceTimersByTime(FLIP_MS));
    expect(inner.style.transform).toBe("translate3d(0,-255px,0)");
    act(() => vi.advanceTimersByTime(FLIP_MS));
    expect(inner.style.transform).toBe("translate3d(0,-500px,0)");
    act(() => vi.advanceTimersByTime(FLIP_MS));
    expect(inner.style.transform).toBe("translate3d(0,0,0)");
  });
});
