/**
 * «Fiume dei flussi», the sprites: small images drawn once and copied many times a second
 * (a comet's glow, a particle, a tool chip, a node's halo, a node's names). A copy costs a
 * fraction of drawing a gradient, a blurred shadow or a line of text again.
 *
 * A sprite is in device pixels; `x`, `y` place its top-left corner relative to the anchor
 * it was made for (river units, CSS pixels), `w`, `h` its size in river units.
 */
export interface Sprite {
  cv: HTMLCanvasElement;
  x: number;
  y: number;
  w: number;
  h: number;
}

/** a canvas of `w` × `h` device pixels and its 2D context (null without a document) */
export function spriteCanvas(w: number, h: number): { cv: HTMLCanvasElement; g: CanvasRenderingContext2D } | null {
  if (typeof document === "undefined") return null;
  const cv = document.createElement("canvas");
  cv.width = Math.max(1, Math.ceil(w));
  cv.height = Math.max(1, Math.ceil(h));
  const g = cv.getContext("2d");
  return g ? { cv, g } : null;
}

/** sprites by key, the least recently used dropped beyond `max` */
export class SpriteCache {
  private readonly map = new Map<string, Sprite | null>();
  /** sprites drawn (a test hook: a hit draws none) */
  made = 0;

  constructor(private readonly max: number) {}

  get(key: string, make: () => Sprite | null): Sprite | null {
    const hit = this.map.get(key);
    if (hit !== undefined) {
      this.map.delete(key);
      this.map.set(key, hit);
      return hit;
    }
    const s = make();
    this.made++;
    this.map.set(key, s);
    if (this.map.size > this.max) this.map.delete(this.map.keys().next().value as string);
    return s;
  }

  clear(): void {
    this.map.clear();
  }

  get size(): number {
    return this.map.size;
  }
}

/** the halo's blur, rounded to steps no eye tells apart (1 px, 2 px from 24 up), so a
 * fading or breathing halo reuses a few sprites */
export function blurStep(b: number): number {
  return b < 24 ? Math.round(b) : 2 * Math.round(b / 2);
}
