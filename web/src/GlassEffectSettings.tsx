import type { GlassEffect } from "./useGlassEffect";

export type GlassControls = {
  glass: GlassEffect;
  setGlass: (value: GlassEffect) => void;
  native: boolean;
  reduced: boolean;
};

export function GlassEffectSettings({ glass, setGlass, native, reduced }: GlassControls) {
  return <div className="rd-glass-settings">
    <label className="rd-header-menu-field">Glass effect
      <input type="checkbox" checked={glass.enabled} onChange={e => setGlass({ ...glass, enabled: e.target.checked })} />
    </label>
    {glass.enabled && <div className="rd-glass-options">
      <label htmlFor="glass-translucency">Translucency <output aria-hidden="true">{glass.translucency}%</output>
        <input id="glass-translucency" type="range" min="0" max="80" value={glass.translucency} disabled={!native || reduced} onChange={e => setGlass({ ...glass, translucency: Number(e.target.value) })} />
      </label>
      <label htmlFor="glass-tint">Green tint <output aria-hidden="true">{glass.tint}%</output>
        <input id="glass-tint" type="range" min="0" max="100" value={glass.tint} onChange={e => setGlass({ ...glass, tint: Number(e.target.value) })} />
      </label>
      {(reduced || !native) && <p role="status">{reduced ? "Reduce transparency is on in macOS." : "Background transparency requires the updated Mac app."}</p>}
    </div>}
  </div>;
}
