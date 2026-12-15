import { lazy, Suspense, type ComponentType } from "react";

/**
 * Revisione 15/12 (1·I7): the whole portal was one 1,5 MB script, every page loaded before
 * the Plancia showed. Each page (but the Plancia and the login) is now its own chunk,
 * fetched on its first visit. `preload` loads it ahead: once loaded the page renders at
 * once, without the fallback (the tests preload them all). A chunk that cannot be fetched
 * (a release replaced it) fails into the route's error page, which offers «Ricarica».
 */
export interface LazyPage {
  (): JSX.Element;
  preload: () => Promise<void>;
}

export function lazyPage(load: () => Promise<{ default: ComponentType }>): LazyPage {
  let Loaded: ComponentType | null = null;
  const remember = () =>
    load().then((m) => {
      Loaded = m.default;
      return m;
    });
  const Lazy = lazy(remember);
  const Page = (() =>
    Loaded ? (
      <Loaded />
    ) : (
      <Suspense fallback={<p className="p-6 text-sm text-muted">Caricamento…</p>}>
        <Lazy />
      </Suspense>
    )) as LazyPage;
  Page.preload = () => remember().then(() => undefined);
  return Page;
}
