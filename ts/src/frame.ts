/**
 * Pure frame functions: how a cue looks at song time `t`. No DOM, no clock.
 * A faithful port of the server drawer's `alphaOf`, `TRANSFORM`, `colourOf`,
 * `clipOf` and `typedCount` (muvid#459), kept string-for-string so a DOM drawer,
 * a canvas drawer and the server render agree to the pixel.
 */
import { DEFAULT_CONSTANTS, type DrawerConstants } from "./constants";
import type { Cue, Scene } from "./generated/scene";

export interface CueFrame {
  /** 0..1, rounded to 4 decimals (what the DOM drawer writes). */
  opacity: number;
  /** CSS transform, always starting `translate(-50%,-50%)`. */
  transform: string;
  /** CSS colour: `rgb(r,g,b)` while mixing, else the cue's `#rrggbb`. */
  colour: string;
  /** CSS clip-path: `none` unless `motion === 'wipe'`. */
  clipPath: string;
  /** Characters shown, for `motion === 'typewriter'`; else null. */
  typed: number | null;
}

const BASE = "translate(-50%,-50%)";
const DEFAULT_COLOUR = "#ffffff";

const clamp01 = (x: number): number => (x < 0 ? 0 : x > 1 ? 1 : x);
const easeOut = (x: number): number => 1 - Math.pow(1 - x, 3);

/** `extra` hints the Python side lifts out of `cue.extra`; read by name, defensively. */
function hint(cue: Cue, key: "wipe_end" | "ignite_at"): number | null {
  const v = (cue.extra as Record<string, unknown> | undefined)?.[key];
  return typeof v === "number" ? v : null;
}

const step = (c: Cue, t: number): number => (t >= c.t_in ? 1 : 0);
function eased(c: Cue, t: number): number {
  const d = c.t_full - c.t_in;
  return d <= 0 ? step(c, t) : easeOut(clamp01((t - c.t_in) / d));
}

/** How a motion arrives; `wipe` and `typewriter` reveal by clip / characters instead. */
function arrive(c: Cue, t: number): number {
  switch (c.motion) {
    case "cut":
    case "wipe":
    case "typewriter":
      return step(c, t);
    default:
      return eased(c, t);
  }
}

export function parseRgb(c: string): [number, number, number] {
  return [
    parseInt(c.slice(1, 3), 16),
    parseInt(c.slice(3, 5), 16),
    parseInt(c.slice(5, 7), 16),
  ];
}

function mix(a: number[], b: number[], f: number): string {
  const ch = (i: number): number => Math.round(a[i]! + (b[i]! - a[i]!) * f);
  return `rgb(${ch(0)},${ch(1)},${ch(2)})`;
}

function alphaOf(c: Cue, t: number): number {
  if (t < c.t_in) return 0;
  let a = arrive(c, t);
  if (c.t_out != null) {
    const g = c.t_gone == null ? c.t_out : c.t_gone;
    if (t >= g) return 0;
    if (t > c.t_out) {
      const d = g - c.t_out;
      a *= d <= 0 ? 0 : 1 - easeOut(clamp01((t - c.t_out) / d));
    }
  }
  return a;
}

function transformOf(c: Cue, t: number, k: DrawerConstants): string {
  if (c.motion === "pop") {
    const q = clamp01((t - c.t_in) / k.popS);
    const s = 1 + k.popAmount * (1 - easeOut(q));
    return `${BASE} scale(${s.toFixed(4)})`;
  }
  if (c.motion === "rise") {
    const dy = k.riseEm * (1 - eased(c, t));
    return `${BASE} translateY(${dy.toFixed(4)}em)`;
  }
  return BASE;
}

function colourOf(c: Cue, t: number, k: DrawerConstants): string {
  const colour = c.colour ?? DEFAULT_COLOUR;
  if (c.dim_colour) {
    const base = parseRgb(colour);
    const dim = parseRgb(c.dim_colour);
    const ignite = hint(c, "ignite_at");
    // concrete_page: present from the start, dim, igniting when sung
    if (ignite != null) return mix(dim, base, easeOut(clamp01((t - ignite) / k.dimS)));
    // persistence='dim': arrives lit, recedes once it has been sung
    if (c.dim_from != null) return mix(base, dim, easeOut(clamp01((t - c.dim_from) / k.dimS)));
  }
  return colour;
}

function clipOf(c: Cue, t: number): string {
  if (c.motion !== "wipe") return "none";
  const end = hint(c, "wipe_end") ?? c.t_full;
  const d = end - c.t_in;
  const f = d <= 0 ? step(c, t) : clamp01((t - c.t_in) / d);
  return `inset(0 ${((1 - f) * 100).toFixed(3)}% 0 0)`;
}

/** Number of characters a typewriter cue shows at `t`, out of `n`. */
export function typedCount(c: Cue, n: number, t: number, k: DrawerConstants): number {
  const wipeEnd = hint(c, "wipe_end");
  const end = wipeEnd != null ? wipeEnd : c.t_out != null ? c.t_out : c.t_full;
  const span = end - c.t_in;
  let per = k.typeCharS;
  if (span > 0 && span / n < per) per = span / n;
  if (per <= 0) return t >= c.t_in ? n : 0;
  const count = Math.floor((t - c.t_in) / per) + 1;
  return count < 0 ? 0 : count > n ? n : count;
}

/** How one cue looks at song time `t` (seconds). Pure. */
export function cueFrame(cue: Cue, t: number, k: DrawerConstants = DEFAULT_CONSTANTS): CueFrame {
  return {
    opacity: Number(alphaOf(cue, t).toFixed(4)),
    transform: transformOf(cue, t, k),
    colour: colourOf(cue, t, k),
    clipPath: clipOf(cue, t),
    typed: cue.motion === "typewriter" ? typedCount(cue, [...cue.text].length, t, k) : null,
  };
}

/** One frame per cue, in cue order. */
export function sceneFrame(scene: Scene, t: number, k: DrawerConstants = DEFAULT_CONSTANTS): CueFrame[] {
  return scene.cues.map((c) => cueFrame(c, t, k));
}
