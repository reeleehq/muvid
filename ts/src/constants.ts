import generated from "./generated/constants.json";

/** The drawer's tunables. Python (`render_web.drawer_constants`) is their single source. */
export interface DrawerConstants {
  popS: number;
  popAmount: number;
  riseEm: number;
  dimS: number;
  typeCharS: number;
  lineHeight: number;
  fontFallback: string;
}

export const DEFAULT_CONSTANTS: DrawerConstants = generated;
