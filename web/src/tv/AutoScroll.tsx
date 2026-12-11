/** A TV box whose text may not fit (Matteo 10/12: «le scritte escono dal basso, se ci sono
 * tante scritte attiverei uno scroll lento automatico»). Content taller than its box scrolls
 * down slowly (SCROLL_PX_S), waits SCROLL_PAUSE_MS at the top and at the bottom, jumps back to
 * the top and starts again; content that fits never moves. Cheap on the TV's light renderer:
 * one Web Animation on `transform` (the compositor moves the layer, no layout, no frame
 * loop in JavaScript), started again only when the overflow changes by more than a pixel.
 * With «riduci movimento» (prefers-reduced-motion) the box flips a page every FLIP_MS
 * instead. The box fills its flex parent (`min-h-0 flex-1`); the inner column is at least as
 * tall as the box, so an `mt-auto` footer still sits at the bottom when it all fits. */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/** about one line of the TV's text every 1.5 s: readable from the sofa */
export const SCROLL_PX_S = 24;
export const SCROLL_PAUSE_MS = 3_000;
/** reduced motion: one page every FLIP_MS, a line of the previous page kept on top */
export const FLIP_MS = 8_000;
export const FLIP_OVERLAP = 0.15;
/** below this the content "fits" (rounding, a border) */
export const MIN_OVERFLOW_PX = 2;

export interface ScrollPlan {
  distance: number;
  duration: number;
  keyframes: Keyframe[];
}

const at = (y: number) => `translate3d(0,${y === 0 ? 0 : `-${y}px`},0)`;

/** the loop for an overflow of `distance` px: pause, scroll down, pause, back to the top */
export function scrollPlan(distance: number, pxPerS = SCROLL_PX_S, pauseMs = SCROLL_PAUSE_MS): ScrollPlan | null {
  if (!(distance > MIN_OVERFLOW_PX)) return null;
  const travel = (distance / pxPerS) * 1000;
  const duration = Math.round(2 * pauseMs + travel);
  const a = pauseMs / duration;
  const b = (pauseMs + travel) / duration;
  return {
    distance,
    duration,
    keyframes: [
      { transform: at(0), offset: 0 },
      { transform: at(0), offset: a },
      { transform: at(distance), offset: b },
      { transform: at(distance), offset: 1 },
    ],
  };
}

/** reduced motion: the offsets of the pages, the last one the bottom; [] when it fits */
export function flipPages(distance: number, view: number): number[] {
  if (!(distance > MIN_OVERFLOW_PX) || !(view > 0)) return [];
  const step = Math.max(1, Math.floor(view * (1 - FLIP_OVERLAP)));
  const out = [0];
  for (let y = step; y < distance; y += step) out.push(y);
  out.push(distance);
  return out;
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(prefersReducedMotion);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const on = () => setReduced(mq.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return reduced;
}

export function AutoScroll({ children, className, innerClassName, label }: { children: ReactNode; className?: string; innerClassName?: string; label?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  const [distance, setDistance] = useState(0);
  const [view, setView] = useState(0);
  const reduced = useReducedMotion();

  const measure = useCallback(() => {
    const b = box.current;
    const i = inner.current;
    if (!b || !i) return;
    const d = Math.max(0, Math.round(i.offsetHeight - b.clientHeight));
    setDistance((prev) => (Math.abs(prev - d) <= 1 ? prev : d));
    setView(b.clientHeight);
  }, []);

  // every render: the data behind the list may have changed (same value: no new render)
  useLayoutEffect(measure);

  useEffect(() => {
    const RO = (window as unknown as { ResizeObserver?: typeof ResizeObserver }).ResizeObserver;
    if (RO) {
      const ro = new RO(() => measure());
      if (box.current) ro.observe(box.current);
      if (inner.current) ro.observe(inner.current);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [measure]);

  const pageView = reduced ? view : 0;
  useEffect(() => {
    const el = inner.current;
    if (!el) return;
    el.style.transform = "";
    if (reduced) {
      const pages = flipPages(distance, pageView);
      if (pages.length === 0) return;
      let i = 0;
      const id = setInterval(() => {
        i = (i + 1) % pages.length;
        el.style.transform = at(pages[i]);
      }, FLIP_MS);
      return () => {
        clearInterval(id);
        el.style.transform = "";
      };
    }
    const plan = scrollPlan(distance);
    if (!plan || typeof el.animate !== "function") return;
    const anim = el.animate(plan.keyframes, { duration: plan.duration, iterations: Infinity });
    return () => anim.cancel();
  }, [distance, pageView, reduced]);

  const scrolling = distance > MIN_OVERFLOW_PX;
  return (
    <div ref={box} aria-label={label} data-autoscroll={scrolling ? "on" : "off"} className={cn("relative min-h-0 min-w-0 flex-1 overflow-hidden", className)}>
      <div ref={inner} className={cn("flex min-h-full flex-col", innerClassName)} style={scrolling ? { willChange: "transform" } : undefined}>
        {children}
      </div>
    </div>
  );
}
