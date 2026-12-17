# @muvid/lyric-scene

The muvid lyric drawer: draws a muvid Scene (the JSON documents of `muvid/contract`) as DOM, as a pure function of song time. It is the one drawer for both muvid's server render (a headless browser screenshots it) and a browser player. Not published to npm yet; consume the built ESM from `ts/dist` or vendor it.

```ts
import { mountScene, cueFrame, sceneFrame, SceneSchema } from "@muvid/lyric-scene";

const scene = SceneSchema.parse(sceneJson);
const drawer = mountScene(stageEl, scene);
const tick = () => { drawer.setTime(audio.currentTime); raf = requestAnimationFrame(tick); };
```

`mountScene(container, scene, { constants? })` returns `{ setTime(t), cueCount, destroy() }`. `setTime` is a pure function of `t`: any order of calls gives the same frame, and the drawer owns no clock. `cueFrame(cue, t)` and `sceneFrame(scene, t)` are the same maths without a DOM (opacity, transform, colour, clip-path, typed-character count), for tests and other drawers.

The drawer does no layout: a cue's `x`, `y` are its centre as fractions of the stage and `size` is a fraction of the stage height, so give the container the scene's canvas aspect (and `position` other than static: the stage is absolutely positioned inside it). Colours must be `#rrggbb`; anything else throws.

The Scene and Look types and Zod schemas in `src/generated/` (`SceneSchema`, `LookSchema`; a Look's `background` is a typed union narrowed by `kind`) are generated from `muvid/contract/schemas/{scene,look}.schema.json`, and `src/generated/constants.json` from muvid's Python constants (`render_web.drawer_constants`). Never edit them: run `npm run gen`. `npm run build` also writes `muvid/lyricvid/web/lyric_scene.iife.js`, the committed bundle muvid's Python web renderer inlines into its page.

Scripts: `npm run gen`, `npm run typecheck`, `npm test`, `npm run build`.
