import { DEFAULT_CONSTANTS } from "./constants";
import { cueFrame, sceneFrame } from "./frame";
import { mountScene } from "./mount";

(globalThis as unknown as { muvidLyricScene: unknown }).muvidLyricScene = {
  mountScene,
  sceneFrame,
  cueFrame,
  DEFAULT_CONSTANTS,
};
