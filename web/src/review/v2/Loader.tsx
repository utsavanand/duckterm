export type StepState = "wait" | "run" | "ok" | "fail";
export type Step = { id: string; name: string; detail: string; state: StepState; ms?: number };

function seconds(ms: number) { return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`; }

// The first open of a pull request: the page's real requests as steps, each
// with its time, so a slow or failed step is named instead of a bare "Loading…".
export function StepLoader({ title, repoName, steps, onRetry, onBack }: {
  title: string; repoName: string; steps: Step[]; onRetry: () => void; onBack: () => void;
}) {
  const failed = steps.some(step => step.state === "fail");
  return <div className="rv2-loader" role="status" aria-live="polite" aria-label={`Opening ${title}`}>
    <h3>Opening {title} <span>· {repoName}</span></h3>
    <ol className="rv2-steps">
      {steps.map(step => <li key={step.id} className={`rv2-step is-${step.state}`}>
        <span className={`rv2-glyph is-${step.state}`} aria-hidden="true" />
        <span className="rv2-step-what"><span className="rv2-step-name">{step.name}</span><span className="rv2-step-detail">{step.detail}</span></span>
        <span className="rv2-step-time">{step.ms !== undefined ? seconds(step.ms) : step.state === "run" ? "…" : ""}</span>
      </li>)}
    </ol>
    {failed
      ? <div className="rv2-fixactions"><button className="primary" onClick={onRetry}>Retry</button><button onClick={onBack}>Back to pull requests</button></div>
      : <p className="rv2-dim">The first open of a repository fetches from GitHub. After that, every pull request in it opens from what DuckTerm already has, and refreshes behind the page.</p>}
  </div>;
}

export function Glyph({ state }: { state: StepState }) {
  return <span className={`rv2-glyph is-${state}`} aria-hidden="true" />;
}
