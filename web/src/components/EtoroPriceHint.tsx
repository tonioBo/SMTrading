/** Small note under a price taken from eToro's own quote of the position (an eToro-linked
 * portfolio, valued as the eToro app does) instead of the market data. */
export function EtoroPriceHint() {
  return (
    <span className="text-xs text-muted" title="Prezzo con cui eToro valuta la posizione (come nell'app eToro)">
      prezzo eToro
    </span>
  );
}
