/** Keep the edition readable without giving it the same visual weight as Fjord. */
export function BrandWordmark({ name }: { name: string }) {
  const match = /^Fjord (Teams|Works)$/.exec(name);
  if (!match) return <span>{name}</span>;
  return <span className="rd-wordmark"><span className="rd-wordmark-primary">Fjord</span>{" "}<span className="rd-wordmark-edition">{match[1]}</span></span>;
}
